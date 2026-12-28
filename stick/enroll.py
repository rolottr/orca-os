from pathlib import Path
import os
import subprocess as sp
import sys
import uuid

sys.path.insert(0,"/opt/orcaos/rescue")
from orcaos.common import ETC, STATE, atomic, read, require, run, username
from orcaos.transaction import apply
from orcaos.network import ready

require(os.getuid()==0 and sys.stdin.isatty() and run("systemd-detect-virt","--vm") in ("kvm","qemu")
        and not Path("/etc/t3os").exists(),"GUEST-ONLY")
intent=read(ETC/"intent.json")
name=username(intent["user"])
if not (ETC/"instance.json").exists():
    print("OrcaOS local enrollment. This account can become guest root.")
    sp.run(["passwd",name],check=True)
    instance="orcaos-"+uuid.uuid4().hex
    meta=Path("/var/lib/cloud/data")
    meta.mkdir(parents=True,exist_ok=True)
    atomic(meta/"instance-id",instance)
    atomic(ETC/"instance.json",dict(intent,instance=instance,machine=Path("/etc/machine-id").read_text().strip()))
apply(intent["profile"],resume=(STATE/"pending").exists())
(ETC/"enrolled").touch()
ready(name)
