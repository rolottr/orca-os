from pathlib import Path
import os
import sys
import uuid

sys.path.insert(0,"/opt/orcaos/rescue")
from orcaos.common import ETC, GUEST_VMS, STATE, atomic, read, require, run, username
from orcaos.console import retry_or_raise
from orcaos.transaction import apply
from orcaos.network import finish
from vm.cloudinit import operator_key

STEP="checking the virtual hardware"


def main():
    global STEP
    require(os.getuid()==0 and sys.stdin.isatty() and run("systemd-detect-virt","--vm") in GUEST_VMS
            and not Path("/etc/t3os").exists(),"GUEST-ONLY")
    intent=read(ETC/"intent.json")
    name=username(intent["user"])
    if not (ETC/"instance.json").exists():
        STEP="enrolling the SSH key"
        intent["public"]=operator_key(intent)
        print("OrcaOS enrolling SSH key",flush=True)
        instance="orcaos-"+uuid.uuid4().hex
        meta=Path("/var/lib/cloud/data")
        meta.mkdir(parents=True,exist_ok=True)
        atomic(meta/"instance-id",instance)
        atomic(ETC/"instance.json",dict(intent,instance=instance,machine=Path("/etc/machine-id").read_text().strip()))
    if "preinstalled" in intent:
        STEP="activating preinstalled tools"
        from orcaos.preinstall import activate_preinstalled
        activate_preinstalled(intent)
    else:
        STEP="installing the selected tools"
        apply(intent["profile"],resume=(STATE/"pending").exists())
    # enrolled marks a guest installed from media. finish() marks setup complete.
    (ETC/"enrolled").touch()
    STEP="checking network and SSH"
    finish(name)


if __name__=="__main__":
    try:
        main()
    except Exception as error:
        reason=str(error) if type(error) is ValueError else type(error).__name__
        print("ORCAOS SETUP FAILED",f"while {STEP}:",reason,flush=True)
        retry_or_raise(STEP,reason,error)
