import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess as sp
import sys
import time

from .common import ETC, OPT, PATH, ROOT, STATE, as_user, atomic, guard, read, require, run


def manager(user, *args, **kw):
    return as_user(user, "systemctl", "--user", *args, **kw)


def check_sudo_rules():
    for path in Path("/etc/sudoers.d").iterdir():
        if "." in path.name or path.name in ("99-orcaos", "README"):
            continue
        require(not path.is_symlink() and path.is_file() and not any(
            line.strip() and not line.lstrip().startswith("#") for line in path.read_text().splitlines()),
            "INHERITED-SUDOERS")


def configure(user):
    from .modules import delegate
    check_sudo_rules()
    pw = pwd.getpwnam(user)
    info = read(ETC/"instance.json")
    user_unit = f"user@{pw.pw_uid}.service"
    console = info["console"]
    if console in ("ttyS0", "ttyAMA0"):
        # Start the lingering manager outside login's 60 s PAM window. A
        # failed manager must not prevent a password login for recovery.
        system = Path("/etc/systemd/system")
        getty = system/f"serial-getty@{console}.service.d"
        getty.mkdir(exist_ok=True)
        atomic(getty/"90-orcaos-login.conf", f"[Unit]\nWants={user_unit}\nAfter={user_unit}\n")
        manager_dir = system/(user_unit+".d")
        manager_dir.mkdir(exist_ok=True)
        atomic(manager_dir/"90-orcaos-start.conf", "[Service]\nTimeoutStartSec=180\n")
    # Even a PAM session can start the user manager before enable-linger.
    delegate(user, prepare=True)
    env = dict(PATH=PATH, HOME=pw.pw_dir, SHELL="/bin/bash",
               ORCA_USER_DATA_PATH=pw.pw_dir+"/.local/share/orcaos/orca",
               ORCA_INSTANCE_ID=info["instance"])
    atomic(ETC/"environment", "".join(f"{k}={v}\n" for k,v in env.items()))
    atomic(Path("/etc/profile.d/orcaos.sh"), f'if [ "$(id -u)" = {pw.pw_uid} ]; then\nset -a\n. /etc/orcaos/environment\nset +a\nfi\n')
    Path("/etc/environment.d").mkdir(exist_ok=True)
    Path("/etc/systemd/user").mkdir(exist_ok=True)
    atomic(Path("/etc/environment.d/90-orcaos.conf"), "PATH="+PATH+"\n")
    drop = Path("/etc/sudoers.d/99-orcaos")
    candidate = drop.with_suffix(".new")
    atomic(candidate, f"{user} ALL=(ALL:ALL) NOPASSWD: ALL\n", 0o440)
    run("visudo", "-cf", candidate)
    os.replace(candidate, drop)
    run("visudo", "-c")
    guest = ROOT/"guest"
    shutil.copyfile(guest/"AGENTS.md", ETC/"AGENTS.md")
    shutil.copyfile(guest/"firewall.nft", Path("/etc/nftables.conf"))
    run("systemctl", "enable", "nftables")
    run("systemctl", "restart", "nftables")
    from .access import management
    management()
    for unit in (guest/"systemd/user").glob("*"):
        shutil.copyfile(unit, Path("/etc/systemd/user")/unit.name)
    run("loginctl", "enable-linger", user)
    run("systemctl", "start", user_unit, timeout=210)
    as_user(user, "sudo", "-k")
    require(as_user(user, "sudo", "-n", "id", "-u") == "0", "SUDO")
    as_user(user, "mkdir", "-p", "-m700", env["ORCA_USER_DATA_PATH"])
    manager(user, "daemon-reload")
    manager(user, "enable", "orcaos-server.service")


def listening(deadline):
    remaining = deadline-time.monotonic()
    if remaining <= 0:
        return False
    rows = run("ss", "-Hlnt", "sport = :6768", timeout=min(remaining, 10)).splitlines()
    if not rows:
        return False
    require(len(rows) == 1 and rows[0].split()[3] == "127.0.0.1:6768", "LISTENER")
    return True


def startup_deadline(user, remaining):
    # Type=simple can be active before Orca opens its socket. Allow two
    # minutes from activation for cold startup and a 60-second status call.
    properties = manager(user, "show", "orcaos-server.service",
                         "-p", "ActiveState,NRestarts,ActiveEnterTimestampMonotonic",
                         timeout=min(10, remaining))
    unit = dict(line.split("=", 1) for line in properties.splitlines())
    if unit["ActiveState"] != "active" or unit["NRestarts"] != "0":
        return 0
    started = int(unit["ActiveEnterTimestampMonotonic"])/1_000_000
    return started+120 if 0 < started <= time.monotonic() else 0


def health(user, *, diagnostic=False):
    emulated = run("systemd-detect-virt", "--vm") == "qemu"
    deadline = time.monotonic()+(600 if emulated else 180)
    delay = 2
    reason = "no-listener"
    while time.monotonic() < deadline:
        try:
            # Avoid competing with the cold server by repeatedly starting
            # its bundled runtime. A listener alone never establishes health.
            if not listening(deadline):
                reason = "no-listener"
            else:
                # Bound the CLI itself and leave time for runuser to exit.
                limit = min(60 if emulated else 15, int(deadline-time.monotonic())-10)
                if limit < 1:
                    break
                status = json.loads(as_user(user, "timeout", "-k", "2", str(limit),
                    "orca-ide", "status", "--json", timeout=limit+10, stderr=sp.DEVNULL))
                if status["ok"] and status["result"]["runtime"]["reachable"] and listening(deadline):
                    return
                reason = "rpc-offline"
        except sp.TimeoutExpired:
            reason = "probe-timeout"
        except sp.CalledProcessError as error:
            reason = "probe-timeout" if error.returncode == 124 else "probe-exit"
        except json.JSONDecodeError:
            reason = "invalid-status"
        if diagnostic:
            remaining = deadline-time.monotonic()
            if reason == "invalid-status" or remaining <= 0:
                break
            deadline = min(deadline, startup_deadline(user, remaining))
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            break
        if diagnostic and delay == 2 and sys.stderr.isatty():
            print("Waiting for Orca Server to respond on guest loopback…", file=sys.stderr, flush=True)
        time.sleep(min(delay, remaining))
        delay = min(delay*2, 10)
    if not diagnostic:
        print("ORCAOS SERVER", reason, file=sys.stderr)
    raise ValueError("RPC-UNREACHABLE")
