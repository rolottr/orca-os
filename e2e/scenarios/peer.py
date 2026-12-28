"""Exercise the guest filter over a disposable, unconnected veth pair."""
import json
from pathlib import Path
import os
import secrets
import socket
import subprocess as sp
import time
import sys


def check(ok):
    if not ok:
        raise RuntimeError("PEER-CHECK")


def command(*args):
    return sp.check_output(args, timeout=30, text=True).strip()


def rules():
    data=json.loads(command("nft","-j","list","chain","inet","orcaos","input"))
    return [entry["rule"] for entry in data["nftables"] if "rule" in entry]


def drops():
    return sum(item["counter"]["packets"] for rule in rules()
               if any("drop" in x for x in rule["expr"]) for item in rule["expr"] if "counter" in item)


def probe():
    check(os.geteuid()==0 and Path("/etc/orcaos/instance.json").is_file() and
          Path("/var/lib/orcaos/state.json").is_file() and
          command("systemd-detect-virt","--vm") in ("kvm","qemu","apple") and
          "policy drop" in command("nft","list","chain","inet","orcaos","input"))
    route,=json.loads(command("ip","-j","-4","route","show","default"))
    uplink=Path("/sys/class/net",route["dev"])
    check(route["protocol"]=="dhcp" and (uplink/"device/driver").resolve().name=="virtio_net")
    expected={"lo",uplink.name}
    info=json.loads(Path("/etc/orcaos/instance.json").read_text())
    if info.get("public") and info["console"] in ("ttyS0","ttyAMA0"):
        sys.path.insert(0,"/opt/orcaos/rescue")
        from orcaos.network import MANAGEMENT_MAC, MANAGEMENT_ADDRESS
        nic,=[p for p in uplink.parent.iterdir() if p.name not in expected and p.is_dir() and
              (p/"address").is_file() and (p/"address").read_text().strip()==MANAGEMENT_MAC]
        check((nic/"device/driver").resolve().name=="virtio_net")
        link,=json.loads(command("ip","-j","-4","addr","show","dev",nic.name))
        check([(a["local"],a["prefixlen"]) for a in link["addr_info"]]==[(MANAGEMENT_ADDRESS,24)])
        expected.add(nic.name)
    check({p.name for p in uplink.parent.iterdir()}==expected)
    if sys.argv[1:]==["--preflight"]:
        return
    token="p"+secrets.token_hex(4)
    left,right=token+"h",token+"p"
    command("ip","netns","add",token)
    try:
        command("ip","link","add",left,"type","veth","peer","name",right,"netns",token)
        command("ip","link","set",left,"up")
        command("ip","-n",token,"link","set",right,"up")
        command("nft",f'insert rule inet orcaos input iifname "{left}" tcp dport 18081 accept comment "{token}"')
        for family,addr,peer,bits in ((socket.AF_INET,"192.0.2.1","192.0.2.2","30"),
                                      (socket.AF_INET6,"fd73:289::1","fd73:289::2","64")):
            extra=[] if family==socket.AF_INET else ["nodad"]
            command("ip","addr","add",addr+"/"+bits,"dev",left,*extra)
            command("ip","-n",token,"addr","add",peer+"/"+bits,"dev",right,*extra)
            if extra:
                command("ip","-n",token,"-6","neigh","replace",addr,"lladdr",
                        Path("/sys/class/net",left,"address").read_text().strip(),"nud","permanent","dev",right)
                link=json.loads(command("ip","-j","-n",token,"link","show",right))[0]["address"]
                command("ip","-6","neigh","replace",peer,"lladdr",link,"nud","permanent","dev",left)
            # The workload must actually accept this address inside the guest.
            with socket.socket(family) as local:
                local.settimeout(4)
                local.connect((addr,18080))
                local.sendall(b"GET / HTTP/1.0\r\n\r\n")
                check(b"200 OK" in local.recv(256))
            with socket.socket(family) as server:
                server.bind((addr,18081))
                server.listen(1)
                def connect(port):
                    return command("ip","netns","exec",token,"python3","-I","-c",
                           "import socket; s=socket.socket("+str(int(family))+"); s.settimeout(3); "
                           "print(s.connect_ex(("+repr(addr)+","+str(port)+")))")
                check(connect(18081)=="0")
                before=drops()
                check(connect(18080)!="0" and drops()>before)
    finally:
        try:
            for rule in rules():
                if rule.get("comment")==token:
                    command("nft","delete","rule","inet","orcaos","input","handle",str(rule["handle"]))
        finally:
            command("ip","netns","delete",token)
            end=time.monotonic()+15
            while Path("/sys/class/net",left).exists():
                check(time.monotonic()<end)
                time.sleep(.1)


if __name__=="__main__":
    probe()
