"""Guest networking shared by NoCloud, the installer target and the clean disk."""
from email.utils import parsedate_to_datetime
import json
import subprocess as sp
import time
from pathlib import Path

from .common import as_user, require, run
from vm.keys import read_public, MANAGEMENT_ADDRESS, MANAGEMENT_GATEWAY, MANAGEMENT_MAC, UPLINK_MAC

# Netplan's generator.late/10-netplan.conf captures interface names before
# udev settles. On packaged guests let networkd follow the managed
# virtio link even if it is renamed or appears after the generator runs.
WAIT_ONLINE = "etc/systemd/system/systemd-networkd-wait-online.service.d/10-netplan.conf"
UPLINK_WAIT = """[Unit]
Wants=systemd-resolved.service
After=systemd-resolved.service

[Service]
ExecStart=
ExecStart=/usr/lib/systemd/systemd-networkd-wait-online --ipv4 --operational-state=routable --dns
"""

# Keep unattended APT jobs from changing the package set behind the catalog.
# Manual APT uses the normal distribution keyring and release pockets.
APT_POLICY = "etc/apt/apt.conf.d/99orcaos"
MANUAL_APT = 'APT::Periodic::Enable "0";\n'
APT_SOURCES = "etc/apt/sources.list.d/ubuntu.sources"
UBUNTU = """Types: deb
URIs: https://archive.ubuntu.com/ubuntu/
Suites: resolute resolute-updates resolute-security resolute-backports
Components: main restricted universe multiverse
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
"""


def netplan(mac, management):
    match = {"macaddress": mac}
    links = {"uplink": {"match": match, "dhcp4": True, "dhcp6": False,
                        "link-local": [], "accept-ra": False}}
    if management:
        links["management"] = {"match": {"macaddress": MANAGEMENT_MAC}, "optional": True,
                               "addresses": [MANAGEMENT_ADDRESS+"/24"], "link-local": [],
                               "accept-ra": False}
    return {"version": 2, "renderer": "networkd", "ethernets": links}


def stage_network(root):
    for name, content in (("etc/netplan/90-orcaos.yaml", json.dumps({"network": netplan(UPLINK_MAC, management=True)})+"\n"),
                          (WAIT_ONLINE, UPLINK_WAIT),
                          (APT_POLICY, MANUAL_APT), (APT_SOURCES, UBUNTU)):
        path = root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(0o600 if name.endswith(".yaml") else 0o644)


def dhcp_ready():
    try:
        routes = json.loads(run("ip", "-j", "-4", "route", "show", "default", timeout=5))
        return len(routes) == 1 and routes[0].get("protocol") == "dhcp" and bool(routes[0].get("gateway"))
    except (OSError, ValueError, sp.SubprocessError):
        return False


def wait_dhcp():
    # A generated network-online unit may run before udev sees the NIC.
    deadline = time.monotonic()+60
    while not dhcp_ready():
        if time.monotonic() >= deadline:
            return False
        time.sleep(2)
    # A late DHCP lease can follow a real wait-online timeout. Re-run the
    # configured check once, including any netplan overrides, before READY.
    unit = "systemd-networkd-wait-online.service"
    try:
        if run("systemctl", "show", unit, "-p", "ActiveState", "--value", timeout=5) == "failed":
            run("systemctl", "start", unit, timeout=30)
            run("systemctl", "is-active", "--quiet", unit, timeout=5)
            return dhcp_ready()
        return True
    except (OSError, sp.SubprocessError):
        print("ORCAOS WAIT-ONLINE FAILED", flush=True)
        return False


def checks(user):
    result = dict(dhcp="unhealthy", dns="unavailable", https="unavailable", clock="unavailable")
    if not dhcp_ready():
        return result
    result["dhcp"] = "ok"
    # In isolation only local chrony can be checked. Never let this fallback
    # override a TLS validation failure, missing Date or observed skew.
    clock = "ok"
    # No credentials, curlrc, proxies, redirects or response bodies. A single
    # registry outage must not take every guest out of service.
    for url in ("https://registry.npmjs.org/-/ping", "https://pypi.org/"):
        try:
            response = as_user(user, "/usr/bin/curl", "-q", "--silent", "--ipv4", "--head",
                               "--noproxy", "*", "--connect-timeout", "6", "--max-time", "12",
                               "--output", "/dev/null", "--write-out", "%{http_code}\n%header{date}",
                               url, timeout=16, stderr=sp.DEVNULL)
            status, _, date = response.partition("\n")
            result["dns"] = "ok"
            if status == "200":
                result["https"] = "ok"
                if clock != "unhealthy":
                    clock = "unavailable"
                if not date:
                    continue
                stamp = parsedate_to_datetime(date)
                if stamp.tzinfo is None:
                    continue
                clock = "unhealthy"
                if abs(time.time()-stamp.timestamp()) < 300:
                    clock = "ok"
                    break
        except sp.CalledProcessError as error:
            if error.returncode in (7, 35, 60):
                result["dns"] = "ok"
            if error.returncode in (35, 60) and clock != "unhealthy":
                clock = "unavailable"
        except (OSError, TypeError, ValueError, OverflowError, sp.TimeoutExpired):
            pass
    try:
        run("systemctl", "is-active", "--quiet", "chrony", timeout=5, stderr=sp.DEVNULL)
        result["clock"] = clock
    except (OSError, sp.SubprocessError):
        pass
    return result


def ready(user):
    result = checks(user) if wait_dhcp() else {"dhcp": "unhealthy"}
    if any(status != "ok" for status in result.values()):
        # DHCP can precede resolver configuration and clock startup.
        time.sleep(2)
        result = checks(user)
    failures = [name for name, status in result.items() if status != "ok"]
    require(run("systemctl","is-active","orcaos-ssh.socket")=="active","SSH-SOCKET")
    if failures:
        print("ORCAOS INTERNET UNAVAILABLE", *failures, flush=True)
    else:
        print("ORCAOS READY", flush=True)
    announce(user)


def announce(user):
    public = read_public(Path("/etc/ssh/ssh_host_ed25519_key.pub"))
    print("\nORCAOS SSH", user, public, flush=True)
    print(run("ssh-keygen", "-lf", "/etc/ssh/ssh_host_ed25519_key.pub"), flush=True)
    print("Use private SSH. Optional account or phone setup: orcaos connect", flush=True)
