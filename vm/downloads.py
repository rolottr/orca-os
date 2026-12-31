"""Start the published downloads: the Docker archive and the QCOW2 disk.

bin/orcaos-start uses these helpers for --download. A download is checked
against the SHA256SUMS file from the same release before it is used.
"""
import hashlib
import json
import os
from pathlib import Path
import platform as host_platform
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess as sp
import sys
import tempfile
import uuid

from orcaos.common import ROOT, atomic, read, require
from . import release
from .release import release_names
from .backup import check_tag, image_ids, retire, write_own
from .launch import GUEST_SIZES, MAX_MEMORY, STOP_TIMEOUT, parent_death
from .tunnel import pin_host, ssh

GIB = 1 << 30
DOCKER_NAME = re.compile(r"orcaos-([0-9a-f]{12})-(amd64|arm64)(-minimal)?(\.runner-arm64)?\.docker\.tar\.gz")
QCOW2_NAME = re.compile(r"orcaos-([0-9a-f]{12})-(amd64|arm64)(-minimal)?\.qcow2")
SUMS_LINE = re.compile(r"([0-9a-f]{64}) [ *]([A-Za-z0-9._-]+)")
FIRMWARE = Path("/usr/share/OVMF")
ARM64_FIRMWARE = Path("/usr/share/AAVMF")
HOST_ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
# Guest RAM in GiB chosen with bin/orcaos-start --memory, kept in the VM folder.
MEMORY_FILE = "memory.json"


def kit_revision(root=ROOT):
    """The full commit of this installer kit or checkout. A checkout need not be clean."""
    marker = root/"REVISION"
    if marker.is_file():
        commit = marker.read_text().strip()
    else:
        commit = sp.check_output(["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
                                 text=True, stderr=sp.DEVNULL).strip()
    require(re.fullmatch("[0-9a-f]{40}", commit), "Cannot read the revision of this OrcaOS kit.")
    return commit


def describe(path):
    """Parse a release file name into its format, arch, profile size, revision and Docker tag."""
    name = path.name
    docker, qcow2 = DOCKER_NAME.fullmatch(name), QCOW2_NAME.fullmatch(name)
    if docker and docker[2] == "arm64" and docker[4]:
        docker = None
    require(docker or qcow2,
            f"{name} is not an OrcaOS Docker archive or QCOW2 disk. Keep the original release file name, "
            "for example orcaos-<rev12>-amd64.qcow2, orcaos-<rev12>-arm64.qcow2 or "
            "orcaos-<rev12>-amd64-minimal.docker.tar.gz.")
    match = docker or qcow2
    rev12, arch, minimal = match[1], match[2], bool(match[3])
    info = dict(file=name, revision=rev12, arch=arch, preset="minimal" if minimal else "developer",
                format="docker" if docker else "qcow2")
    if docker:
        arm_runner = arch == "arm64" or bool(match[4])
        info["platform"] = "linux/arm64" if arm_runner else "linux/amd64"
        info["tag"] = release_names(rev12, info["preset"], info["platform"], arch)[3]
    return info


def same_release(info, revision=None):
    """A new VM uses a download from the same release as this kit."""
    revision = revision or kit_revision()
    require(revision.startswith(info["revision"]),
            f"{info['file']} belongs to OrcaOS revision {info['revision']}, but this kit is {revision[:12]}. "
            "Use the installer kit from the same release as the download.")


def expected_digest(path, sums=None):
    """The digest SHA256SUMS lists for this exact file name, from one checked read of SHA256SUMS."""
    sums = Path(sums) if sums else path.parent/"SHA256SUMS"
    require(os.path.lexists(sums), f"Missing {sums}. Download SHA256SUMS from the same release into "
            f"{path.parent} or pass --sums FILE.")
    data, report = release.trusted_sums(sums)
    if report:
        print("OrcaOS release signature checked:", report, flush=True)
    found = release.entries(data, sums.name).get(path.name)
    require(found, f"{sums.name} has no entry for {path.name}. "
            "Keep the original file name and use SHA256SUMS from the same release.")
    return found


def check_file(path):
    require(os.path.lexists(path), f"Cannot find {path}. Check the path to the downloaded file.")
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and "," not in str(path) and ":" not in str(path),
            f"Use the downloaded file itself at a path without commas or colons, not a link: {path}")


def hash_copy(source, dest=None):
    """Return the SHA-256 of source, optionally copying it to dest in the same pass."""
    digest = hashlib.sha256()
    out = dest.open("xb") if dest else None
    try:
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
                if out:
                    out.write(chunk)
        if out:
            out.flush()
            os.fsync(out.fileno())
    finally:
        if out:
            out.close()
    return digest.hexdigest()


def verify(path, sums=None, dest=None, expected=None):
    """Check a download against SHA256SUMS, or against the digest a VM recorded
    when it was created. With dest, verify the private copy instead."""
    check_file(path)
    against = "SHA256SUMS" if expected is None else "the file this VM was created from"
    expected = expected or expected_digest(path, sums)
    print(f"Checking {path.name} against {against}. This reads the whole file once.", flush=True)
    digest = hash_copy(path, dest)
    if digest != expected:
        if dest:
            dest.unlink()
        raise ValueError(f"{path.name} does not match {against}. Download it again and do not use this copy.")
    return digest


def load(docker, path, info, platform, sums=None, staging=None, receipt=None, journal=None):
    """Verify and import a Docker archive. Return the local image ID.

    The archive is copied into a private folder while it is hashed, and Docker
    loads that verified copy, so a later change to the download cannot reach
    Docker. The loaded image's ID must be one the copy proves by content.

    A new VM needs a download from this kit's release, checked against
    SHA256SUMS. To reload the image of an existing VM, pass its download
    receipt instead: the file must then be the one the VM was created from, by
    name and digest, whatever release this kit is.

    journal, for a new VM, records the private copy's folder in the VM folder
    before it is made, so a retry after an abrupt stop can set it aside, see
    backup.Journal.
    """
    if platform != info["platform"]:
        if platform == "linux/arm64":
            hint = "Download the arm64 Docker archive (native guest) or the amd64 runner-arm64 Docker archive for this engine."
        else:
            hint = "Download the plain amd64 Docker archive for this engine."
        raise ValueError(f"{info['file']} is for {info['platform']} Docker engines, "
                         f"but this engine is {platform}. {hint}")
    if receipt is None:
        same_release(info)
    else:
        require(info["file"] == receipt.get("file") and re.fullmatch("[0-9a-f]{64}", receipt.get("sha256", "")),
                f"This VM was created from {receipt.get('file')}. Pass that file to reload its image.")
    work = Path(staging or tempfile.gettempdir())/(".load-"+uuid.uuid4().hex)
    if journal is not None:
        journal.plan(work.name, "dir")
    os.mkdir(work, 0o700)
    try:
        copy = work/path.name
        digest = verify(path, sums, dest=copy, expected=receipt and receipt["sha256"])
        proven = image_ids(copy, expected_tag=info["tag"])
        require(proven, f"Cannot verify the image ID in {path.name}. Nothing was loaded.")
        # The verified archive is the release's, saved under its release tag. docker load would move that tag,
        # so it loads only while the tag is free; a tag on the same image is reused.
        if check_tag(docker, info["tag"], None, proven):
            print(f"Docker already has the image in {path.name} as {info['tag']}. Using it.", flush=True)
        else:
            print(f"Importing {path.name} into Docker. This can take a few minutes.", flush=True)
            result = sp.run([*docker, "load", "-i", str(copy)], stdin=sp.DEVNULL, stdout=sp.PIPE,
                            stderr=sp.STDOUT, text=True)
            for old in re.findall(r"renaming the old one with ID (sha256:[0-9a-f]{64})", result.stdout):
                if old not in proven:
                    print(f"Docker moved {info['tag']} from image {old} during import. "
                          f"Recover its tag with docker image tag {old} NEW-NAME.", file=sys.stderr, flush=True)
            if result.returncode:
                raise ValueError(f"Docker could not load {path.name}. {result.stdout[-500:]}")
            loaded = re.findall(r"^Loaded image: (\S+)\s*$", result.stdout, re.M)
            require(loaded == [info["tag"]], f"{path.name} did not contain the image {info['tag']}.")
    finally:
        # This run's own private copy of the download.
        shutil.rmtree(work, ignore_errors=True)
    meta, = json.loads(sp.check_output([*docker, "image", "inspect", info["tag"]], text=True))
    require(re.fullmatch("sha256:[0-9a-f]{64}", meta["Id"]) and
            meta["Os"]+"/"+meta["Architecture"] == platform, "The imported image has the wrong platform.")
    require(meta["Id"] in proven, f"The Docker tag {info['tag']} now points to {meta['Id']}. "
            f"The verified archive identifies {', '.join(sorted(proven))}. Check for another import.")
    return meta["Id"], dict(info, sha256=digest)


# Direct QCOW2 launches on a Linux host.

def host_ready(arch="amd64"):
    if not sys.platform.startswith("linux"):
        if arch == "arm64":
            raise ValueError("The ARM64 QCOW2 download runs directly with QEMU on Linux ARM64. "
                             "On macOS Apple silicon, use the arm64 Docker archive (emulated in Docker Desktop) "
                             "or the native Apple Virtualization guide in docs/setup-by-hand.md.")
        raise ValueError("The QCOW2 download runs directly only on Linux. On macOS or Windows use the Docker "
                         "archive for your engine instead.")
    machine = host_platform.machine()
    host_arch = HOST_ARCHES.get(machine.lower())
    if host_arch != arch:
        if arch == "arm64":
            raise ValueError(f"This ARM64 QCOW2 download needs an ARM64 Linux host (this host is {machine}). "
                             "Download the amd64 QCOW2 instead.")
        raise ValueError(f"This amd64 QCOW2 download needs an x86-64 Linux host (this host is {machine}). "
                         "Download the arm64 QCOW2 for native ARM64, or use the amd64 runner-arm64 Docker archive.")
    if arch == "arm64":
        missing = [name for name in ("qemu-system-aarch64", "qemu-img") if not shutil.which(name)]
        missing += [str(ARM64_FIRMWARE/n) for n in ("AAVMF_CODE.fd", "AAVMF_VARS.fd")
                    if not (ARM64_FIRMWARE/n).is_file()]
        require(not missing, "Install QEMU for ARM64, qemu-img and Ubuntu's AAVMF firmware first "
                "(on Ubuntu or Debian: sudo apt install qemu-system-arm qemu-utils qemu-efi-aarch64). Missing: "
                + ", ".join(missing))
    else:
        missing = [name for name in ("qemu-system-x86_64", "qemu-img") if not shutil.which(name)]
        missing += [str(FIRMWARE/n) for n in ("OVMF_CODE_4M.fd", "OVMF_VARS_4M.fd") if not (FIRMWARE/n).is_file()]
        require(not missing, "Install QEMU for x86-64, qemu-img and Ubuntu's OVMF firmware first "
                "(on Ubuntu or Debian: sudo apt install qemu-system-x86 qemu-utils ovmf). Missing: "
                + ", ".join(missing))


def memory_available():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) << 10
    raise ValueError("Cannot read the available host memory.")


def check_host(cores, memory, hint=""):
    cpus = os.cpu_count() or 0
    available = memory_available()
    require(cpus >= cores, f"This VM needs {cores} CPUs and the host has {cpus}.")
    require(available >= (memory + 1) * GIB,
            f"This VM needs {memory + 1} GiB of free memory and the host has {available >> 20} MiB available. "
            "Close other programs and retry."+hint)


def guest_memory(state, preset, requested=None, floor=None):
    """Guest RAM in GiB: --memory when given, then the size saved with the VM,
    then the profile default (floor, for a local build). Nothing is saved here:
    save_memory() keeps a given value once the VM's resources were checked."""
    default = floor or GUEST_SIZES[preset][1]
    path = state/MEMORY_FILE
    if requested is None and os.path.lexists(path):
        requested = read(path).get("memory") if path.is_file() and not path.is_symlink() else None
        require(type(requested) is int and default <= requested <= MAX_MEMORY >> 10,
                f"Invalid {path}. Move it aside, or pass --memory to choose the guest RAM again.")
        return requested
    if requested is None:
        return default
    require(default <= requested <= MAX_MEMORY >> 10,
            f"--memory must be between {default} and {MAX_MEMORY >> 10} GiB for {preset}.")
    return requested


def save_memory(state, memory):
    """Keep a --memory value for later starts. Call it under the VM lock, after the resource checks."""
    atomic(state/MEMORY_FILE, dict(memory=memory), 0o600)


def way_back(memory, default):
    """The part of a resource refusal that names the smaller, default size."""
    return (f" To start with the default {default} GiB instead, repeat the command with --memory {default}."
            if memory > default else "")


MEMORY_OPEN = ("The VM is open, so --memory cannot change its size now. Shut it down with sudo poweroff "
               "in the guest, then repeat the command with --memory.")


def start_command(state):
    """The command that starts or reopens the VM in state, written as this starter was run."""
    slot = state.name.removeprefix(".orcaos-")
    starter = sys.argv[0] if sys.argv[0].endswith("orcaos-start") else "bin/orcaos-start"
    return shlex.quote(starter) + (f" --name {slot[3:]}" if slot.startswith("vm-") else
                                   " --profile minimal" if slot == "minimal" else "")


def stopped_message(state):
    command = start_command(state)
    return f"The VM was shut down. To start it again, run: {command}\nTo back it up while it is stopped: {command} --backup DIR"


def waiting_message(state):
    return (f"Waiting for shutdown or reboot. To open another shell, run {start_command(state)} in another "
            "terminal. Ctrl+C shuts the VM down cleanly.")


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def guest_alias(guest):
    return "orcaos-"+(guest/"uuid").read_text().strip()


def direct_shell(state, port, action=None):
    guest = state/"qemu"/"guest"
    opts = ssh(guest, dict(instance=guest_alias(guest), backend="qemu", ssh=port))
    if action:
        return action(opts)
    print("Opening the private guest shell. Use orcaos connect for optional sign-in or mobile pairing. "
          "Use sudo poweroff to shut down.", flush=True)
    return sp.call([*opts, "orca@127.0.0.1"])


def direct_attach(state, action=None):
    """Open another shell, or run action, on a QCOW2 VM that is already running in another terminal."""
    session = read(state/"session.json")
    port = session["port"]
    require(type(port) is int and 1024 <= port <= 65535, "Invalid session record.")
    return direct_shell(state, port, action)


def prepare_direct(state, path, info, sums=None, journal=None, *, expected=None):
    """Copy and verify a QCOW2 download into the private VM directory and save its receipt.

    journal, for a new VM, records each file before it is made, so a retry
    after an abrupt stop can set them aside, see backup.Journal. A file left
    at one of these names is never overwritten.
    """
    receipt = state/"guest.json"
    base = state/"base.qcow2"
    part = state/".base.qcow2.part"
    same_release(info)
    for file in (part, base):
        require(not os.path.lexists(file), f"{file} is in the way. Nothing was changed. Move it out of {state}, "
                "then repeat the same command.")
        if journal is not None:
            journal.plan(file.name, "file")
    digest = verify(path, sums, dest=part, expected=expected)
    part.chmod(0o400)
    require(not os.path.lexists(base), f"{base} appeared while the download was checked. Nothing was replaced.")
    os.rename(part, base)
    atomic(receipt, dict(download=dict(info, sha256=digest)), 0o600)


def run_direct(state, launcher=ROOT/"vm/launch.py", *, action=None, memory=None):
    """Start a saved QCOW2 VM through vm/launch.py and open its shell after setup."""
    record = read(state/"guest.json")["download"]
    require(record["format"] == "qcow2" and record["preset"] in GUEST_SIZES, "Invalid VM receipt.")
    arch = record.get("arch", "amd64")
    host_ready(arch)
    cores, default = GUEST_SIZES[record["preset"]]
    asked, memory = memory, guest_memory(state, record["preset"], memory)
    check_host(cores, memory, way_back(memory, default))
    if asked is not None:
        save_memory(state, memory)
    port = free_port()
    # Replaces only a port file a killed run left: under the VM lock nothing else writes it.
    write_own(state/"session.json", json.dumps(dict(port=port), sort_keys=True)+"\n", replace=True)
    extra = ["--arch", arch] if arch != "amd64" else []
    command = [sys.executable, "-I", str(launcher), "--local-identity", "--base", str(state/"base.qcow2"),
               "--state", str(state/"qemu"), "--ssh", str(port), "--size", record["preset"],
               "--memory", str(memory * 1024), "--stop-timeout", str(STOP_TIMEOUT), *extra]
    print(f"Starting {record['preset']} with {cores} vCPUs and {memory} GiB RAM. "
          "The private shell opens automatically after setup.", flush=True)
    # A separate session keeps the terminal's Ctrl+C away from QEMU. The
    # starter forwards it to the launcher, which powers the guest down cleanly.
    # If the starter itself is killed, the launcher gets SIGTERM and does the
    # same. The launcher in turn takes QEMU down with it if it is killed.
    env = {k: v for k, v in os.environ.items() if k not in ("ORCAOS_GUEST", "ORCAOS_PUBLIC_KEY", "ORCAOS_ARCH")}
    proc = sp.Popen(command, stdin=sp.DEVNULL, stdout=sp.PIPE, start_new_session=True, env=env,
                    preexec_fn=parent_death(signal.SIGTERM))
    try:
        return supervise_direct(proc, state, port, action)
    finally:
        if proc.poll() is None:
            # Any failure here, such as a changed host key, still powers the guest down cleanly.
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(STOP_TIMEOUT + 30)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()
        retire(state/"session.json")


def relay(line):
    if line.startswith((b"ORCAOS ", b"OrcaOS ")):
        print(line.decode(errors="replace").strip(), flush=True)


def supervise_direct(proc, state, port, action=None):
    opened = False
    previous = {number: signal.signal(number, signal.default_int_handler)
                for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        try:
            for line in proc.stdout:
                if line.startswith(b"ORCAOS SSH orca "):
                    guest = state/"qemu"/"guest"
                    pin_host(guest, guest_alias(guest), line.removeprefix(b"ORCAOS SSH orca ").decode().strip())
                    opened = True
                    if action:
                        direct_shell(state, port, action)
                        continue
                    direct_shell(state, port)
                    print(waiting_message(state), flush=True)
                else:
                    relay(line)
                    if line.startswith(b"ORCAOS SETUP FAILED"):
                        require(not action, "Guest setup failed. Repeat --upgrade to retry.")
                        print("This window cannot answer the console menu. Press Ctrl+C to shut the VM "
                              "down, then repeat the same command to retry.", flush=True)
        except KeyboardInterrupt:
            print(f"Shutting down the VM cleanly (up to {STOP_TIMEOUT} s). Press Ctrl+C again to stop it at once.",
                  flush=True)
            proc.send_signal(signal.SIGTERM)
            while True:
                try:
                    for line in proc.stdout:
                        relay(line)
                    break
                except KeyboardInterrupt:
                    proc.send_signal(signal.SIGTERM)
            proc.wait()
            sys.exit(stopped_message(state))
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    require(proc.wait() == 0 and opened, "The VM stopped before completing the session.")
