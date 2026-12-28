"""Private Tailscale sessions started explicitly by the guest operator."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from orcaos.common import OPT, STATE, guard, read, require, run, sha
from orcaos.profile import vendors

ACTIONS = ("up", "status", "down", "logout")
UNIT = "orcaos-tailscaled.service"
SOCKET = Path("/run/orcaos-tailscale/tailscaled.sock")
SOCKET_ARG = "--socket="+str(SOCKET)
STATE_ARG = "--statedir=/var/lib/orcaos-tailscale"


def binaries(pin):
    cli = OPT/"current/tailscale"/pin["entry"]
    daemon = cli.with_name("tailscaled")
    require(sha(cli)==pin["executable"] and sha(daemon)==pin["daemon"], "EXECUTABLE-DIGEST")
    return cli, daemon


def active(pin):
    if not run("systemctl", "list-units", "--no-legend", "--plain", UNIT):
        return False
    pid = run("systemctl", "show", UNIT, "-p", "MainPID", "--value")
    proc = Path("/proc")/pid
    require(pid.isdecimal() and int(pid)>1 and sha(proc/"exe")==pin["daemon"] and
            {SOCKET_ARG, STATE_ARG} <= set((proc/"cmdline").read_text().split("\0")), "TAILSCALE-UNIT-CONFLICT")
    return True


def check(pin):
    cli, _ = binaries(pin)
    if not active(pin):
        return True
    version = json.loads(run(cli, SOCKET_ARG, "version", "--daemon", "--json", timeout=10, stderr=sp.DEVNULL))
    return version["short"]==pin["version"] and version["daemonLong"]==version["long"]


def stop():
    if active(vendors()["tailscale"]):
        run("systemctl", "stop", UNIT)


def start(daemon):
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
    # Keep peer API TCP binds off the guest and login URLs out of systemd status and the journal.
    run("systemd-run", "--quiet", "--collect", "--service-type=exec", "--unit="+UNIT,
        "-p", "Requires=nftables.service", "-p", "After=nftables.service", "-p", "SocketBindDeny=tcp",
        "-p", "StateDirectory=orcaos-tailscale", "-p", "StateDirectoryMode=0700",
        "-p", "RuntimeDirectory=orcaos-tailscale", "-p", "RuntimeDirectoryMode=0700",
        "-p", "StandardOutput=null", "-p", "StandardError=null", "--setenv=TS_DISABLE_PORTMAPPER=true",
        "--setenv=TS_DEBUG_FIREWALL_MODE=nftables",
        daemon, SOCKET_ARG, STATE_ARG, "--tun=tailscale0", "--no-logs-no-support")
    for _ in range(120):
        if SOCKET.is_socket():
            return
        time.sleep(.25)
    raise ValueError("TAILSCALE-STARTUP")


def command(action):
    require(guard()==os.getenv("SUDO_USER") and action in ACTIONS,
            "Run orcaos tailscale as the guest operator without sudo.")
    require(all(os.isatty(fd) and os.ttyname(fd)==os.ttyname(0) for fd in (0,1,2)) and
            os.tcgetpgrp(0)==os.getpgrp() and "ORCA_TERMINAL_HANDLE" not in os.environ,
            "PRIVATE-CONSOLE-REQUIRED")
    with (STATE/"writer").open("a") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = read(STATE/"state.json")
        pin = vendors()["tailscale"]
        require(not (STATE/"pending").exists() and state["plan"]["vendor"].get("tailscale")==pin and
                (OPT/"current").resolve()==OPT/state["generation"], "TAILSCALE-NOT-ACTIVE")
        cli, daemon = binaries(pin)
        if not active(pin):
            require(action=="up", "TAILSCALE-STOPPED")
            start(daemon)
        flags = ["--shields-up", "--accept-dns=false", "--accept-routes=false", "--ssh=false",
                 "--netfilter-mode=off"] if action=="up" else []
        sp.run([cli, SOCKET_ARG, action, *flags], check=True, env={"PATH":"/usr/bin:/bin", "HOME":"/root"})


if __name__ == "__main__":
    try:
        command(sys.argv[1] if len(sys.argv)==2 else None)
    except KeyboardInterrupt:
        sys.exit("Stopped. Check orcaos tailscale status.")
    except (ValueError, KeyError, TypeError, RuntimeError, OSError, sp.SubprocessError) as error:
        sys.exit(str(error) if type(error) is ValueError else "Tailscale command failed. Check orcaos doctor.")
