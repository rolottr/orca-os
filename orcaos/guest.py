import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess as sp
import sys
import time

from .common import ETC, PATH, ROOT, as_user, atomic, emulated, read, require, run


def manager(user, *args, **kw):
    return as_user(user, "systemctl", "--user", *args, **kw)


def check_sudo_rules():
    for path in Path("/etc/sudoers.d").iterdir():
        if "." in path.name or path.name in ("99-orcaos", "README"):
            continue
        require(not path.is_symlink() and path.is_file() and not any(
            line.strip() and not line.lstrip().startswith("#") for line in path.read_text().splitlines()),
            "INHERITED-SUDOERS")


# SSH passes the client's TERM even when the image lacks its terminfo entry.
SSH_TERM = """case "${SSH_TTY:+ssh}:${TERM-}" in
    ssh:xterm-ghostty|ssh:xterm-kitty)
        if ! infocmp "$TERM" >/dev/null 2>&1; then
            if infocmp "${TERM#xterm-}" >/dev/null 2>&1; then
                export TERM="${TERM#xterm-}"
            else
                export TERM=xterm-256color
            fi
        fi
        ;;
esac
"""


# The operator's environment, the SSH login lines in place of Ubuntu's message, and a
# notice while the skills install is incomplete.
PROFILE = """if [ "$(id -u)" = {uid} ]; then
set -a
. /etc/orcaos/environment
set +a
if [ -n "${{SSH_TTY-}}" ]; then
    echo "OrcaOS $(sed -n 's/.*"version": *"\\([^"]*\\)".*/\\1/p' /etc/orcaos/build.json)"
    echo "Sign in or pair Orca Mobile: orcaos connect"
    echo "Check this VM: orcaos doctor    Shut it down: sudo poweroff"
fi
if [ -e /etc/orcaos/skills-incomplete ]; then
    echo "OrcaOS: the Orca skills install did not finish. Run: $(cat /etc/orcaos/skills-incomplete)"
    echo "Then run orcaos doctor to clear this notice."
fi
fi
"""


# A 12 GiB guest reports about 11.6 GiB, so only a guest below about 10.5 GiB is told.
LOW_MEMORY_KIB = 11010048
MEMORY_HINT = ("Minimal needs 12 GiB of memory with the desktop or Docker. Shut the VM down with sudo poweroff, "
               "raise Docker's memory to 15 GiB if the VM runs in Docker, then start it once on the host with "
               "kit/bin/orcaos-start --profile minimal --memory 12 (or --name NAME --memory 12).")
MEMORY_LOGIN = f"""if grep -Eq '"(desktop|docker)"' /etc/orcaos/profile.json 2>/dev/null &&
   [ "$(awk '/^MemTotal:/ {{print $2}}' /proc/meminfo)" -lt {LOW_MEMORY_KIB} ]; then
    echo "OrcaOS: {MEMORY_HINT}"
fi
"""


def memory_low(modules):
    """The desktop or Docker is selected and the guest has less memory than they need."""
    if not set(modules) & {"desktop", "docker"}:
        return False
    total = Path("/proc/meminfo").read_text().split("MemTotal:")[1].split()[0]
    return int(total) < LOW_MEMORY_KIB


def configure(user):
    from .modules import delegate
    check_sudo_rules()
    pw = pwd.getpwnam(user)
    info = read(ETC/"instance.json")
    user_unit = f"user@{pw.pw_uid}.service"
    console = info["console"]
    if console in ("ttyS0", "ttyAMA0"):
        manager_dir = Path("/etc/systemd/system")/(user_unit+".d")
        manager_dir.mkdir(exist_ok=True)
        atomic(manager_dir/"90-orcaos-start.conf", "[Service]\nTimeoutStartSec=180\n")
    # Even a PAM session can start the user manager before enable-linger.
    delegate(user, prepare=True)
    env = dict(PATH=PATH, HOME=pw.pw_dir, SHELL="/bin/bash",
               ORCA_USER_DATA_PATH=pw.pw_dir+"/.local/share/orcaos/orca",
               ORCA_INSTANCE_ID=info["instance"])
    atomic(ETC/"environment", "".join(f"{k}={v}\n" for k,v in env.items()))
    atomic(Path("/etc/profile.d/orcaos.sh"), PROFILE.format(uid=pw.pw_uid)+MEMORY_LOGIN+SSH_TERM)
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


def startup_deadline(user, remaining, slow=False):
    # Type=simple can be active before Orca opens its socket. Allow two
    # minutes from activation for cold startup and a 60-second status call,
    # three times that under software emulation.
    properties = manager(user, "show", "orcaos-server.service",
                         "-p", "ActiveState,NRestarts,ActiveEnterTimestampMonotonic",
                         timeout=min(10, remaining))
    unit = dict(line.split("=", 1) for line in properties.splitlines())
    if unit["ActiveState"] != "active" or unit["NRestarts"] != "0":
        return 0
    started = int(unit["ActiveEnterTimestampMonotonic"])/1_000_000
    return started+(360 if slow else 120) if 0 < started <= time.monotonic() else 0


def health(user, *, diagnostic=False):
    slow = emulated()
    deadline = time.monotonic()+(600 if slow else 180)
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
                limit = min(60 if slow else 15, int(deadline-time.monotonic())-10)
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
            deadline = min(deadline, startup_deadline(user, remaining, slow))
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
