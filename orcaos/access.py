import json
from pathlib import Path
import re
import pwd
import time
from vm.keys import public_key
from .common import COMPLETE, ETC, PATH, ROOT, atomic, guard, read, require, run
from .network import MANAGEMENT_ADDRESS, MANAGEMENT_GATEWAY, MANAGEMENT_MAC, dhcp_route, wait_dhcp


def ssh_config(user, docker):
    info=read(ETC/"instance.json")
    pw=pwd.getpwnam(user)
    extra=f" DOCKER_HOST=unix:///run/user/{pw.pw_uid}/docker.sock" if docker else ""
    atomic(ETC/"sshd", f"""HostKey /etc/ssh/ssh_host_ed25519_key
AuthorizedKeysFile /etc/orcaos/authorized
AllowUsers {user}
PermitRootLogin no
PubkeyAuthentication yes
PermitEmptyPasswords no
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthenticationMethods publickey
UsePAM yes
AllowAgentForwarding no
AllowTcpForwarding local
AllowStreamLocalForwarding no
PermitOpen 127.0.0.1:6768
PermitTunnel no
X11Forwarding no
PermitUserEnvironment no
PrintMotd no
SetEnv PATH={PATH}{extra} ORCA_USER_DATA_PATH={pw.pw_dir}/.local/share/orcaos/orca ORCA_INSTANCE_ID={info["instance"]}
""")
    quiet_pam_motd()
    Path("/run/sshd").mkdir(exist_ok=True)
    run("/usr/sbin/sshd", "-t", "-f", ETC/"sshd")


def quiet_pam_motd():
    """Turn off Ubuntu's login message for SSH. /etc/profile.d/orcaos.sh prints the OrcaOS lines instead.
    The stock update-motd scripts stay in place."""
    pam = Path("/etc/pam.d/sshd")
    if not pam.is_file():
        return
    text = pam.read_text()
    quiet = re.sub(r"(?m)^(?=session\s+optional\s+pam_motd\.so)", "# Turned off by OrcaOS: ", text)
    if quiet != text:
        atomic(pam, quiet)


def management_nic():
    # The management link can be configured after the NAT uplink.
    deadline = time.monotonic()+30
    while True:
        links = json.loads(run("ip", "-j", "address", "show", timeout=5))
        matches = [link for link in links if link.get("address") == MANAGEMENT_MAC]
        require(len(matches) <= 1, "MANAGEMENT-NIC")
        if matches:
            link = matches[0]
            nic = link["ifname"]
            require(re.fullmatch("en(?:P[0-9]+)?[a-z0-9]+|eth[0-9]+", nic), "MANAGEMENT-NIC")
            addresses = [(a["local"], a["prefixlen"]) for a in link.get("addr_info", []) if a["family"] == "inet"]
            if "UP" in link["flags"] and addresses == [(MANAGEMENT_ADDRESS, 24)]:
                return nic
        require(time.monotonic() < deadline, "MANAGEMENT-ADDRESS" if matches else "MANAGEMENT-NIC")
        time.sleep(1)


def management():
    user = guard()
    info = read(ETC/"instance.json")
    block = Path("/etc/systemd/system-generators/systemd-ssh-generator")
    require(block.is_symlink() and block.resolve()==Path("/dev/null"), "SSH-GENERATOR")
    require(not run("systemctl","list-units","--no-legend","--state=active",
                    "sshd-*.socket","ssh.socket","ssh.service"), "SSH-CONFLICT")
    key = public_key(info["public"])
    for account in (user, "root"):
        require(run("passwd", "-S", account).split()[1] == "L", "PASSWORD-NOT-LOCKED")
    host = Path("/etc/ssh/ssh_host_ed25519_key")
    if not host.exists():
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", host)
    atomic(ETC/"authorized", key+"\n")
    ssh_config(user, False)
    endpoint = "vsock::22"
    freebind = ""
    service = Path("/etc/systemd/system")
    if info.get("generic") or info["console"] != "hvc0":
        if info.get("generic"):
            require(wait_dhcp(), "ORCAOS INTERNET UNAVAILABLE dhcp")
            nic = dhcp_route()["dev"]
            require(re.fullmatch("en(?:P[0-9]+)?[a-z0-9]+|eth[0-9]+", nic), "MANAGEMENT-NIC")
            endpoint = "0.0.0.0:22"
            match = f'iifname "{nic}" meta nfproto ipv4'
        else:
            require(info["console"] in ("ttyS0", "ttyAMA0"), "MANAGEMENT-CONSOLE")
            nic = management_nic()
            match = f'iifname "{nic}" ip saddr {MANAGEMENT_GATEWAY} ip daddr {MANAGEMENT_ADDRESS}'
            endpoint = MANAGEMENT_ADDRESS+":22"
            freebind = "FreeBind=yes"
        path = Path("/etc/nftables.conf")
        rules = (ROOT/"guest/firewall.nft").read_text().replace("  counter drop",
              f'  {match} tcp dport 22 accept\n  counter drop',1)
        atomic(path, rules)
        run("systemctl", "restart", "nftables")
    # SSH stays closed until setup has durably finished. network.finish()
    # writes the marker, then starts the socket. Later boots start it here.
    atomic(service/"orcaos-ssh.socket", f"""[Unit]
After=nftables.service
Requires=nftables.service
ConditionPathExists={COMPLETE}
[Socket]
ListenStream={endpoint}
Accept=yes
{freebind}
[Install]
WantedBy=sockets.target
""")
    atomic(service/"orcaos-ssh@.service", """[Unit]
CollectMode=inactive-or-failed
[Service]
RuntimeDirectory=sshd
RuntimeDirectoryPreserve=yes
ExecStart=/usr/sbin/sshd -i -f /etc/orcaos/sshd
StandardInput=socket
StandardOutput=socket
StandardError=null
""")
    manager = f"user@{pwd.getpwnam(user).pw_uid}.service"
    atomic(service/"orcaos-ready.service", f"""[Unit]
After=network-online.target systemd-user-sessions.service orcaos-ssh.socket {manager}
Wants=network-online.target orcaos-ssh.socket {manager}
ConditionPathExists={COMPLETE}
[Service]
Type=oneshot
TimeoutStartSec=0
TTYPath=/dev/{info["console"]}
StandardOutput=tty
StandardError=tty
ExecStart=/usr/bin/python3 -I /opt/orcaos/rescue/guest/ready
[Install]
WantedBy=multi-user.target
""")
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "orcaos-ready.service")
    run("systemctl", "enable", "orcaos-ssh.socket")
