"""Guest networking shared by NoCloud, the installer target and the clean disk."""
from email.utils import parsedate_to_datetime
import json
import subprocess as sp
import time
from pathlib import Path

from .common import ARCH, COMPLETE, ETC, as_user, atomic, emulated, read, require, run, scaled
from . import updates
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

# Manual APT uses the normal distribution keyring and release pockets.
# Automatic runs install security updates only (see updates.py).
APT_SOURCES = "etc/apt/sources.list.d/ubuntu.sources"
# Ubuntu serves arm64 from the ports archive, not archive.ubuntu.com.
MIRRORS = {"amd64": "https://archive.ubuntu.com/ubuntu/", "arm64": "https://ports.ubuntu.com/ubuntu-ports/"}


def ubuntu_sources(arch):
    return f"""Types: deb
URIs: {MIRRORS[arch]}
Suites: resolute resolute-updates resolute-security resolute-backports
Components: main restricted universe multiverse
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
"""


def guest_files(arch):
    """APT sources and the security update files, as (path relative to /, content)."""
    return [(APT_SOURCES, ubuntu_sources(arch)), *updates.files()]


def netplan(mac, management):
    match = {"macaddress": mac}
    links = {"uplink": {"match": match, "dhcp4": True, "dhcp6": False,
                        "link-local": [], "accept-ra": False}}
    if management:
        links["management"] = {"match": {"macaddress": MANAGEMENT_MAC}, "optional": True,
                               "addresses": [MANAGEMENT_ADDRESS+"/24"], "link-local": [],
                               "accept-ra": False}
    return {"version": 2, "renderer": "networkd", "ethernets": links}


def stage_network(root, arch=ARCH):
    plan = netplan(UPLINK_MAC, management=True)
    # networkd uses the first matching .network file in lexical order.
    # The launcher's management and uplink definitions both precede this fallback.
    links = plan["ethernets"]
    links["zz-dhcp"] = dict(links["uplink"], match={"name": "e*"})
    for name, content in (("etc/netplan/90-orcaos.yaml", json.dumps({"network": plan})+"\n"),
                          (WAIT_ONLINE, UPLINK_WAIT), *guest_files(arch)):
        path = root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(0o600 if name.endswith(".yaml") else 0o644)


def dhcp_route():
    routes = json.loads(run("ip", "-j", "-4", "route", "show", "default", timeout=5))
    require(len(routes) == 1 and routes[0].get("protocol") == "dhcp" and routes[0].get("gateway"),
            "ORCAOS INTERNET UNAVAILABLE dhcp")
    return routes[0]


def dhcp_ready():
    try:
        dhcp_route()
        return True
    except (OSError, ValueError, sp.SubprocessError):
        return False


def wait_dhcp():
    # A generated network-online unit may run before udev sees the NIC.
    # Under software emulation udev and networkd start several times slower.
    deadline = time.monotonic()+scaled(60)
    while not dhcp_ready():
        if time.monotonic() >= deadline:
            return False
        time.sleep(2)
    # A late DHCP lease can follow a real wait-online timeout. Re-run the
    # configured check once, including any netplan overrides, before READY.
    unit = "systemd-networkd-wait-online.service"
    try:
        if run("systemctl", "show", unit, "-p", "ActiveState", "--value", timeout=5) == "failed":
            run("systemctl", "start", unit, timeout=scaled(30))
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
    # TLS handshakes and process startup are several times slower under emulation.
    slow = 3 if emulated() else 1
    # No credentials, curlrc, proxies, redirects or response bodies. A single
    # registry outage must not take every guest out of service.
    for url in ("https://registry.npmjs.org/-/ping", "https://pypi.org/"):
        try:
            response = as_user(user, "/usr/bin/curl", "-q", "--silent", "--ipv4", "--head",
                               "--noproxy", "*", "--connect-timeout", str(6*slow), "--max-time", str(12*slow),
                               "--output", "/dev/null", "--write-out", "%{http_code}\n%header{date}",
                               url, timeout=16*slow, stderr=sp.DEVNULL)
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
    # DHCP can precede resolver configuration and clock startup.
    deadline = time.monotonic()+scaled(20)
    while any(status != "ok" for status in result.values()) and time.monotonic() < deadline:
        time.sleep(2)
        result = checks(user)
    failures = [name for name, status in result.items() if status != "ok"]
    require(run("systemctl","is-active","orcaos-ssh.socket")=="active","SSH-SOCKET")
    if failures:
        print("ORCAOS INTERNET UNAVAILABLE", *failures, flush=True)
    else:
        print("ORCAOS READY", flush=True)
    announce(user)


def finish(user):
    """End first setup on every installation route.

    The completion marker is written durably first, so SSH, the boot
    announcement and automatic security updates never start on a guest whose
    setup did not finish, and a failure before this point leaves SSH closed.
    """
    atomic(COMPLETE, "")
    run("systemctl", "start", "orcaos-ssh.socket")
    ready(user)


def announce(user):
    public = read_public(Path("/etc/ssh/ssh_host_ed25519_key.pub"))
    print("\nORCAOS SSH", user, public, flush=True)
    print(run("ssh-keygen", "-lf", "/etc/ssh/ssh_host_ed25519_key.pub"), flush=True)
    if not read(ETC/"instance.json").get("generic"):
        print("Use private SSH. Optional account or phone setup: orcaos connect", flush=True)
        return
    try:
        address = dhcp_route().get("prefsrc")
    except (OSError, ValueError, sp.SubprocessError):
        return
    if address:
        print("SSH on the guest network: ssh", user+"@"+address, flush=True)
