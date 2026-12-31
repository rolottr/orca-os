from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import re
import subprocess as sp
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
ETC = Path("/etc/orcaos")
STATE = Path("/var/lib/orcaos")
OPT = Path("/opt/orcaos")
CACHE = STATE/"cache"
# Written once, durably, when first setup has finished on any installation
# route. SSH, the boot announcement and automatic security updates wait for it.
COMPLETE = ETC/"setup-complete"
# Ubuntu's daily APT services. OrcaOS runs them under the writer lock.
APT_DAILY = ("apt-daily.service", "apt-daily-upgrade.service")
PATH = "/opt/orcaos/current/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ARCH = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64"}.get(platform.machine())
GUEST_VMS = {"apple", "qemu", "kvm", "amazon", "google", "vmware", "microsoft", "oracle"}


def progress(text, last=False):
    """One updating progress line on stderr, never on stdout. Without a terminal only the last one is shown."""
    if sys.stderr.isatty():
        print("\r"+text, end="\n" if last else "", file=sys.stderr, flush=True)
    elif last:
        print(text, file=sys.stderr, flush=True)


def copy_stream(source, target, verb):
    """Copy a byte stream in 1 MiB chunks with a progress line such as "Exported 2.1 GiB"."""
    done = shown = 0
    for chunk in iter(lambda: source.read(1 << 20), b""):
        target.write(chunk)
        done += len(chunk)
        if done - shown >= 64 << 20:
            shown = done
            progress(f"{verb} {done / (1 << 30):.1f} GiB")
    progress(f"{verb} {done / (1 << 30):.1f} GiB.", last=True)
    return done


def require(test, error):
    if not test:
        raise ValueError(error)


def unique(items):
    result = dict(items)
    require(len(items) == len(result), "DUPLICATE-KEY")
    return result


def read(path):
    return json.loads(path.read_text(), object_pairs_hook=unique)


def atomic(path, value, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write((value if isinstance(value, str) else json.dumps(value, sort_keys=True)+"\n").encode())
        os.fchmod(tmp.fileno(), mode)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def run(*args, timeout=180, **kw):
    # Captured commands are unattended. APT can stop on terminal job control
    # even with stdout redirected. Preserve explicit pipes and input payloads.
    if kw.get("input") is None:
        kw.setdefault("stdin", sp.DEVNULL)
    return sp.run(args, check=True, stdout=sp.PIPE, text=True, timeout=timeout, **kw).stdout.strip()


def updating():
    """True while Ubuntu's automatic APT run holds or is about to take the writer lock."""
    return any(run("systemctl", "show", "-p", "ActiveState", "--value", unit) in
               ("active", "activating", "deactivating", "reloading") for unit in APT_DAILY)


@contextmanager
def writer(state=STATE, limit=1800, pause=5):
    """Hold the lock that serialises every OrcaOS change and Ubuntu's automatic updates.

    Another OrcaOS change is refused at once. A running security update is
    waited for, up to limit seconds, since it holds the lock for its whole run.
    """
    with (state/"writer").open("a") as mutex:
        deadline = time.monotonic()+limit
        told = False
        while True:
            try:
                fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                pass
            if not updating():
                # The holder may have just finished. Try once more before refusing.
                try:
                    fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    raise ValueError("WRITER-BUSY") from None
            require(time.monotonic() < deadline, "SECURITY-UPDATE-RUNNING")
            if not told:
                print("OrcaOS waiting for automatic security updates to finish", file=sys.stderr, flush=True)
                told = True
            time.sleep(pause)
        yield mutex


def emulated():
    """True in a guest that QEMU runs under software emulation (TCG), several times slower than KVM."""
    try:
        return run("systemd-detect-virt", "--vm", timeout=15) == "qemu"
    except (OSError, sp.SubprocessError):
        return False


def scaled(seconds, factor=3):
    """A wait that stretches under software emulation."""
    return seconds*factor if emulated() else seconds


def username(name):
    require(re.fullmatch("[a-z][a-z0-9_-]{1,30}", name) and name not in
            "root ubuntu admin sudo daemon bin sys sync nobody systemd postgres docker sshd www-data "
            "operator games mail news lp man proxy backup list irc uuidd messagebus landscape".split(),
            "RESERVED-USER")
    return name


def guard():
    require(not Path("/etc/t3os").exists(), "LEGACY: export projects and rebuild a fresh guest")
    require(ROOT == OPT/"rescue" and os.geteuid() == 0 and
            'VERSION_ID="26.04"' in Path("/etc/os-release").read_text() and
            Path("/sys/firmware/efi").is_dir() and
            run("systemd-detect-virt", "--vm") in GUEST_VMS, "GUEST-ONLY")
    info = read(ETC/"instance.json")
    require(info["arch"] == ARCH and info["machine"] == Path("/etc/machine-id").read_text().strip()
            and info["instance"] == Path("/var/lib/cloud/data/instance-id").read_text().strip()
            and sha(ROOT/"manifest.json") == info["manifest"], "INSTANCE-MISMATCH")
    for path, digest in read(ROOT/"manifest.json").items():
        require(sha(ROOT/path) == digest, "PAYLOAD-DIGEST")
    user = username(info["user"])
    require(pwd.getpwnam(user).pw_uid >= 1000, "SYSTEM-USER")
    return user


def as_user(user, *args, **kw):
    pw = pwd.getpwnam(user)
    runtime = "/run/user/"+str(pw.pw_uid)
    return run("runuser", "-u", user, "--", "env", "-i", "PATH="+PATH, "HOME="+pw.pw_dir,
               "USER="+user, "LOGNAME="+user, "SHELL=/bin/bash", "LANG=C.UTF-8",
               "XDG_RUNTIME_DIR="+runtime, "DBUS_SESSION_BUS_ADDRESS=unix:path="+runtime+"/bus",
               "ORCA_INSTANCE_ID="+read(ETC/"instance.json")["instance"],
               "ORCA_USER_DATA_PATH="+pw.pw_dir+"/.local/share/orcaos/orca", *args,
               cwd=pw.pw_dir, **kw)
