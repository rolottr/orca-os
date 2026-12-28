import json
from pathlib import Path
import re
import pwd
import time
from .common import ETC, PATH, ROOT, atomic, guard, read, require, run
from .network import MANAGEMENT_ADDRESS, MANAGEMENT_GATEWAY, MANAGEMENT_MAC


def ssh_config(user, docker):
    info=read(ETC/"instance.json")
    if not info.get("public"):
        return
    pw=pwd.getpwnam(user)
    extra=f" DOCKER_HOST=unix:///run/user/{pw.pw_uid}/docker.sock" if docker else ""
    atomic(ETC/"sshd", f"""HostKey /etc/ssh/ssh_host_ed25519_key
AuthorizedKeysFile /etc/orcaos/authorized
AllowUsers {user}
PermitRootLogin no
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
    Path("/run/sshd").mkdir(exist_ok=True)
    run("/usr/sbin/sshd", "-t", "-f", ETC/"sshd")


def management_nic():
    # The optional management link can be configured after the NAT uplink.
    deadline = time.monotonic()+30
    while True:
        links = json.loads(run("ip", "-j", "address", "show", timeout=5))
        matches = [link for link in links if link.get("address") == MANAGEMENT_MAC]
        require(len(matches) <= 1, "MANAGEMENT-NIC")
        if matches:
            link = matches[0]
            nic = link["ifname"]
            require(re.fullmatch("en[a-z0-9]+|eth[0-9]+", nic), "MANAGEMENT-NIC")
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
    key = info.get("public")
    if not key:
        return
    require(re.fullmatch("ssh-ed25519 [A-Za-z0-9+/]{68}", key), "SSH-PUBLIC-KEY")
    atomic(ETC/"authorized", key+"\n")
    ssh_config(user, False)
    endpoint = "vsock::22"
    freebind = ""
    service = Path("/etc/systemd/system")
    if info["console"] != "hvc0":
        require(info["console"] in ("ttyS0", "ttyAMA0"), "MANAGEMENT-CONSOLE")
        nic = management_nic()
        addr = MANAGEMENT_ADDRESS
        path = Path("/etc/nftables.conf")
        rules = (ROOT/"guest/firewall.nft").read_text().replace("  counter drop",
              f'  iifname "{nic}" ip saddr {MANAGEMENT_GATEWAY} ip daddr {addr} tcp dport 22 accept\n  counter drop',1)
        atomic(path, rules)
        run("systemctl", "restart", "nftables")
        endpoint = addr+":22"
        freebind = "FreeBind=yes"
    atomic(service/"orcaos-ssh.socket", f"""[Unit]
After=nftables.service
Requires=nftables.service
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
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "--now", "orcaos-ssh.socket")
    require(run("systemctl","is-active","orcaos-ssh.socket")=="active","SSH-SOCKET")
