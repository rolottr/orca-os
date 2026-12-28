import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import re
import subprocess as sp
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ETC = Path("/etc/orcaos")
STATE = Path("/var/lib/orcaos")
OPT = Path("/opt/orcaos")
CACHE = STATE/"cache"
PATH = "/opt/orcaos/current/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ARCH = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64"}.get(platform.machine())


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
            run("systemd-detect-virt", "--vm") in ("apple", "qemu", "kvm"), "GUEST-ONLY")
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
