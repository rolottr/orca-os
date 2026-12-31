"""Build from an extracted, reviewed OrcaOS source archive inside the tool container."""
import argparse
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess as sp
import sys
import tempfile

from orcaos.common import ROOT, atomic, read, require, run, sha, username
from orcaos.profile import resolve
from orcaos.network import APT_SOURCES, WAIT_ONLINE, stage_network
from orcaos import updates
from orcaos.updates import GATED
from orcaos.packages import hashes, verify
from .acquire import acquire, fetch, sources
from .release import release_names, vps_name
from . import vpsiso
from .image import prepare
from .launch import size_mark
from .payload import iso, payload

ARCH = "amd64"
ARCHES = ("amd64", "arm64")


def console_for(arch):
    return "ttyS0" if arch == "amd64" else "ttyAMA0"


def cloud_image(arch):
    return f"ubuntu-26.04-minimal-cloudimg-{arch}.img"


def live_iso(arch):
    return f"ubuntu-26.04.1-live-server-{arch}.iso"


SERVICE = """[Unit]
Wants=network-online.target chrony.service systemd-resolved.service dbus.service systemd-logind.service systemd-user-sessions.service
After=network-online.target chrony.service systemd-resolved.service local-fs.target dbus.service systemd-logind.service systemd-user-sessions.service
OnFailure=poweroff.target
ConditionPathExists=!/etc/orcaos/setup-complete
[Service]
Type=oneshot
TimeoutStartSec=0
TTYPath=/dev/console
StandardInput=tty-force
StandardOutput=tty
StandardError=tty
ExecStart=/usr/bin/python3 -I /opt/orcaos/firstboot.py
"""


def download(inputs, cloud_only=False, arch=ARCH):
    require(arch in ARCHES, "ARCH")
    images = read(ROOT/"locks/images.json")
    live, digest = read(ROOT/"locks/media.json")[arch]
    for folder, base, name, pin, size in [
        ("cloud", images["base"], cloud_image(arch), images[arch], 1 << 30),
        (arch, live, live_iso(arch), digest, 8 << 30),
    ]:
        if cloud_only and folder != "cloud":
            continue
        dest = inputs/folder
        dest.mkdir(mode=0o700, exist_ok=True)
        require(not dest.is_symlink() and not dest.stat().st_mode & 0o077, "PRIVATE-INPUT")
        for filename in ("SHA256SUMS", "SHA256SUMS.gpg"):
            with tempfile.TemporaryDirectory(dir=dest) as tmp:
                target = Path(tmp)/filename
                sp.run(["curl", "-qfsSL", "--proto", "=https", "--retry", "3", "--max-time", "300",
                        "--max-filesize", "16777216", "-o", target, base+filename], check=True)
                target.replace(dest/filename)
        fetch(dest/name, base+name, pin, size)
    if not cloud_only:
        # The VPS writer ISO runs the locked Ubuntu busybox for its own architecture.
        _, name, pin, size = read(ROOT/"locks"/arch/"apt.json")["busybox-static"]
        fetch(inputs/arch/"busybox-static.deb", sources(ROOT/"locks"/arch, name), pin, size)


def cache_image(cache, output, arch=ARCH):
    require(arch in ARCHES, "ARCH")
    expected = hashes(arch)
    require(set(p.name for p in cache.iterdir()) == set(expected), "CACHE-CONTENTS")
    for digest, size in expected.items():
        verify(cache/digest, digest, size)
    print("Verified", len(expected), "private cache files,", sum(expected.values()), "bytes", file=sys.stderr)
    iso(cache, output, "ORCAOS")


def inject(work, profile, user, revision, *, preinstalled=False, arch=ARCH):
    def inspect(command):
        return run("debugfs", "-R", command, "root", cwd=work)

    require(arch in ARCHES, "ARCH")
    console = console_for(arch)
    tree = work/"tree"
    rescue = tree/"opt/orcaos/rescue"
    manifest = payload(rescue)
    for name in ("bin/orcaos", "guest/launch", "guest/browser"):
        (rescue/name).chmod(0o755)
    shutil.copyfile(ROOT/"vm/firstboot.py", rescue.parent/"firstboot.py")
    (tree/"etc/orcaos").mkdir(parents=True)
    info = dict(arch=arch, user=user, profile=profile, commit=revision, manifest=manifest, console=console)
    if preinstalled:
        info["preinstalled"] = resolve(profile, arch)["lock"]
    atomic(tree/"etc/orcaos/distribution.json", info)
    system = "/etc/systemd/system"
    unit = system+"/orcaos-firstboot.service"
    (tree/"etc/systemd/system").mkdir(parents=True)
    (tree/unit[1:]).write_text(SERVICE)
    # Under software emulation udev can take longer than the 90 s device timeout.
    config = tree/"etc/systemd/system.conf.d"
    config.mkdir()
    (config/"orcaos.conf").write_text("[Manager]\nDefaultDeviceTimeoutSec=10min\n")
    (tree/"etc/cloud").mkdir()
    (tree/"etc/cloud/cloud-init.disabled").touch()
    stage_network(tree, arch)
    (tree/"etc/hostname").write_text("orcaos\n")
    existing = inspect("ls -p /etc/systemd")
    commands = [f"mkdir /etc/systemd/{name}" for name in ("system.conf.d", "system-generators")
                if f"/{name}/" not in existing]
    services = inspect("ls -p /etc/systemd/system")
    commands += [f"mkdir /etc/systemd/system/{unit}.d" for unit in GATED if f"/{unit}.d/" not in services]
    commands += [
        f"symlink {system}/{name} /dev/null" for name in
        ("ssh.service", "ssh.socket", f"serial-getty@{console}.service", "serial-getty@hvc0.service")
    ] + [
        "rm /etc/hostname",
        f"rm /{APT_SOURCES}",
        f"mkdir /{Path(WAIT_ONLINE).parent}",
        "symlink /etc/systemd/system-generators/systemd-ssh-generator /dev/null",
        f"symlink {system}/multi-user.target.wants/orcaos-firstboot.service {unit}",
        "symlink /usr/local/bin/orcaos /opt/orcaos/rescue/bin/orcaos",
    ]
    for path in sorted(tree.rglob("*")):
        name = path.relative_to(tree)
        require(re.fullmatch(r"[a-zA-Z0-9_./-]+", str(name)), "PAYLOAD-PATH")
        if path.is_dir():
            if name.parts[:2] in [("opt", "orcaos"), ("etc", "orcaos")]:
                commands.append(f"mkdir /{name}")
        else:
            if name.parts[:2] != ("etc", "netplan"):
                path.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)
            commands.append(f"write tree/{name} /{name}")
    result = sp.run(["debugfs", "-w", "-f", "-", "root"], cwd=work, text=True,
                    input="\n".join(commands)+"\n", capture_output=True, check=True)
    require(result.stderr.splitlines()[1:] == [], "INJECTION: "+result.stderr)
    require("Size: 0\n" in inspect("stat /etc/machine-id") and
            "ssh_host_" not in inspect("ls /etc/ssh") and
            "instance.json" not in inspect("ls /etc/orcaos") and
            inspect("cat /etc/hostname") == "orcaos" and
            inspect("cat /etc/netplan/90-orcaos.yaml") == (tree/"etc/netplan/90-orcaos.yaml").read_text().strip() and
            inspect(f"cat /{WAIT_ONLINE}") == (tree/WAIT_ONLINE).read_text().strip() and
            all(inspect(f"cat /{name}") == content.strip() for name, content in updates.files()) and
            inspect("cat /opt/orcaos/rescue/manifest.json") == (rescue/"manifest.json").read_text(),
            "UNCLEAN-DISK")


def build_disk(cloud, output, profile, user, revision, *, factory=None, arch=ARCH):
    require(arch in ARCHES, "ARCH")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        for name in ("SHA256SUMS", "SHA256SUMS.gpg", cloud_image(arch)):
            shutil.copyfile(cloud/name, work/name)
        prepare(arch, work)
        raw_name = arch+".raw"
        raw = work/raw_name
        raw.chmod(0o600)
        # Edit only a regular-file copy of partition 1 in the signed cloud image.
        with raw.open("rb") as f:
            f.seek(1024)
            entry = f.read(128)
        first, last = struct.unpack_from("<QQ", entry, 32)
        require(entry[56:].decode("utf-16le").rstrip("\0") == "cloudimg-rootfs" and
                0 < first < last < raw.stat().st_size//512, "CLOUD-LAYOUT")
        offset, size = first*512, (last-first+1)*512
        run("dd", f"if={raw_name}", "of=root", "bs=4M", f"skip={offset}B", f"count={size}B",
            "conv=sparse", cwd=work, timeout=1800)
        inject(work, profile, user, revision, preinstalled=factory is not None, arch=arch)
        run("e2fsck", "-fn", "root", cwd=work, timeout=1800)
        run("dd", "if=root", f"of={raw_name}", "bs=4M", f"seek={offset}B", "conv=notrunc",
            cwd=work, timeout=1800)
        if factory is None:
            run("qemu-img", "convert", "-c", "-f", "raw", "-O", "qcow2", raw, output, timeout=1800)
            run("qemu-img", "resize", "-f", "qcow2", output, "64G")
        else:
            factory(work, offset, output, resolve(profile, arch))
        # Launchers read the profile size (and arm64 arch) from this name instead of defaulting to Developer amd64.
        run("qemu-img", "snapshot", "-c", size_mark(profile, arch), output)
        run("qemu-img", "check", "-f", "qcow2", output)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("download", "cloud", "acquire", "cache", "iso", "disk", "vps"))
    parser.add_argument("--arch", choices=ARCHES, default=ARCH)
    parser.add_argument("--user", default="orca", type=username)
    parser.add_argument("--profile", default=ROOT/"profiles/developer.json", type=Path)
    args = parser.parse_args()
    arch = args.arch
    require(os.geteuid() and Path("/.dockerenv").exists(), "NONROOT-CONTAINER")
    os.umask(0o077)
    inputs, out = Path("/inputs"), Path("/out")
    cache = inputs/"cache"/arch
    if args.action in ("download", "cloud"):
        return download(inputs, cloud_only=args.action == "cloud", arch=arch)
    if args.action == "acquire":
        return acquire(ROOT/"locks"/arch, cache)
    revision = (ROOT/"REVISION").read_text().strip()
    require(re.fullmatch("[0-9a-f]{40}", revision) and not out.stat().st_mode & 0o077, "BUILD-INPUT")
    profile = read(args.profile)
    resolve(profile, arch)
    # The disk and ISO carry the profile in their name, as the starter and
    # release notes expect. The cache holds every locked file for both profiles.
    base = release_names(revision, "developer" if args.action == "cache" else profile["preset"],
                         "linux/"+arch, arch)[0]
    name = vps_name(revision, arch) if args.action == "vps" else \
        base+"."+{"disk": "qcow2", "cache": "cache.iso", "iso": "iso"}[args.action]
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        target = Path(tmp)/name
        if args.action == "disk":
            build_disk(inputs/"cloud", target, profile, args.user, revision, arch=arch)
        elif args.action == "vps":
            # Built from the Minimal disk of this revision. The writer swaps in Developer when chosen.
            require(profile["preset"] == "minimal", "VPS-NEEDS-MINIMAL-DISK")
            vpsiso.build(inputs/arch/live_iso(arch), inputs/arch/"busybox-static.deb", out/(base+".qcow2"),
                         target, revision, arch=arch)
        elif args.action == "cache":
            cache_image(cache, target, arch=arch)
        else:
            run(ROOT/"stick/build.sh", arch, inputs/arch, target, "--profile", args.profile,
                "--user", args.user, timeout=4000)
        os.link(target, out/name)
    print(sha(out/name), name, sep="  ")


if __name__ == "__main__":
    main()
