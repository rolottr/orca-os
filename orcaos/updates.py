"""Automatic Ubuntu security updates for a persistent guest.

Ubuntu's own timers run unattended-upgrades for the security pocket only.
Nothing reboots the guest. A dpkg hook notes updates that need a restart in
/run, which a restart clears. Login and orcaos doctor report that note.

This file also runs as a dpkg hook (python3 -I updates.py before|after), so
it uses the standard library only.
"""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys

ROOTFS = Path("/")
HOOK = "/opt/orcaos/rescue/orcaos/updates.py"
APT_POLICY = "etc/apt/apt.conf.d/99orcaos"
TIMERS = ("apt-daily.timer", "apt-daily-upgrade.timer")
TIMER = "apt-daily-upgrade.timer"
UPGRADE = "apt-daily-upgrade.service"
# Each daily service and the apt.systemd.daily mode it runs.
GATED = {"apt-daily.service": "update", UPGRADE: "install"}
DAILY = "/usr/lib/apt/apt.systemd.daily"
APT_GET = "/usr/bin/apt-get"
UNATTENDED = "/usr/bin/unattended-upgrade"
LOGIN = "etc/profile.d/orcaos-updates.sh"
LOG = Path("/var/log/unattended-upgrades/unattended-upgrades.log")
# The same paths as orcaos.common. This file uses the standard library only.
COMPLETE_PATH = "/etc/orcaos/setup-complete"
COMPLETE = Path(COMPLETE_PATH)
WRITER = Path("/var/lib/orcaos/writer")
PENDING = Path("/var/lib/orcaos/pending")
RUN = Path("/run/orcaos")
MARK = RUN/"restart-required"
BEFORE = RUN/"dpkg-before.json"
UBUNTU_MARK = Path("/run/reboot-required.pkgs")
# Running processes keep the old copy of these until a restart.
RESTART_PACKAGES = ("libc6", "libssl3t64", "systemd", "libsystemd0", "dbus", "dbus-daemon")

# The security pocket only. Other pockets and any added sources are left to
# the operator. update-notifier is not in the base image, so the hook below
# records restart needs itself. dpkg must never fail because of the hook.
POLICY = f"""// OrcaOS: install Ubuntu security updates automatically and never reboot.
// Turn off with: sudo systemctl disable --now {TIMER}
APT::Periodic::Enable "1";
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Download-Upgradeable-Packages "0";
APT::Periodic::AutocleanInterval "7";
APT::Periodic::Unattended-Upgrade "1";
#clear Unattended-Upgrade::Allowed-Origins;
#clear Unattended-Upgrade::Origins-Pattern;
Unattended-Upgrade::Allowed-Origins {{ "${{distro_id}}:${{distro_codename}}-security"; }};
Unattended-Upgrade::Automatic-Reboot "false";
Unattended-Upgrade::Remove-New-Unused-Dependencies "false";
Unattended-Upgrade::Remove-Unused-Dependencies "false";
DPkg::Pre-Invoke {{ "if [ -f {HOOK} ]; then /usr/bin/python3 -I {HOOK} before || true; fi"; }};
DPkg::Post-Invoke {{ "if [ -f {HOOK} ]; then /usr/bin/python3 -I {HOOK} after || true; fi"; }};
"""

# No APT run before first setup has finished on any installation route, and
# none during an OrcaOS change. Ubuntu's daily script runs under the writer
# lock that every OrcaOS change takes, so neither can start while the other
# runs. A skipped run is not a failure. The timer tries again at its next time.
def gate(mode):
    return f"""[Unit]
ConditionPathExists={COMPLETE_PATH}

[Service]
ExecStart=
ExecStart=/usr/bin/python3 -I {HOOK} daily {mode}
"""


PAUSED = ("An OrcaOS change is unfinished, so Ubuntu security updates are paused until it finishes. "
          "Finish it with: sudo orcaos update resume")
NOTICE = f"""# OrcaOS: say when installed security updates need a restart, or are paused.
if [ -s /run/orcaos/restart-required ] || [ -e /run/reboot-required ]; then
    echo "OrcaOS: security updates were installed that need a restart. Save your work, then run: sudo reboot"
fi
if [ -e {PENDING} ]; then
    echo "OrcaOS: {PAUSED}"
fi
"""


def files():
    """Guest files as (path relative to /, content)."""
    gates = [(f"etc/systemd/system/{unit}.d/50-orcaos.conf", gate(mode)) for unit, mode in GATED.items()]
    return [(APT_POLICY, POLICY), *gates, (LOGIN, NOTICE),
            ("etc/apt/apt.conf.d/55orcaos-lock", 'Binary::apt-get::DPkg::Lock::Timeout "600";\n')]


def installed(names):
    rows = sp.run(["dpkg-query", "-W", "-f=${db:Status-Abbrev}\\t${Package}\\t${Version}\\n", *names],
                  stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True).stdout
    return {name: version for status, name, version in
            (row.split("\t") for row in rows.splitlines() if row.count("\t") == 2) if status.startswith("ii")}


def newer(left, right):
    return sp.run(["dpkg", "--compare-versions", left, "gt", right], stdin=sp.DEVNULL).returncode == 0


def kernel(boot=Path("/boot"), running=None):
    """Name the newest installed kernel image when it is not the running one."""
    running = running or os.uname().release
    newest = None
    for path in boot.glob("vmlinuz-*"):
        release = path.name[len("vmlinuz-"):]
        if newest is None or newer(release, newest):
            newest = release
    return None if newest is None or newest == running else "linux-image-"+newest


def daily(mode):
    """Run Ubuntu's daily APT step while holding the OrcaOS writer lock.

    An OrcaOS change waits for the whole run, and a run never starts during
    one. The script runs exec 3>daily_lock and starts its worker with 3>&-,
    so the lock must not ride on a descriptor it can replace. This process
    keeps the lock and waits for the script, passing on signals. A copy on a
    high descriptor, which the script never touches, goes to the script and
    everything it starts. apt-daily-upgrade.service uses KillMode=process, so
    unattended-upgrade can outlive the script, and it keeps the lock until it
    ends.
    """
    if mode not in GATED.values():
        return "Usage: updates.py daily update|install"
    if not COMPLETE.exists():
        print("OrcaOS: setup has not finished. Skipping this automatic APT run.", flush=True)
        return 0
    fd = os.open(WRITER, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("OrcaOS: an OrcaOS change is running. Skipping this automatic APT run.", flush=True)
        return 0
    if PENDING.exists():
        print("OrcaOS: an OrcaOS change is unfinished. Skipping this automatic APT run.", flush=True)
        return 0
    return supervise_daily(fd, mode)


INHERITED_LOCK_FD = 64  # above any descriptor a POSIX shell redirection can name


def supervise_daily(fd, mode):
    child = []
    pending = []

    def forward(signum, frame):
        if child:
            try:
                child[0].send_signal(signum)
            except ProcessLookupError:
                pass
        else:
            pending.append(signum)
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, forward)
    copy = fcntl.fcntl(fd, fcntl.F_DUPFD, INHERITED_LOCK_FD)
    try:
        os.set_inheritable(copy, True)
        child.append(sp.Popen([DAILY, mode], stdin=sp.DEVNULL, pass_fds=(copy,)))
    finally:
        os.close(copy)
    for signum in pending:
        forward(signum, None)
    code = child[0].wait()
    os.close(fd)
    return code if code >= 0 else 128-code


def now():
    """Install pending security updates now, under the same rules as the timers.

    The caller holds the OrcaOS writer lock. Ubuntu's daily script skips a run
    when its daily stamp is fresh, so this refreshes the package lists and
    runs unattended-upgrade directly. It reads the same policy, so only the
    security pocket is installed and nothing reboots.
    """
    if not COMPLETE.exists():
        raise ValueError("SETUP-INCOMPLETE")
    if PENDING.exists():
        raise ValueError("RESUME-OR-ROLLBACK")
    # Without the OrcaOS policy, unattended-upgrade would follow whatever is
    # configured instead: other pockets, or an automatic reboot.
    policy = ROOTFS/APT_POLICY
    if not policy.is_file() or policy.read_text() != POLICY or not os.path.exists(UNATTENDED):
        raise ValueError("SECURITY-POLICY")
    env = dict(PATH="/usr/sbin:/usr/bin:/sbin:/bin", LANG="C.UTF-8", DEBIAN_FRONTEND="noninteractive")
    # apt-get update only warns and exits 0 when a source cannot be fetched,
    # and keeps the old lists. --error-on=any makes that a failure, so nothing
    # is installed from stale lists. Progress goes to stderr: stdout carries
    # only the result, which may be JSON.
    for command in ([APT_GET, "update", "--error-on=any"], [UNATTENDED, "-v"]):
        if sp.run(command, stdin=sp.DEVNULL, stdout=sys.stderr.fileno(), env=env).returncode:
            raise ValueError("SECURITY-UPDATE-FAILED")
    return dict(security_update="finished", restart_required=restart_required(), log=str(LOG))


def restore():
    """Put back the OrcaOS update files that are missing or changed. Return their paths."""
    changed = []
    for name, content in files():
        path = ROOTFS/name
        if path.is_symlink() or not path.is_file() or path.read_text() != content:
            path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            tmp = path.with_name("."+path.name+".orcaos")
            tmp.write_text(content)
            tmp.chmod(0o644)
            os.replace(tmp, path)
            changed.append("/"+name)
    if changed:
        sp.run(["systemctl", "daemon-reload"], stdin=sp.DEVNULL, check=True)
    return changed


def before():
    if not COMPLETE.exists():
        return
    RUN.mkdir(mode=0o755, exist_ok=True)
    BEFORE.write_text(json.dumps(installed(RESTART_PACKAGES)))


def after():
    if not COMPLETE.exists() or not BEFORE.exists():
        return
    old = json.loads(BEFORE.read_text())
    now = installed(RESTART_PACKAGES)
    found = {name for name, version in now.items() if old.get(name) not in (None, version)}
    image = kernel()
    if image:
        found.add(image)
    if found:
        current = set(MARK.read_text().split()) if MARK.exists() else set()
        MARK.write_text("".join(name+"\n" for name in sorted(current | found)))
    BEFORE.unlink()


def restart_required():
    """Packages updated since boot that need a restart, sorted. Empty when none."""
    found = set()
    for path in (MARK, UBUNTU_MARK):
        if path.exists():
            found.update(path.read_text().split())
    image = kernel()
    if image:
        found.add(image)
    return sorted(found)


def problems(state):
    """Why automatic security updates cannot run on this guest. Empty when they can."""
    found = []
    if not COMPLETE.exists():
        found.append("setup has not finished")
    expected = dict(files())
    for path in [APT_POLICY, *(name for name in expected if name.endswith("50-orcaos.conf"))]:
        file = ROOTFS/path
        if not file.is_file() or file.read_text() != expected[path]:
            found.append("/"+path+" is missing or changed")
    for timer in TIMERS:
        if state("is-enabled", timer) != "enabled":
            found.append(timer+" is not enabled")
    if not (ROOTFS/"usr/bin/unattended-upgrade").exists():
        found.append("the unattended-upgrades package is not installed")
    for unit in GATED:
        if HOOK not in state("show", unit, "-p", "ExecStart", "--value"):
            found.append(unit+" does not run under the OrcaOS lock (run sudo systemctl daemon-reload)")
    return found


def report():
    """What doctor shows about automatic security updates. Information only."""
    def state(*args):
        return sp.run(["systemctl", *args], stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL,
                      text=True).stdout.strip()
    found = problems(state)
    result = dict(automatic=not found, restart_required=restart_required(),
                  next_run=state("show", TIMER, "-p", "NextElapseUSecRealtime", "--value") or None,
                  log=str(LOG))
    if found:
        result["problems"] = found
    if LOG.exists():
        result["last_run"] = int(LOG.stat().st_mtime)
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["before"]:
        before()
    elif sys.argv[1:] == ["after"]:
        after()
    elif sys.argv[1:2] == ["daily"] and len(sys.argv) == 3:
        sys.exit(daily(sys.argv[2]))
    elif sys.argv[1:] == ["restore"]:
        for name in restore():
            print("OrcaOS restored", name)
    else:
        sys.exit("Usage: updates.py before|after|restore|daily update|install")
