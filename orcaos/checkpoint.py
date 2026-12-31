"""LVM recovery for guests installed from media. Home, boot and EFI stay separate."""
from pathlib import Path
import json
import re
from .common import ETC, GUEST_VMS, STATE, atomic, guard, read, require, run, writer

RECEIPT=STATE/"snapshot.json"


def inspect():
    generic=read(ETC/"instance.json").get("generic")
    require(run("systemd-detect-virt","--vm") in GUEST_VMS and
            (generic or Path("/sys/class/block/vda/serial").read_text().strip()=="orcaos-0"), "VIRTUAL-TARGET")
    disks=json.loads(run("lsblk","-dnJ","-o","NAME,TYPE"))["blockdevices"]
    targets=[d["name"] for d in disks if d["type"]=="disk"]
    require(len(targets)==1 and (generic or targets==["vda"]),"DISK-COUNT")
    part=targets[0]+("p3" if targets[0][-1].isdigit() else "3")
    values=json.loads(run("pvs","--readonly","--reportformat","json","--units","b","--nosuffix",
                          "-o","pv_name,vg_name,vg_uuid,vg_free,vg_size"))["report"][0]["pv"]
    require(len(values)==1 and values[0]["pv_name"]=="/dev/"+part and
            re.fullmatch("orcaos-vg-[a-f0-9]{10}",values[0]["vg_name"]), "PV-MISMATCH")
    vg=values[0]
    if generic:
        require(Path("/dev",vg["vg_name"],"root").resolve()==Path(run("findmnt","-no","SOURCE","/")).resolve(),
                "ROOT-IDENTITY")
    rows=json.loads(run("lvs","--readonly","--reportformat","json","-o",
                        "lv_name,lv_uuid,lv_attr,origin,data_percent",vg["vg_name"]))["report"][0]["lv"]
    volumes={v["lv_name"]:v for v in rows}
    require(set(volumes) in ({"root","home"},{"root","home","rescue"}),"VOLUME-LAYOUT")
    return vg, volumes


def checkpoint(action, token):
    guard()
    require((ETC/"enrolled").exists(),"MEDIA-ONLY")
    with writer(STATE):
        require(not (STATE/"pending").exists(),"PENDING")
        return manage(action,token)


def manage(action,token):
    vg, volumes=inspect()
    root=vg["vg_name"]+"/root"
    if action=="create":
        require(not RECEIPT.exists() and "rescue" not in volumes and
                Path("/dev",root).resolve()==Path(run("findmnt","-no","SOURCE","/")).resolve(),"ROOT-IDENTITY")
        mib=1<<20
        size=max(8192,int(float(vg["vg_size"])*.15/mib)//4*4)
        require(float(vg["vg_free"])>=size*mib, "SNAPSHOT-RESERVE")
        receipt={"vg":vg["vg_uuid"],"root":volumes["root"]["lv_uuid"],"home":volumes["home"]["lv_uuid"]}
        run("sync")
        run("lvcreate","--snapshot","--size",str(size)+"M","--name","rescue",root)
        _,volumes=inspect()
        receipt["snapshot"]=volumes["rescue"]["lv_uuid"]
        atomic(RECEIPT,receipt,0o600)
    receipt=read(RECEIPT)
    require(vg["vg_uuid"]==receipt["vg"] and volumes["root"]["lv_uuid"]==receipt["root"]
            and volumes["home"]["lv_uuid"]==receipt["home"],"UUID-MISMATCH")
    snapshot=volumes["rescue"]
    require(snapshot["lv_uuid"]==receipt["snapshot"] and snapshot["origin"]=="root" and
            snapshot["lv_attr"].startswith(("s","S")), "SNAPSHOT-UNSAFE")
    if snapshot["lv_attr"].startswith("S"):
        require(action=="status","MERGE-PENDING")
        return dict(receipt,pending=True)
    if action=="discard":
        require(token==receipt["snapshot"], "CONFIRM-SNAPSHOT-UUID")
        run("lvremove","-y",vg["vg_name"]+"/rescue")
        _,remaining=inspect()
        require("rescue" not in remaining,"DISCARD-FAILED")
        RECEIPT.unlink()
        return {"discarded":True}
    require(float(snapshot["data_percent"])<80,"SNAPSHOT-UNSAFE")
    if action=="merge":
        require(token==receipt["snapshot"], "CONFIRM-SNAPSHOT-UUID")
        run("lvconvert","--merge",vg["vg_name"]+"/rescue")
        return {"pending":"Merge will occur on the next offline activation. Reboot with management disabled."}
    require(action in ("create","status"),"SNAPSHOT-ACTION")
    return dict(receipt,used_percent=snapshot["data_percent"])
