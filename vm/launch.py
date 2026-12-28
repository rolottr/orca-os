"""Launch a private persistent amd64 guest."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess as sp
import tempfile
import uuid

GUEST_SIZES = {"minimal": (2, 8), "developer": (4, 16)}
QEMU_OVERHEAD_GIB = 2


def guest_size(profile):
    cores, ram = GUEST_SIZES[profile["preset"]]
    if set(profile["modules"]) & {"desktop", "docker"}:
        ram = max(ram, 12)
    return cores, ram


def regular(path):
    path = path.absolute()
    if not stat.S_ISREG(path.lstat().st_mode) or "," in str(path):
        raise ValueError("Expected a regular file with no commas in its path")
    return path


def initialize(state, base, template, *, install=False, intent=None):
    state.mkdir(mode=0o700, exist_ok=True)
    metadata = state.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077):
        raise ValueError("Use a private state directory owned by this user")
    lock = os.open(state, os.O_DIRECTORY | os.O_NOFOLLOW)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.set_inheritable(lock, True)
    identity = "blank-installer-target\n"
    if base is not None:
        digest = hashlib.sha256()
        with base.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
        identity = digest.hexdigest()+"\n"+str(base)+"\n"
    guest = state/"guest"
    create = not guest.exists()
    machine = None
    if intent is not None:
        action, identifier = intent.split(":", 1)
        machine = str(uuid.UUID(identifier))
        if action == "resume" or (action == "prepare" and not create):
            if create or guest.is_symlink() or not guest.is_dir() or regular(guest/"uuid").read_text() != machine:
                raise ValueError("Missing or mismatched guest. Restore the original Developer volume")
        elif action != "prepare" or guest.is_symlink() or any(
                p.is_symlink() or not p.is_dir() or not p.name.startswith(f".initializing-{machine}-")
                for p in state.iterdir()):
            raise ValueError("Refusing to initialize an existing or unexpected guest")
    if create:
        if base is None and not install:
            raise ValueError("Missing installed guest. Specify installer media for a new VM")
        prefix = f".initializing-{machine}-" if machine else "tmp"
        with tempfile.TemporaryDirectory(dir=state, prefix=prefix) as work:
            folder = Path(work)
            shutil.copyfile(template, folder/"efi")
            (folder/"uuid").write_text(machine or str(uuid.uuid4()))
            (folder/"base").write_text(identity)
            disk = folder/"disk.qcow2"
            options = [disk, "64G"] if base is None else ["-F", "qcow2", "-b", base, disk]
            sp.run(["qemu-img", "create", "-q", "-f", "qcow2", *options], check=True)
            folder.rename(guest)
    if guest.is_symlink() or regular(guest/"base").read_text() != identity:
        raise ValueError("Base image changed. Restore it or choose new state")
    regular(guest/"disk.qcow2")
    regular(guest/"efi")
    return guest, str(uuid.UUID(regular(guest/"uuid").read_text()))


def check_container_network():
    if Path("/.dockerenv").exists():
        routes = Path("/proc/net/route").read_text().splitlines()[1:]
        if not any(r[1] == "00000000" and int(r[3], 16) & 3 == 3 for r in map(str.split, routes)):
            raise ValueError("The guest needs Internet access. Run Docker with --network=bridge")


def main(installer=None):
    parser = argparse.ArgumentParser()
    if installer:
        parser.add_argument("--media", type=Path, help="Attach the installer for this boot only")
        parser.add_argument("--usb", action="store_true", help="Present the installer as virtual USB")
    else:
        parser.add_argument("--base", type=Path, default=Path("/opt/base.qcow2"))
    parser.add_argument("--state", type=Path, required=bool(installer), default=Path("/state"))
    parser.add_argument("--cache", type=Path, help="Optional verified private cache ISO")
    parser.add_argument("--kvm", action="store_true")
    parser.add_argument("--size", choices=GUEST_SIZES, default="developer",
                        help="Match the built profile on every boot (default: developer)")
    parser.add_argument("--memory", type=int, metavar="MiB",
                        help="Guest RAM in MiB (minimum 8192 for minimal or 16384 for developer, maximum 32768)")
    args = parser.parse_args()
    cores, ram = GUEST_SIZES[args.size]
    minimum = ram * 1024
    if args.memory is None:
        args.memory = minimum
    elif not minimum <= args.memory <= 32768:
        parser.error(f"--memory must be between {minimum} and 32768 MiB for --size {args.size}")
    if not os.getuid():
        parser.error("Use a non-root account")
    intent = os.environ.get("ORCAOS_GUEST") if Path("/.dockerenv").exists() else None
    preparing = intent and intent.startswith("prepare:")
    if not preparing:
        try:
            check_container_network()
        except ValueError as error:
            parser.error(str(error))
    os.umask(0o077)
    firmware = Path("/usr/share/OVMF")
    if installer and not args.media and (args.cache or args.usb):
        parser.error("--cache and --usb require --media")
    guest, machine = initialize(args.state, None if installer else regular(args.base),
                                firmware/"OVMF_VARS_4M.fd", install=bool(installer and args.media),
                                intent=intent)
    if preparing:
        sp.run(["qemu-img", "check", "-q", "-f", "qcow2", guest/"disk.qcow2"], check=True)
        # Persist the new identity and directory rename before acknowledging the host.
        for path in (guest/"uuid", guest/"base", guest/"efi", guest/"disk.qcow2", guest, args.state):
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        print("ORCAOS INITIALIZED", machine, flush=True)
        return
    command = ["qemu-system-x86_64", "-machine", "q35", "-accel", "kvm" if args.kvm else "tcg",
               "-cpu", "host" if args.kvm else "max", "-smp", str(cores), "-m", str(args.memory),
               "-uuid", machine, "-nodefaults", "-display", "none", "-monitor", "none",
               "-chardev", "stdio,id=tty,signal=off", "-serial", "chardev:tty",
               "-nic", "user,model=virtio-net-pci,ipv6=off", "-rtc", "base=utc,clock=host",
               "-device", "virtio-rng-pci",
               "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={firmware}/OVMF_CODE_4M.fd",
               "-drive", "if=pflash,unit=1,format=raw,file=efi"]
    if installer:
        command.extend(installer(args))
    else:
        command.extend(["-drive", "if=virtio,format=qcow2,file=disk.qcow2"])
        if args.cache:
            command.extend(["-drive", f"if=virtio,format=raw,readonly=on,file={regular(args.cache)}"])
    os.chdir(guest)
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
