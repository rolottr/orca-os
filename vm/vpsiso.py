"""Build the small VPS writer ISO.

It keeps Ubuntu's own BIOS and UEFI boot loader and signed kernel from the
pinned live-server ISO, drops everything else from it, and adds a busybox
initrd that writes the unbooted OrcaOS disk to a disk the operator names.
"""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess as sp
import tempfile

from orcaos.common import ROOT, atomic, read, require, run, sha

MIN_DISK = 16 << 30
ELF_MACHINE = {"amd64": 0x3E}
# Storage, CD and network drivers a VPS may present, and the ISO file system.
MODULES = ("drivers/ata/", "drivers/block/", "drivers/cdrom/", "drivers/nvme/", "drivers/scsi/",
           "drivers/virtio/", "drivers/hv/", "drivers/net/virtio_net", "drivers/net/hyperv/",
           "drivers/net/vmxnet3/", "drivers/net/ethernet/intel/", "drivers/net/ethernet/realtek/",
           "fs/isofs/")


def kernel_version(vmlinuz):
    data = vmlinuz.read_bytes()
    require(data[0x202:0x206] == b"HdrS", "VPS-KERNEL")
    start = struct.unpack_from("<H", data, 0x20E)[0]+0x200
    return data[start:data.index(b"\0", start)].split()[0].decode()


def disk_image(qcow2, work):
    """The used part of the disk as raw bytes: everything up to its backup GPT header."""
    head = work/"head.raw"
    run("qemu-img", "dd", "-f", "qcow2", "-O", "raw", "bs=1M", "count=1", f"if={qcow2}", f"of={head}")
    header = head.read_bytes()[512:604]
    require(header[:8] == b"EFI PART", "VPS-DISK-LAYOUT")
    length = (struct.unpack_from("<Q", header, 32)[0]+1)*512
    require(length % (1 << 20) == 0 and length <= 8 << 30, "VPS-DISK-LAYOUT")
    extents = json.loads(run("qemu-img", "map", "-f", "qcow2", "--output=json", qcow2))
    require(not any(e["data"] and e["start"]+e["length"] > length for e in extents), "VPS-DISK-DATA")
    raw = work/"disk.raw"
    run("qemu-img", "dd", "-f", "qcow2", "-O", "raw", "bs=1M", f"count={length >> 20}",
        f"if={qcow2}", f"of={raw}", timeout=1800)
    require(raw.stat().st_size == length, "VPS-DISK-SIZE")
    return raw, length


def compress(raw, target):
    """gzip, which busybox's zcat reads quickly even on a slow VPS core. Returns the raw digest."""
    digest = hashlib.sha256()
    with raw.open("rb") as source, gzip.GzipFile(target, "wb", compresslevel=6, mtime=0) as out:
        for chunk in iter(lambda: source.read(4 << 20), b""):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def developer_profile(raw, work, target):
    """The disk's distribution.json with the Developer profile, for the writer to swap in."""
    header = raw.open("rb").read(2048)
    entry = header[1024:1152]
    require(entry[56:].decode("utf-16le").rstrip("\0") == "cloudimg-rootfs", "VPS-DISK-LAYOUT")
    offset = struct.unpack_from("<Q", entry, 32)[0]*512
    info = json.loads(run("debugfs", "-R", "cat /etc/orcaos/distribution.json", f"{raw}?offset={offset}"))
    require(info["profile"]["preset"] == "minimal" and "preinstalled" not in info, "VPS-NEEDS-MINIMAL-DISK")
    info["profile"] = read(ROOT/"profiles/developer.json")
    atomic(target, info)


def modules(live, work, version, tree):
    """The live kernel's module folder, unpacked into tree. Some module names differ only
    in case, so tree must be on a case-sensitive file system."""
    listing = run("xorriso", "-indev", live, "-lsl", "/casper")
    layers = sorted(((int(line.split()[4]), line.split()[-1].strip("'")) for line in listing.splitlines()
                     if line.rstrip().endswith(".squashfs'")), reverse=True)
    base = f"usr/lib/modules/{version}"
    for _, layer in layers:
        path = work/layer
        run("xorriso", "-osirrox", "on", "-indev", live, "-extract", "/casper/"+layer, path)
        if f"/{base}/modules.dep\n" in sp.run(["unsquashfs", "-l", "-d", "", path], capture_output=True,
                                               text=True, check=True).stdout+"\n":
            run("unsquashfs", "-q", "-n", "-d", tree/"root", path, base, timeout=1800)
            path.unlink()
            return tree/"root"/base
        path.unlink()
    raise ValueError("VPS-MODULES")


def module_files(source):
    deps = {}
    for line in (source/"modules.dep").read_text().splitlines():
        name, _, rest = line.partition(":")
        deps[name] = rest.split()
    wanted = [name for name in deps if name.startswith(tuple("kernel/"+m for m in MODULES))]
    chosen = set()
    while wanted:
        name = wanted.pop()
        if name not in chosen:
            chosen.add(name)
            wanted += deps[name]
    files = {}
    for name in sorted(chosen):
        data = (source/name).read_bytes()
        if name.endswith(".zst"):
            from compression import zstd
            data, name = zstd.decompress(data), name[:-4]
        files[name] = data
    plain = lambda n: n[:-4] if n.endswith(".zst") else n
    dep = "".join(f"{plain(n)}: {' '.join(plain(d) for d in deps[n])}".rstrip()+"\n" for n in sorted(chosen))
    files["modules.dep"] = dep.encode()
    for name in ("modules.alias", "modules.builtin", "modules.order"):
        if (source/name).is_file():
            files[name] = (source/name).read_bytes()
    return files


def cpio(entries):
    """A newc archive. entries: (path, mode, data) with data None for a folder; rdev for device nodes."""
    out = io.BytesIO()

    def record(index, name, mode, data=b"", rdev=(0, 0)):
        encoded = name.encode()+b"\0"
        fields = (index, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1], len(encoded), 0)
        out.write(b"070701"+"".join(f"{v:08X}" for v in fields).encode()+encoded)
        out.write(b"\0"*(-(110+len(encoded)) % 4)+data+b"\0"*(-len(data) % 4))

    for index, (name, mode, data, *rdev) in enumerate(entries, 1):
        record(index, name, mode, data or b"", *rdev)
    record(0, "TRAILER!!!", 0)
    return out.getvalue()


def initrd(target, busybox, kernel, mods, env):
    folders = ["bin", "dev", "etc", "lib", "lib/modules", "proc", "sys", "tmp"]
    entries = [(f, 0o40755, None) for f in folders]
    entries.append(("dev/console", 0o20600, None, (5, 1)))
    entries += [("init", 0o100755, (ROOT/"vm/vps/init").read_bytes()),
                ("udhcpc.sh", 0o100755, (ROOT/"vm/vps/udhcpc.sh").read_bytes()),
                ("orcaos.env", 0o100644, env.encode()),
                ("bin/busybox", 0o100755, busybox)]
    seen = set()
    for name, data in mods.items():
        path = f"lib/modules/{kernel}/{name}"
        parts = path.split("/")
        for depth in range(3, len(parts)):
            folder = "/".join(parts[:depth])
            if folder not in seen:
                seen.add(folder)
                entries.append((folder, 0o40755, None))
        entries.append((path, 0o100644, data))
    with gzip.GzipFile(target, "wb", compresslevel=9, mtime=0) as out:
        out.write(cpio(entries))


def busybox_binary(deb, work, arch):
    run("dpkg-deb", "-x", deb, work/"busybox")
    data = (work/"busybox/usr/bin/busybox").read_bytes()
    require(data[:4] == b"\x7fELF" and struct.unpack_from("<H", data, 18)[0] == ELF_MACHINE[arch], "VPS-BUSYBOX")
    return data


def verify_live(live, arch):
    sums = live.parent/"SHA256SUMS"
    run("gpgv", "--keyring", "/usr/share/keyrings/ubuntu-archive-keyring.gpg", live.parent/"SHA256SUMS.gpg", sums)
    expected = read(ROOT/"locks/media.json")[arch][1]
    require(expected+" *"+live.name in sums.read_text().splitlines() and sha(live) == expected, "ISO-DIGEST")


def build(live, deb, disk, output, revision, arch="amd64"):
    require(arch in ELF_MACHINE, "VPS-ARCH")
    verify_live(live, arch)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        tree = work/"tree"
        (tree/"orcaos").mkdir(parents=True)
        (tree/"casper").mkdir()
        (tree/"boot/grub").mkdir(parents=True)
        run("xorriso", "-osirrox", "on", "-indev", live, "-extract", "/casper/vmlinuz", tree/"casper/vmlinuz")
        kernel = kernel_version(tree/"casper/vmlinuz")
        print("OrcaOS VPS ISO: kernel", kernel, flush=True)
        raw, length = disk_image(disk, work)
        developer_profile(raw, work, tree/"orcaos/developer.json")
        print("OrcaOS VPS ISO: compressing", length >> 20, "MiB", flush=True)
        digest = compress(raw, tree/"orcaos/disk.raw.gz")
        raw.unlink()
        with tempfile.TemporaryDirectory(prefix="orcaos-modules-") as folder:
            mods = module_files(modules(live, work, kernel, Path(folder)))
        env = (f"ORCAOS_REVISION={revision}\nORCAOS_RAW_SIZE={length}\nORCAOS_RAW_SHA256={digest}\n"
               f"ORCAOS_MIN_DISK={MIN_DISK}\n")
        initrd(tree/"orcaos/initrd", busybox_binary(deb, work, arch), kernel, mods, env)
        shutil.copyfile(ROOT/"vm/vps/grub.cfg", tree/"boot/grub/grub.cfg")
        (tree/"orcaos/README.txt").write_text(
            "OrcaOS VPS writer. Boot this ISO, choose Install, name the disk to erase and give one\n"
            f"Ed25519 SSH key. Disk image: {length} bytes, SHA256 {digest}.\n")
        for path in tree.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        result = work/"result.iso"
        listing = run("xorriso", "-indev", live, "-ls", "/")
        drop = [f"/{n.strip(chr(39))}" for n in listing.split() if n.strip("'") in
                ("casper", "pool", "dists", "install", "md5sum.txt")]
        run("xorriso", "-indev", live, "-outdev", result, "-boot_image", "any", "replay",
            "-rm_r", *drop, "/boot/grub/grub.cfg", "/boot/grub/loopback.cfg", "--",
            "-map", tree, "/", "-volid", "ORCAOS_VPS", "-commit", "-end", timeout=1800)
        audit = run("xorriso", "-indev", result, "-report_el_torito", "plain", "-ls", "/orcaos")
        require("UEFI" in audit and "BIOS" in audit and "disk.raw.gz" in audit, "VPS-BOOT-INVENTORY")
        os.link(result, output)
    print(sha(output), output.name, flush=True)
