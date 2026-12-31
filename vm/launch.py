"""Launch a private persistent amd64 or arm64 guest."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import stat
import subprocess as sp
import sys
import tempfile
import time
import uuid

if __package__:
    from .diskcheck import check_path
    from .keys import create_identity, identity, public_key, qemu_network, read_public
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from diskcheck import check_path
    from keys import create_identity, identity, public_key, qemu_network, read_public

ARCHES = ("amd64", "arm64")
HOST_ARCHES = {"amd64": ("x86_64", "amd64"), "arm64": ("aarch64", "arm64")}
FIRMWARE_FILES = {
    "amd64": (Path("/usr/share/OVMF/OVMF_CODE_4M.fd"), Path("/usr/share/OVMF/OVMF_VARS_4M.fd")),
    "arm64": (Path("/usr/share/AAVMF/AAVMF_CODE.fd"), Path("/usr/share/AAVMF/AAVMF_VARS.fd")),
}
GUEST_SIZES = {"minimal": (2, 8), "developer": (4, 16)}
QEMU_OVERHEAD_GIB = 2
MAX_MEMORY = 32768
# Builds name an internal snapshot of the base disk after its profile size (and arm64 arch).
# The disk is never started from it. It only carries the size and arch to this launcher.
SIZE_MARK = re.compile(r"orcaos-size-(minimal|developer)-([0-9]{4,5})(?:-(amd64|arm64))?")
QMP_SOCKET = "qmp.sock"
STOP_TIMEOUT = 90
KVM_GET_API_VERSION = 0xAE00
EMULATION_NOTICE = ("using software emulation because /dev/kvm is not usable here. Setup and agents "
                    "run several times slower and the first boot can take an hour. On a Linux x86-64 "
                    "host, enable virtualization in the firmware and add your user to the kvm group. "
                    "In Docker, pass the device: bin/orcaos-start does this when the engine allows it")
ARM64_EMULATION_NOTICE = ("using software emulation because /dev/kvm is not usable here. Setup and agents "
                          "run several times slower and the first boot can take an hour. On a Linux ARM64 "
                          "host, enable KVM and add your user to the kvm group. On macOS Docker Desktop, "
                          "the Linux engine VM has no /dev/kvm, so Docker/QEMU runs without hardware "
                          "acceleration")


def emulation_notice(arch="amd64"):
    return EMULATION_NOTICE if arch == "amd64" else ARM64_EMULATION_NOTICE


def kvm_usable(path="/dev/kvm", arch="amd64"):
    """True when this host matches arch, can open KVM, and KVM answers with the stable API version."""
    if platform.machine().lower() not in HOST_ARCHES.get(arch, ()):
        return False
    try:
        fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        return fcntl.ioctl(fd, KVM_GET_API_VERSION) == 12
    except OSError:
        return False
    finally:
        os.close(fd)


def choose_accel(requested, usable, arch="amd64"):
    """Return the QEMU accelerator for --accel auto, kvm or tcg."""
    if requested == "kvm" and not usable:
        host = "Linux x86-64" if arch == "amd64" else "Linux ARM64"
        raise ValueError(f"--accel kvm needs a usable /dev/kvm on a {host} host. "
                         "Check that virtualization is enabled and that you can open /dev/kvm, "
                         "or drop --accel to fall back to emulation")
    if requested == "tcg" or not usable:
        return "tcg"
    return "kvm"


def guest_size(profile):
    cores, ram = GUEST_SIZES[profile["preset"]]
    if set(profile["modules"]) & {"desktop", "docker"}:
        ram = max(ram, 12)
    return cores, ram


def size_mark(profile, arch="amd64"):
    cores, ram = guest_size(profile)
    suffix = "" if arch == "amd64" else "-"+arch
    return f"orcaos-size-{profile['preset']}-{ram * 1024}{suffix}"


def _marked_entries(base):
    info = json.loads(sp.run(["qemu-img", "info", "-U", "-f", "qcow2", "--output=json", base], check=True,
                             stdout=sp.PIPE, text=True).stdout)
    found = {m.groups() for m in (SIZE_MARK.fullmatch(s.get("name", "")) for s in info.get("snapshots", ())) if m}
    if len(found) > 1:
        raise ValueError("Base image records conflicting guest sizes")
    return next(iter(found), None)


def marked_size(base):
    """Return (size, MiB) recorded in a base disk by its build, or None for older disks."""
    entry = _marked_entries(base)
    return (entry[0], int(entry[1])) if entry else None


def marked_arch(base):
    """Return the guest arch recorded in a QCOW2 base disk, or None if not marked."""
    try:
        with base.open("rb") as stream:
            if stream.read(4) != b"QFI\xfb":
                return None
    except OSError:
        return None
    entry = _marked_entries(base)
    return (entry[2] or "amd64") if entry else None


def choose_size(guest, base, size=None, memory=None):
    """Pick the guest size: explicit options, then the saved choice, then the image, then Developer.

    Explicit options and image marks are saved with the guest so later boots reuse them.
    """
    path = guest/"size.json"
    saved = json.loads(regular(path).read_text()) if os.path.lexists(path) else None
    if saved is not None and (saved.get("size") not in GUEST_SIZES or type(saved.get("memory")) is not int):
        raise ValueError("Invalid saved guest size. Remove size.json from the guest state or pass --size")
    marked = None
    if base is not None and saved is None:
        found = marked_size(base)
        marked = found and {"size": found[0], "memory": found[1]}
    chosen = size or (saved or marked or {"size": "developer"})["size"]
    explicit = size is not None or memory is not None
    if memory is None:
        memory = next((s["memory"] for s in (saved, marked) if s and s["size"] == chosen),
                      GUEST_SIZES[chosen][1] * 1024)
    minimum = GUEST_SIZES[chosen][1] * 1024
    if not minimum <= memory <= MAX_MEMORY:
        raise ValueError(f"--memory must be between {minimum} and {MAX_MEMORY} MiB for --size {chosen}")
    result = {"size": chosen, "memory": memory}
    if result != saved and (explicit or marked):
        tmp = guest/".size.json.tmp"
        tmp.write_text(json.dumps(result)+"\n")
        os.replace(tmp, path)
    return chosen, memory


def regular(path):
    path = path.absolute()
    if not stat.S_ISREG(path.lstat().st_mode) or "," in str(path):
        raise ValueError("Expected a regular file with no commas in its path")
    return path


def initialize(state, base, template, *, install=False, intent=None, provision=None):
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
            if provision:
                provision(folder)
            shutil.copyfile(template, folder/"efi")
            (folder/"uuid").write_text(machine or str(uuid.uuid4()))
            (folder/"base").write_text(identity)
            disk = folder/"disk.qcow2"
            options = [disk, "64G"] if base is None else ["-F", "qcow2", "-b", base, disk]
            sp.run(["qemu-img", "create", "-q", "-f", "qcow2", *options], check=True)
            folder.rename(guest)
    if guest.is_symlink() or regular(guest/"base").read_text() != identity:
        raise ValueError("Base image changed. Restore it or choose new state")
    # A disk or firmware file that is empty or cut short would boot as a blank or broken guest.
    check_path(regular(guest/"disk.qcow2"), "disk", None if base is None else str(base))
    check_path(regular(guest/"efi"), "efi")
    return guest, str(uuid.UUID(regular(guest/"uuid").read_text()))


def qmp(path, command, timeout=5):
    """Run one QMP command on QEMU's private control socket."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        with sock.makefile("rb") as stream:
            if "QMP" not in (json.loads(stream.readline(8192) or b"null") or {}):
                raise OSError("No QMP greeting")
            for name in ("qmp_capabilities", command):
                sock.sendall(json.dumps({"execute": name, "id": name}).encode()+b"\n")
                for _ in range(32):
                    reply = json.loads(stream.readline(8192) or b"null") or {}
                    if "event" in reply:
                        continue
                    if reply.get("id") != name or "return" not in reply:
                        raise OSError(f"QMP {name} failed")
                    break
                else:
                    raise OSError("Too many QMP events")


def say(text):
    """Print a launcher message. A lost terminal or pipe never stops the launcher:
    later output is discarded so QEMU is still shut down and reaped."""
    try:
        # QEMU may hold the terminal in raw mode, which needs an explicit carriage return.
        print("OrcaOS "+text, end="\r\n", flush=True)
    except (OSError, ValueError):
        discard_output()


def discard_output():
    try:
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, sys.stdout.fileno())
        os.close(null)
        sys.stdout.flush()
    except (OSError, ValueError):
        pass


def parent_death(signum):
    """A preexec function that sends signum to the new process when its parent
    dies, even by SIGKILL. Linux only. Returns None elsewhere."""
    if not sys.platform.startswith("linux"):
        return None
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    parent = os.getpid()

    def preexec():
        # PR_SET_PDEATHSIG is 1. If the parent is already gone, act as if it just died.
        if libc.prctl(1, signum, 0, 0, 0) != 0 or os.getppid() != parent:
            os.kill(os.getpid(), signum)
    return preexec


def group_running(group):
    """True while a process of this process group is alive, not counting zombies."""
    if os.path.isdir("/proc/self"):
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat") as stat_file:
                    fields = stat_file.read().rsplit(")", 1)[1].split()
            except (OSError, IndexError):
                continue  # gone meanwhile
            if fields[0] != "Z" and int(fields[2]) == group:
                return True
        return False
    rows = sp.run(["ps", "-A", "-o", "pgid=,stat="], stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL,
                  text=True).stdout.split("\n")
    return any(len(row.split()) == 2 and int(row.split()[0]) == group and not row.split()[1].startswith("Z")
               for row in rows)


def stop_group(child, grace=10, settle=5):
    """Stop QEMU and every process in its process group. Reaps QEMU. Return its status.

    TERM goes to the whole group. After grace seconds, or sooner once QEMU itself
    has exited, KILL goes to every member still running, since a helper that
    ignores TERM can outlive QEMU. Then wait up to settle seconds for the group
    to empty. The group's ID is QEMU's PID, and QEMU is reaped only at the end:
    until then its PID, and so the group ID, cannot be given to another process,
    so no signal can reach an unrelated group.
    """
    group = child.pid

    def signal_group(number):
        try:
            os.killpg(group, number)
        except ProcessLookupError:
            pass

    signal_group(signal.SIGTERM)
    deadline = time.monotonic()+grace
    while time.monotonic() < deadline and group_running(group):
        if not alive_unreaped(child.pid):
            # QEMU has gone. Give its helpers a moment for TERM, then KILL them.
            deadline = min(deadline, time.monotonic()+0.5)
        time.sleep(0.05)
    if group_running(group):
        signal_group(signal.SIGKILL)
        deadline = time.monotonic()+settle
        while time.monotonic() < deadline and group_running(group):
            time.sleep(0.05)
    return child.wait()


def alive_unreaped(pid):
    """True while pid runs. A zombie, exited but not reaped, is not alive."""
    if os.path.isdir("/proc/self"):
        try:
            with open(f"/proc/{pid}/stat") as stat_file:
                return stat_file.read().rsplit(")", 1)[1].split()[0] != "Z"
        except (OSError, IndexError):
            return False
    state = sp.run(["ps", "-o", "stat=", "-p", str(pid)], stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL,
                   text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def supervise(command, stop_timeout, control=QMP_SOCKET):
    """Run QEMU and turn SIGTERM, SIGINT or SIGHUP into a clean guest shutdown.

    The first signal presses the virtual power button through QMP and waits up to
    stop_timeout seconds. A second signal, a missing QMP socket or the timeout
    stops QEMU at once. The signal handlers only record the request; the loop
    below acts on it, so a lost terminal cannot interrupt the shutdown.

    QEMU runs in its own session and process group, so a forced stop ends
    everything QEMU started. On Linux QEMU is also killed if the launcher is.
    Every exit path reaps QEMU. A forced stop returns a failure status even when
    QEMU exits 0.
    """
    requests = []

    def record(signum, frame):
        requests.append(signum)

    # Handlers are in place before QEMU starts, so no signal is lost in between.
    numbers = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    previous = {number: signal.signal(number, record) for number in numbers}
    child, code, forced, deadline, handled, at_once = None, None, False, None, 0, False
    try:
        # QEMU keeps the inheritable state lock (close_fds=False).
        child = sp.Popen(command, close_fds=False, start_new_session=True,
                         preexec_fn=parent_death(signal.SIGKILL))
        while True:
            try:
                code = child.wait(timeout=0.2)
                break
            except sp.TimeoutExpired:
                pass
            now = time.monotonic()
            while handled < len(requests):
                handled += 1
                if deadline is not None:
                    say("stopping QEMU now")
                    deadline, at_once = now, True
                    continue
                deadline = now+stop_timeout
                say(f"shutting down the guest (up to {stop_timeout} s). Signal again to stop at once")
                try:
                    qmp(control, "system_powerdown")
                except (OSError, ValueError) as error:
                    say(f"clean shutdown unavailable ({error}). Stopping QEMU")
                    deadline, at_once = now, True
            if deadline is not None and time.monotonic() >= deadline:
                if not at_once:
                    say("the guest did not power off in time. Stopping QEMU")
                forced = True
                code = stop_group(child)
                break
    finally:
        if child is not None and child.poll() is None:
            forced = True
            code = stop_group(child)
        for number, handler in previous.items():
            signal.signal(number, handler)
    code = 128 - code if code < 0 else code
    return (code or 128+signal.SIGTERM) if forced else code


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
    parser.add_argument("--accel", choices=("auto", "kvm", "tcg"), default="auto",
                        help="auto (default) uses KVM when /dev/kvm is usable and emulation otherwise")
    parser.add_argument("--kvm", dest="accel", action="store_const", const="kvm", help=argparse.SUPPRESS)
    parser.add_argument("--public-key", type=Path, help="Trusted Ed25519 public key file for a managed VM")
    parser.add_argument("--ssh", type=int, default=2222, help="Loopback SSH port (default 2222)")
    parser.add_argument("--local-identity", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--stop-timeout", type=int, default=STOP_TIMEOUT, metavar="SECONDS",
                        help="On SIGTERM or SIGINT, wait this long for a clean guest shutdown "
                             f"before stopping QEMU (default {STOP_TIMEOUT})")
    parser.add_argument("--size", choices=GUEST_SIZES,
                        help="Guest size. Default: the size saved with this guest, else the size "
                             "recorded in the image, else developer. Saved for later boots")
    parser.add_argument("--memory", type=int, metavar="MiB",
                        help="Guest RAM in MiB (minimum 8192 for minimal or 16384 for developer, "
                             "maximum 32768). Saved for later boots")
    parser.add_argument("--arch", choices=ARCHES,
                        help="Guest architecture (default: detected from the base disk, else amd64)")
    args = parser.parse_args()
    if not 1 <= args.stop_timeout <= 3600:
        parser.error("--stop-timeout must be between 1 and 3600 seconds")
    if args.memory is not None and not 8192 <= args.memory <= MAX_MEMORY:
        parser.error(f"--memory must be between 8192 and {MAX_MEMORY} MiB")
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
    base = None if installer else regular(args.base)
    marked = marked_arch(base) if base is not None else None
    if args.arch and marked and args.arch != marked:
        parser.error(f"Base image is for {marked}, not {args.arch}")
    env_arch = os.environ.get("ORCAOS_ARCH") if Path("/.dockerenv").exists() else None
    arch = args.arch or marked or (env_arch if env_arch in ARCHES else None) or "amd64"
    code_fw, vars_fw = FIRMWARE_FILES[arch]
    if installer and not args.media and (args.cache or args.usb):
        parser.error("--cache and --usb require --media")
    if not 1024 <= args.ssh <= 65535:
        parser.error("--ssh must be between 1024 and 65535")
    public = read_public(args.public_key) if args.public_key else None
    if Path("/.dockerenv").exists():
        if "ORCAOS_PUBLIC_KEY" in os.environ:
            if args.public_key:
                parser.error("Specify only one public key")
            public = public_key(os.environ["ORCAOS_PUBLIC_KEY"])
        # A direct QCOW2 starter can itself be containerized. It uses the keypair
        # initialize() creates in guest/, even on the first boot.
        if not public and (intent is not None or not args.local_identity):
            parser.error("Supply the host public key via ORCAOS_PUBLIC_KEY or --public-key")
    guest, machine = initialize(args.state, base, vars_fw, install=bool(installer and args.media),
                                intent=intent, provision=lambda folder: create_identity(folder, public))
    saved = read_public(guest/"identity.pub")
    if public and saved != public:
        parser.error("Public key mismatch. Restore the original key or use fresh state")
    if os.path.lexists(guest/"identity"):
        identity(guest)
    elif not public:
        parser.error("Supply the original --public-key or restore the host identity")
    if preparing:
        sp.run(["qemu-img", "check", "-q", "-f", "qcow2", guest/"disk.qcow2"], check=True)
        # Persist the new identity and directory rename before acknowledging the host.
        for path in (guest/"identity.pub", guest/"uuid", guest/"base", guest/"efi", guest/"disk.qcow2", guest, args.state):
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        print("ORCAOS INITIALIZED", machine, flush=True)
        return
    try:
        size, memory = choose_size(guest, base, args.size, args.memory)
    except ValueError as error:
        parser.error(str(error))
    try:
        usable = kvm_usable() if arch == "amd64" else kvm_usable(arch=arch)
        accel = choose_accel(args.accel, usable, arch)
    except ValueError as error:
        parser.error(str(error))
    cores = GUEST_SIZES[size][0]
    print(f"OrcaOS starting the {size} size with {cores} vCPUs and {memory} MiB RAM", flush=True)
    if accel == "kvm":
        print("OrcaOS using KVM hardware acceleration", flush=True)
    else:
        say(emulation_notice(arch) if args.accel == "auto" else "using software emulation as requested (--accel tcg)")
    if arch == "amd64":
        qemu_bin, machine_type, cpu = "qemu-system-x86_64", "q35", ("host" if accel == "kvm" else "max")
    else:
        # Ubuntu 2173906: the pinned AAVMF cannot initialize -cpu max under TCG; use neoverse-n1.
        qemu_bin = "qemu-system-aarch64"
        machine_type = "virt,gic-version=host" if accel == "kvm" else "virt"
        cpu = "host" if accel == "kvm" else "neoverse-n1"
    command = [qemu_bin, "-machine", machine_type, "-accel", accel,
               "-cpu", cpu, "-smp", str(cores), "-m", str(memory),
               "-uuid", machine, "-nodefaults", "-display", "none", "-monitor", "none",
               "-qmp", f"unix:{QMP_SOCKET},server=on,wait=off",
               "-chardev", "stdio,id=tty,signal=off", "-serial", "chardev:tty",
               *qemu_network(args.ssh, public=saved), "-rtc", "base=utc,clock=host",
               "-device", "virtio-rng-pci",
               "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={code_fw}",
               "-drive", "if=pflash,unit=1,format=raw,file=efi"]
    if installer:
        command.extend(installer(args))
    else:
        command.extend(["-drive", "if=virtio,format=qcow2,file=disk.qcow2"])
        if args.cache:
            command.extend(["-drive", f"if=virtio,format=raw,readonly=on,file={regular(args.cache)}"])
    if not (installer and args.media):
        print(f"SSH on 127.0.0.1:{args.ssh} after ORCAOS READY. Verify the guest fingerprint below.", flush=True)
    os.chdir(guest)
    if os.path.lexists(QMP_SOCKET):
        if not stat.S_ISSOCK(os.lstat(QMP_SOCKET).st_mode):
            parser.error(f"Unexpected {guest/QMP_SOCKET}")
        os.unlink(QMP_SOCKET)
    return supervise(command, args.stop_timeout)


if __name__ == "__main__":
    sys.exit(main())
