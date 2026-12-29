"""Run only on the disposable, disconnected QEMU appliance, never on a published disk."""
import contextlib
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys

sys.path.insert(0, "/opt/orcaos/rescue")
from orcaos.common import read, require, run
from orcaos.packages import copy_cache, verify
from orcaos.profile import resolve

TARGET = Path("/mnt")
MEDIA = Path("/media")


@contextlib.contextmanager
def mount(source, directory, *options):
    run("mount", *options, source, directory)
    try:
        yield
    finally:
        run("umount", directory, timeout=600)


def filesystem_check():
    code = sp.call(["e2fsck", "-pf", "/dev/vdb1"], stdin=sp.DEVNULL)
    require(code in (0, 1), "TARGET-FILESYSTEM")


def install(plan):
    state = TARGET/"var/lib/orcaos"
    cache = state/"cache"
    print("OrcaOS copying and verifying locked archives", flush=True)
    copy_cache(MEDIA/"cache", cache, "amd64")
    if "tailscale" in plan["groups"]:
        pin = plan["vendor"]["tailscale"]
        path = cache/pin["sha256"]
        shutil.copyfile(MEDIA/"tailscale", path)
        verify(path, pin["sha256"], pin["size"])
    run("chmod", "-R", "u+rwX,go+rX,go-w", state)
    policy = TARGET/"usr/sbin/policy-rc.d"
    require(not os.path.lexists(policy), "INHERITED-INIT-POLICY")
    policy.write_text("#!/bin/sh\nexit 101\n")
    policy.chmod(0o755)
    with contextlib.ExitStack() as mounts:
        # Keep daemon sockets, machine identity and any package-generated SSH keys off the image.
        for folder in ("dev", "proc", "sys"):
            mounts.enter_context(mount("/"+folder, TARGET/folder, "--bind"))
        for folder in ("run", "tmp"):
            mounts.enter_context(mount("tmpfs", TARGET/folder, "-t", "tmpfs", "-o",
                                       "mode=1777" if folder == "tmp" else "mode=0755"))
        mounts.enter_context(mount("/etc/machine-id", TARGET/"etc/machine-id", "--bind"))
        ssh = Path("/run/offline-ssh")
        run("cp", "-a", TARGET/"etc/ssh", ssh)
        mounts.enter_context(mount(ssh, TARGET/"etc/ssh", "--bind"))
        sp.run(["chroot", TARGET, "/usr/bin/env", "-i", "PATH=/usr/sbin:/usr/bin:/sbin:/bin",
                "HOME=/root", "LC_ALL=C", "SYSTEMD_OFFLINE=1", "/usr/bin/python3", "-I",
                "/opt/orcaos/rescue/orcaos/preinstall.py"], stdin=sp.DEVNULL, check=True)
    policy.unlink()
    for path in ssh.glob("ssh_host_*"):
        path.unlink()
    shutil.rmtree(TARGET/"etc/ssh")
    run("cp", "-a", ssh, TARGET/"etc/ssh")
    # Package manager logs and a transient chroot are not part of the deliverable.
    for path in (TARGET/"var/log").rglob("*"):
        if path.is_file() and not path.is_symlink():
            path.write_bytes(b"")
    dbus = TARGET/"var/lib/dbus/machine-id"
    if os.path.lexists(dbus):
        dbus.unlink()
    require((TARGET/"etc/machine-id").read_bytes() == b"" and
            not list((TARGET/"etc/ssh").glob("ssh_host_*")) and
            not any((TARGET/"home").iterdir()) and
            not any(1000 <= int(row.split(":")[2]) < 65534
                    for row in (TARGET/"etc/passwd").read_text().splitlines()) and
            not any(os.path.lexists(TARGET/name) for name in (
                "root/.ssh/authorized_keys", "root/.config", "etc/orcaos/instance.json",
                "etc/orcaos/configured", "etc/orcaos/authorized", "etc/orcaos/environment",
                "etc/sudoers.d/99-orcaos", "opt/orcaos/current", "var/lib/cloud/data/instance-id",
                "var/lib/systemd/random-seed", "var/lib/systemd/credential.secret",
                "var/lib/orcaos-tailscale")) and
            {p.name for p in state.iterdir()} == {"cache"} and
            read(TARGET/"etc/orcaos/preinstalled.json")["plan"] == plan, "UNSEALED-TARGET")


def main():
    require(os.getuid() == 0 and run("systemd-detect-virt", "--vm") == "qemu" and
            Path("/sys/class/dmi/id/product_serial").read_text().strip() == "orcaos-factory", "FACTORY-ONLY")
    run("udevadm", "settle", "--timeout=120")
    require(run("findmnt", "-n", "-o", "SOURCE", "/") == "/dev/vda1" and
            {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"} and
            run("lsblk", "-dn", "-o", "SERIAL", "/dev/vdb") == "orcaos-blank" and
            run("lsblk", "-dn", "-o", "SERIAL", "/dev/vdc") == "orcaos-inputs" and
            Path("/sys/class/block/vdc/ro").read_text().strip() == "1" and
            run("lsblk", "-nr", "-o", "NAME", "/dev/vdb") == "vdb" and
            run("blockdev", "--getsize64", "/dev/vdb") == str(64 << 30) and
            not run("wipefs", "-n", "-o", "TYPE", "/dev/vdb"), "FACTORY-ONLY")
    with mount("/dev/vdc", MEDIA, "-t", "iso9660", "-o", "ro,nodev,nosuid,noexec"):
        print("OrcaOS preparing the unbooted target", flush=True)
        zeros = bytes(4 << 20)
        with (MEDIA/"base.raw").open("rb") as source, open("/dev/vdb", "r+b") as disk:
            while chunk := source.read(len(zeros)):
                if chunk == zeros:
                    disk.seek(len(chunk), os.SEEK_CUR)
                else:
                    disk.write(chunk)
            disk.flush()
            os.fsync(disk.fileno())
        run("blockdev", "--rereadpt", "/dev/vdb")
        run("udevadm", "settle")
        run("growpart", "/dev/vdb", "1")
        run("udevadm", "settle")
        require(int(Path("/sys/class/block/vdb1/size").read_text()) * 512 > 32 << 30,
                "TARGET-PARTITION")
        filesystem_check()
        run("resize2fs", "/dev/vdb1", timeout=600)
        with mount("/dev/vdb1", TARGET), contextlib.ExitStack() as mounts:
            for number, label, directory in ((13, "BOOT", "boot"), (15, "UEFI", "boot/efi")):
                device = f"/dev/vdb{number}"
                require(run("blkid", "-s", "LABEL", "-o", "value", device) == label, "BOOT-LAYOUT")
                mounts.enter_context(mount(device, TARGET/directory))
            info = read(TARGET/"etc/orcaos/distribution.json")
            install(resolve(info["profile"]))
        filesystem_check()
    run("sync")
    print("ORCAOS FACTORY SEALED", flush=True)


if __name__ == "__main__":
    main()
    sp.run(["systemctl", "poweroff", "--no-block"], check=True)
