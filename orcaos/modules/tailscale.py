"""Private Tailscale sessions started explicitly by the guest operator.

Tailscale is off until the operator runs orcaos tailscale up. That writes a
persistent, hardened orcaos-tailscaled.service and starts it. On the first
start the daemon has Tailscale's defaults, so up marks the start as a first
connect: the start check then accepts only a daemon with no session
(WantRunning false). up applies the lock-down with tailscale set (shields
up, no Tailscale SSH, no accepted routes or DNS, no netfilter changes) and
reads the daemon's own preferences before it logs in or connects. Only once
up has succeeded and the preferences still show that lock-down is the
service enabled, so the guest reconnects after a reboot. A failed or
interrupted up leaves it down, stopped and disabled.

Each start goes through launch(), which repeats the payload, digest,
conflict, TUN and firewall checks before it runs the daemon, and verify(),
which outside a first connect requires the lock-down and otherwise takes
Tailscale down, disables the service and stops it. down and logout always
stop and disable the service, also when the daemon is still starting,
failed or does not answer. Removing the module stops it and deletes the
unit file.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess as sp
from subprocess import Popen
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from orcaos.common import OPT, STATE, atomic, guard, read, require, run, scaled, sha, writer
from orcaos.profile import vendors
from orcaos.terminal import refusal

ACTIONS = ("up", "status", "down", "logout")
UNIT = "orcaos-tailscaled.service"
SOCKET = Path("/run/orcaos-tailscale/tailscaled.sock")
SOCKET_ARG = "--socket="+str(SOCKET)
STATE_ARG = "--statedir=/var/lib/orcaos-tailscale"
DAEMON_ARGS = (SOCKET_ARG, STATE_ARG, "--tun=tailscale0", "--no-logs-no-support")
UP_FLAGS = ("--shields-up", "--accept-dns=false", "--accept-routes=false", "--ssh=false", "--netfilter-mode=off")
# The same lock-down as the daemon reports it in tailscale debug prefs.
LOCKED = {"ShieldsUp": True, "RunSSH": False, "RouteAll": False, "CorpDNS": False, "NetfilterMode": 0}
EMPTY = ("AdvertiseRoutes", "ExitNodeID", "ExitNodeIP")
UNIT_FILE = Path("/etc/systemd/system")/UNIT
# Written by up just before it starts a stopped unit, removed when up ends. In
# /run, so a reboot clears it.
FIRST_CONNECT = Path("/run/orcaos/tailscale-first-connect")
LOGIN_TIMEOUT = 600
CLI_ENV = {"PATH": "/usr/bin:/bin", "HOME": "/root"}
LAUNCH = "/opt/orcaos/rescue/orcaos/modules/tailscale.py"
# Keep peer API TCP binds off the guest and login URLs out of systemd status
# and the journal. Bounded restarts stop a failing check from looping.
SERVICE = f"""[Unit]
Description=OrcaOS Tailscale (enabled by orcaos tailscale up)
Requires=nftables.service
After=nftables.service network-online.target
Wants=network-online.target
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
Type=exec
ExecStart=/usr/bin/python3 -I {LAUNCH} daemon
ExecStartPost=/usr/bin/python3 -I {LAUNCH} verify
Environment=TS_DISABLE_PORTMAPPER=true TS_DEBUG_FIREWALL_MODE=nftables
SocketBindDeny=tcp
StateDirectory=orcaos-tailscale
StateDirectoryMode=0700
RuntimeDirectory=orcaos-tailscale
RuntimeDirectoryMode=0700
StandardOutput=null
StandardError=null
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
"""


def binaries(pin):
    cli = OPT/"current/tailscale"/pin["entry"]
    daemon = cli.with_name("tailscaled")
    require(sha(cli)==pin["executable"] and sha(daemon)==pin["daemon"], "EXECUTABLE-DIGEST")
    return cli, daemon


def active(pin):
    # A failed, restarting or still starting unit has no checked daemon to talk to.
    if run("systemctl", "show", UNIT, "-p", "ActiveState", "--value") not in ("active", "reloading", "deactivating"):
        return False
    require(ours(run("systemctl", "show", UNIT, "-p", "MainPID", "--value"), pin), "TAILSCALE-UNIT-CONFLICT")
    return True


def ours(pid, pin):
    """The unit's main process is the pinned daemon with the OrcaOS socket and state."""
    proc = Path("/proc")/pid
    return (pid.isdecimal() and int(pid)>1 and sha(proc/"exe")==pin["daemon"] and
            {SOCKET_ARG, STATE_ARG} <= set((proc/"cmdline").read_text().split("\0")))


def enabled():
    return sp.run(["systemctl", "is-enabled", "--quiet", UNIT], stdout=sp.DEVNULL, stderr=sp.DEVNULL).returncode==0


def preferences(cli):
    return json.loads(run(cli, SOCKET_ARG, "debug", "prefs", timeout=10, stderr=sp.DEVNULL))


def drift(cli, prefs=None):
    """Names of the lock-down preferences the running daemon does not have."""
    prefs = preferences(cli) if prefs is None else prefs
    return sorted([key for key, value in LOCKED.items() if prefs.get(key) != value] +
                  [key for key in EMPTY if prefs.get(key)])


def failure():
    """Only preference names can reach doctor. Never include a value or login link."""
    try:
        with (STATE/"tailscale-failure").open("rb") as stream:
            keys = stream.read(256).decode("ascii", "replace").split()
    except FileNotFoundError:
        return None
    names = sorted(set(keys).intersection((*LOCKED, *EMPTY)))
    return "TAILSCALE-PREFS: "+(", ".join(names) if names else "unreadable preferences")


def check(pin):
    if failure():
        return False
    cli, _ = binaries(pin)
    if not active(pin):
        # Enabled but not running means it failed to start after a reboot.
        return not enabled()
    version = json.loads(run(cli, SOCKET_ARG, "version", "--daemon", "--json", timeout=10, stderr=sp.DEVNULL))
    return version["short"]==pin["version"] and version["daemonLong"]==version["long"] and not drift(cli)


def off(stop=True):
    """Stop the daemon and stay off after the next reboot. Never needs a running daemon.

    stop also cancels a start that is still running. Disabling happens even if
    stopping fails or times out."""
    if UNIT_FILE.exists() or UNIT_FILE.is_symlink():
        try:
            if stop:
                run("systemctl", "stop", UNIT)
        finally:
            try:
                run("systemctl", "disable", "--quiet", UNIT)
            finally:
                sp.run(["systemctl", "reset-failed", UNIT], stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=60)


def stop():
    """Module removal: stop the daemon, also one that is still starting, and delete the persistent unit."""
    if UNIT_FILE.exists() or UNIT_FILE.is_symlink():
        try:
            off()
        finally:
            UNIT_FILE.unlink()
            run("systemctl", "daemon-reload")
    elif active(vendors()["tailscale"]):
        run("systemctl", "stop", UNIT)


def preflight():
    require(not shutil.which("tailscaled") and not shutil.which("tailscale") and
            not any(Path(p).exists() for p in (SOCKET, "/run/tailscale/tailscaled.sock", "/sys/class/net/tailscale0",
                                               "/var/lib/tailscale", "/etc/tailscale")) and
            sp.run(["pgrep", "-x", "tailscaled"], stdout=sp.DEVNULL).returncode==1,
            "TAILSCALE-CONFLICT")
    tun = Path("/dev/net/tun")
    if not tun.is_char_device() and shutil.which("modprobe"):
        sp.run(["modprobe", "tun"], check=False)
    require(tun.is_char_device(), "TAILSCALE-TUN")
    require(all("policy drop" in run("nft", "list", "chain", "inet", "orcaos", chain)
                for chain in ("input", "forward")), "TAILSCALE-FIREWALL")


def install():
    """Write the persistent unit if it differs. Enabling waits for a verified up."""
    if not UNIT_FILE.is_file() or UNIT_FILE.is_symlink() or UNIT_FILE.read_text()!=SERVICE:
        atomic(UNIT_FILE, SERVICE)
        run("systemctl", "daemon-reload")


def start(daemon):
    preflight()
    install()
    try:
        run("systemctl", "start", UNIT)
    except sp.CalledProcessError:
        # launch() or verify() refused, for example saved settings without the lock-down.
        raise ValueError("TAILSCALE-START") from None
    for _ in range(scaled(120)):
        if SOCKET.is_socket():
            return
        time.sleep(.25)
    raise ValueError("TAILSCALE-STARTUP")


def launch():
    """ExecStart of the persistent unit: check everything again, then become tailscaled."""
    require(os.getppid()==1 and "INVOCATION_ID" in os.environ, "TAILSCALE-UNIT-ONLY")
    guard()
    state = read(STATE/"state.json")
    pin = vendors()["tailscale"]
    require(state["plan"]["vendor"].get("tailscale")==pin and
            (OPT/"current").resolve()==OPT/state["generation"], "TAILSCALE-NOT-ACTIVE")
    _, daemon = binaries(pin)
    preflight()
    os.execv(daemon, [str(daemon), *DAEMON_ARGS])


def verify():
    """ExecStartPost of the persistent unit: after each start, for example after a
    reboot, the daemon's saved preferences must still be the lock-down. During
    a first connect, started by orcaos tailscale up, the daemon may still have
    Tailscale's defaults but must have no session (WantRunning false); up then
    locks it down before it connects. If the check fails or the preferences
    cannot be read, take Tailscale down, disable the service and fail the
    start, so systemd stops the daemon and does not restart it."""
    require(os.getppid()==1 and "INVOCATION_ID" in os.environ, "TAILSCALE-UNIT-ONLY")
    cli, _ = binaries(vendors()["tailscale"])
    first = FIRST_CONNECT.exists()
    wrong = ["unreadable"]
    for _ in range(scaled(60)):
        if SOCKET.is_socket():
            try:
                prefs = preferences(cli)
                wrong = [] if first and prefs.get("WantRunning") is False else drift(cli, prefs)
                break
            except (ValueError, sp.SubprocessError):
                pass
        time.sleep(1)
    if wrong:
        try:
            atomic(STATE/"tailscale-failure", " ".join(wrong)+"\n", 0o600)
        finally:
            disable_after_failure(cli)
        raise ValueError("TAILSCALE-PREFS")


def disable_after_failure(cli):
    try:
        sp.run([str(cli), SOCKET_ARG, "down"], stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=30, env=CLI_ENV)
    except (OSError, sp.SubprocessError):
        pass
    finally:
        off(stop=False)
        # A failed start would otherwise be restarted (Restart=on-failure).
        sp.run(["systemctl", "stop", "--no-block", UNIT], stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=60)


# down and logout show no login link and must always be able to disconnect,
# so they also run inside tmux, screen or zellij. up and status can show a
# login link (tailscale status prints "Log in at:" while a login is pending).
STOP_ACTIONS = ("down", "logout")


def command(action):
    require(guard()==os.getenv("SUDO_USER") and action in ACTIONS,
            "Run orcaos tailscale as the guest operator without sudo.")
    problem = refusal("orcaos tailscale "+action, ssh=False, multiplexer=action not in STOP_ACTIONS)
    require(not problem, problem)
    if action in STOP_ACTIONS and cancel_login(action):
        return
    with writer(STATE):
        state = read(STATE/"state.json")
        pin = vendors()["tailscale"]
        require(not (STATE/"pending").exists() and state["plan"]["vendor"].get("tailscale")==pin and
                (OPT/"current").resolve()==OPT/state["generation"], "TAILSCALE-NOT-ACTIVE")
        cli, _ = binaries(pin)
        if action=="up":
            up(cli, pin)
        elif action=="status":
            require(active(pin), "TAILSCALE-STOPPED")
            sp.run([str(cli), SOCKET_ARG, "status"], check=True, env=CLI_ENV, timeout=60)
        else:
            disconnect(cli, pin, action)


def cancel_login(action):
    """Ask the writer waiting for login to disconnect, and wait for confirmation."""
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(120)
        try:
            client.connect(str(FIRST_CONNECT.with_name("tailscale-login.sock")))
        except (FileNotFoundError, ConnectionRefusedError):
            return False
        client.sendall(b"L" if action == "logout" else b"D")
        require(client.recv(1) == b"K", "Disconnect was not confirmed. Check orcaos doctor.")
        return True


def login(cli, pin):
    """Only the writer touches the daemon. A second operator terminal can cancel this wait."""
    path = FIRST_CONNECT.with_name("tailscale-login.sock")
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    args = [str(cli), SOCKET_ARG, "up", *UP_FLAGS]
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        try:
            path.chmod(0o600)
            listener.listen(1)
            listener.settimeout(.25)
            deadline = time.monotonic() + LOGIN_TIMEOUT
            proc = Popen(args, env=CLI_ENV)
            try:
                while proc.poll() is None:
                    require(time.monotonic() < deadline, "TAILSCALE-LOGIN-TIMEOUT")
                    try:
                        client, _ = listener.accept()
                    except socket.timeout:
                        continue
                    with client:
                        client.settimeout(5)
                        action = {b"L": "logout", b"D": "down"}.get(client.recv(1))
                        if action:
                            proc.kill()
                            proc.wait()
                            disconnect(cli, pin, action)
                            client.sendall(b"K")
                            return False
                if proc.returncode:
                    raise sp.CalledProcessError(proc.returncode, args)
                return True
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        finally:
            path.unlink(missing_ok=True)


def up(cli, pin):
    if active(pin) and transient():
        # A session started by an older OrcaOS. Replace it with the persistent unit.
        run("systemctl", "stop", UNIT)
    done = False
    try:
        if active(pin):
            install()
        else:
            # A stopped daemon may have Tailscale's defaults. Let it start without
            # a session, then lock it down below before anything connects.
            FIRST_CONNECT.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            atomic(FIRST_CONNECT, "")
            start(None)
        sp.run([str(cli), SOCKET_ARG, "set", *UP_FLAGS], check=True, env=CLI_ENV, timeout=60,
               stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        require(not drift(cli), "TAILSCALE-PREFS")
        if not login(cli, pin):
            done = True
            raise ValueError("Tailscale login cancelled from another terminal.")
        require(not drift(cli), "TAILSCALE-PREFS")
        # Only a verified, locked-down up comes back after a reboot.
        run("systemctl", "enable", "--quiet", UNIT)
        (STATE/"tailscale-failure").unlink(missing_ok=True)
        done = True
    finally:
        try:
            FIRST_CONNECT.unlink()
        except FileNotFoundError:
            pass
        if not done:
            turn_off(cli, "down")


def disconnect(cli, pin, action):
    """down or logout: always ends stopped and disabled, also when the daemon is
    still starting, has failed or does not answer in time."""
    try:
        if active(pin):
            sp.run([str(cli), SOCKET_ARG, action], check=True, env=CLI_ENV, timeout=60)
        else:
            print("Tailscale is off and stays off after a reboot."+
                  (" To sign out of the account, run orcaos tailscale up, then logout." if action=="logout"
                   else ""), flush=True)
    finally:
        off()


def turn_off(cli, action):
    """Best effort down or logout, then stop and disable whatever happens."""
    try:
        if SOCKET.is_socket():
            sp.run([str(cli), SOCKET_ARG, action], stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=30, env=CLI_ENV)
    except (OSError, sp.SubprocessError):
        pass
    finally:
        off()


def transient():
    return run("systemctl", "show", UNIT, "-p", "Transient", "--value")=="yes"


if __name__ == "__main__":
    try:
        if sys.argv[1:]==["daemon"]:
            launch()
        if sys.argv[1:]==["verify"]:
            sys.exit(verify())
        command(sys.argv[1] if len(sys.argv)==2 else None)
    except KeyboardInterrupt:
        sys.exit("Stopped. Check orcaos tailscale status.")
    except (ValueError, KeyError, TypeError, RuntimeError, OSError, sp.SubprocessError) as error:
        from orcaos.errors import text
        sys.exit(text(error) if type(error) is ValueError else "Tailscale command failed. Check orcaos doctor.")
