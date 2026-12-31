"""Subiquity early command. Require one blank VM disk and explicit approval."""
import fcntl
import json
import termios
import select
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import sys

HERE = Path("/cdrom/orcaos")
sys.path.insert(0,str(HERE/"payload"))
from orcaos.common import ARCH, GUEST_VMS, atomic, read, require, run, sha, unique
from orcaos.profile import resolve
from orcaos.doctor import hwcheck
from orcaos.packages import verify

GiB = 1 << 30
COMMANDS = {"systemd-detect-virt":"VIRT", "/lib64/ld-linux-x86-64.so.2":"LOADER",
            "udevadm":"UDEV", "lsblk":"LSBLK", "findmnt":"FINDMNT", "wipefs":"WIPEFS",
            "vgs":"VGS", "mount":"MOUNT", "systemctl":"SYSTEMCTL"}


def refusal(error):
    if isinstance(error,sp.CalledProcessError):
        label=COMMANDS.get(error.cmd[0])
        if label and 1 <= error.returncode <= 255:
            return f"CMD-{label}-{error.returncode}"
    return str(error) if type(error) is ValueError else type(error).__name__


def check_signatures(path):
    probe=sp.run(["wipefs","--no-act","--json","--output","TYPE",path],check=True,
                 stdin=sp.DEVNULL,capture_output=True,timeout=180)
    require(not probe.stderr and json.loads(probe.stdout,object_pairs_hook=unique)=={"signatures":[]},
            "DISK-SIGNATURE")


def boot_device(devices):
    mount = run("findmnt","-rn","-o","SOURCE,MAJ:MIN,FSTYPE","--mountpoint","/cdrom").split()
    require(len(mount)==3 and mount[2]=="iso9660","BOOT-MEDIA")
    source,number,_=mount
    # Casper can mount the whole hybrid image or just its data partition.
    roots=[disk for disk in devices for node in [disk,*disk.get("children",[])]
           if node["path"]==source and node["maj:min"]==number and "/cdrom" in node["mountpoints"]]
    require(len(roots)==1,"BOOT-MEDIA")
    boot=roots[0]
    usb=boot["type"]=="disk" and boot["tran"]=="usb" and boot["rm"] and re.fullmatch(r"/dev/sd[a-z]",boot["path"])
    optical=boot["type"]=="rom" and re.fullmatch(r"/dev/sr[0-9]+",boot["path"])
    require((usb or optical) and boot["ro"] and not boot["pkname"],"BOOT-MEDIA")
    # Exclude only direct partitions of that same medium, never stacked devices.
    for part in boot.get("children",[]):
        require(part["type"]=="part" and part["pkname"]==boot["name"] and not part.get("children")
                and (part["path"]==source or not any(part["mountpoints"])),"BOOT-MEDIA")
    return boot


def disks(layered, console, generic=False):
    run("udevadm","settle","--timeout=20")
    devices = json.loads(run("lsblk","-bJ","--tree","-o",
                             "NAME,PKNAME,PATH,TYPE,SERIAL,SIZE,RO,RM,MOUNTPOINTS,TRAN,MODEL,MAJ:MIN,LABEL,FSTYPE"))["blockdevices"]
    boot=boot_device(devices)
    candidates=[]
    cache=None
    for item in devices:
        if item is boot or (item["type"]=="loop" and not item.get("children")):
            continue
        if (generic and not layered and item["type"]=="rom" and item["ro"] and
                item["label"]=="ORCAOS" and item["fstype"]=="iso9660" and not item.get("children")):
            require(cache is None,"AMBIGUOUS-BOOT")
            cache=item["path"]
            continue
        require(item["type"]!="rom","AMBIGUOUS-BOOT")
        if (not generic and not layered and item["path"]=="/dev/vdb" and item["ro"] and item["serial"]=="orcaos-1"
                and not item.get("children")):
            cache=item["path"]
            continue
        candidates.append(item)
    print("ORCAOS DISKS",len(boot.get("children",[])),len(candidates),file=console,flush=True)
    require(len(candidates)==1,"AMBIGUOUS-TARGET")
    dev=candidates[0]
    require(dev["type"]=="disk" and not dev["pkname"] and dev["path"]=="/dev/"+dev["name"]
            and not dev["ro"] and not dev["rm"] and not dev.get("children")
            and not any(dev["mountpoints"]) and dev["tran"] not in ("usb","mmc"), "INELIGIBLE-TARGET")
    block=Path("/sys/class/block")/dev["name"]
    if generic:
        require(re.fullmatch(r"(?:vd|sd)[a-z]+|nvme[0-9]+n[0-9]+",dev["name"]), "INELIGIBLE-TARGET")
        require(layered or cache, "Attach the matching ORCAOS cache ISO as a second CD drive.")
    else:
        require(dev["path"]=="/dev/vda" and dev["serial"]=="orcaos-0","INELIGIBLE-TARGET")
        # Curtin v1 looks up serials by substring in /dev/disk/by-id before trying the path.
        aliases=[p for p in Path("/dev/disk/by-id").iterdir() if dev["serial"] in p.name]
        require(aliases and all(p.resolve(strict=True)==Path(dev["path"]) for p in aliases),"TARGET-IDENTITY")
        require("virtio" in str(block.resolve()),"TARGET-IN-USE")
    require(not list((block/"holders").iterdir()) and
            len(Path("/proc/swaps").read_text().splitlines())==1,"TARGET-IN-USE")
    check_signatures(dev["path"])
    require(not run("vgs","--readonly","--noheadings","-o","vg_name"),"EXISTING-VG")
    dev["diskseq"]=(block/"diskseq").read_text().strip()
    return dev,cache


def check_blank(dev):
    zeros=bytes(4<<20)
    remaining=dev["size"]
    with open(dev["path"],"rb",buffering=0) as disk:
        while remaining:
            block=disk.read(min(remaining,len(zeros)))
            require(block and block==zeros[:len(block)],"NONEMPTY-DISK")
            remaining-=len(block)


def storage(dev, root, home, generic=False):
    match=dict(path=dev["path"])
    if not generic:
        match["serial"]=dev["serial"]
    disk = dict(id="disk",type="disk",ptable="gpt",match=match,
                grub_device=False,preserve=False)
    config=[disk]
    for i, (name,size) in enumerate([("efi",1<<30),("boot",2<<30),("pv",-1)],1):
        part=dict(id=name,type="partition",device="disk",number=i,size=size,preserve=False)
        if name=="efi":
            part.update(flag="boot",grub_device=True)
        config.append(part)
    config.append(dict(type="lvm_volgroup",id="vg",name="orcaos-vg-"+secrets.token_hex(5),devices=["pv"]))
    for n,size in (("root",root),("home",home)):
        config.append(dict(type="lvm_partition",id=n,name=n,volgroup="vg",size=size))
    for n,mount in (("root","/"),("boot","/boot"),("efi","/boot/efi"),("home","/home")):
        config.append(dict(id=n+"fs",type="format",volume=n,fstype="fat32" if n=="efi" else "ext4"))
        config.append(dict(type="mount",id=n+"mount",path=mount,device=n+"fs"))
    return dict(config=config,swap={"size":0})


def main(console):
    args=Path("/proc/cmdline").read_text().split()
    modes=[a for a in args if a.startswith("orcaos.mode=")]
    generic=modes==["orcaos.mode=generic"]
    require(run("systemd-detect-virt","--vm") in (GUEST_VMS if generic else ("qemu","kvm")),"VIRTUAL-ONLY")
    require(not any("erase" in arg.lower() or "t3os" in arg.lower() for arg in args),"LEGACY")
    intent=read(HERE/"intent.json")
    plan=resolve(intent["profile"],intent["arch"])
    require(plan["lock"]==intent["lock"] and ARCH==intent["arch"],"LOCK")
    print("ORCAOS MEDIA",sha(HERE/"intent.json"),file=console,flush=True)
    report=hwcheck(plan)
    print(json.dumps(report),file=console,flush=True)
    if report["secure_boot"] is True:
        print("ORCAOS SECURE-BOOT VERIFIED",file=console,flush=True)
    profile=plan["profile"]
    ram_gib=8 if profile["preset"]=="minimal" else 16
    if set(profile["modules"]) & {"desktop","docker"}:
        ram_gib=max(ram_gib,12)
    # Linux reports usable MemTotal. Allow for reservations in each GiB of guest RAM.
    require(report["uefi"] and report["memory_mib"]>=ram_gib*900,"HARDWARE")
    require(generic or modes==["orcaos.mode=install"],"READ-ONLY")
    require(not run("ip","-4","route","show","default") and
            not run("ip","-6","route","show","default"), "INSTALLER-NETWORK")
    require(sha(HERE/"payload/manifest.json")==intent["manifest"],"MANIFEST")
    for name,digest in read(HERE/"payload/manifest.json").items():
        require(sha(HERE/"payload"/name)==digest,"PAYLOAD-DIGEST")
    dev,media=disks(intent["layer"],console,generic)
    root=32 if plan["profile"]["preset"]=="developer" else 16
    reserve=max(8,(dev["size"]*15+100*GiB-1)//(100*GiB))
    home=dev["size"]//GiB-4-reserve-root
    require(home>=4,"SPACE")
    if not intent["layer"]:
        require(media and (Path("/sys/class/block")/Path(media).name/"ro").read_text().strip()=="1","READONLY-LAYER")
        Path("/run/orcaos-inputs").mkdir()
        run("mount","-o","ro,nodev,nosuid,noexec","-t","iso9660",media,"/run/orcaos-inputs")
    cache=HERE/"cache" if intent["layer"] else Path("/run/orcaos-inputs")
    for digest,size in read(HERE/"hashes.json").items():
        verify(cache/digest,digest,size)
    check_blank(dev)
    prompt=(dev["name"] if generic else dev["serial"])+"-"+secrets.token_hex(4)
    print("Blank target",dev,"root, home, reserve (GiB)",root,home,reserve,file=console)
    tty="ttyS0" if ARCH=="amd64" else "ttyAMA0"
    require([a for a in args if a.startswith("console=")]==["console="+tty+",115200"],"CONSOLE")
    run("systemctl","stop","serial-getty@"+tty+".service")
    with open("/dev/"+tty,"rb",buffering=0) as response:
        fd=response.fileno()
        fcntl.ioctl(fd,termios.TIOCEXCL)
        old=termios.tcgetattr(fd)
        try:
            settings=termios.tcgetattr(fd)
            settings[0]=(settings[0] | termios.ICRNL) & ~(termios.IGNCR|termios.INLCR)
            settings[3]=(settings[3] | termios.ICANON) & ~termios.ECHO
            termios.tcsetattr(fd,termios.TCSAFLUSH,settings)
            print("Type "+prompt+" to install, or Return to cancel",file=console,flush=True)
            require(select.select([fd],[],[],180)[0] and os.read(fd,64)==prompt.encode()+b"\n","CANCELLED")
        finally:
            termios.tcsetattr(fd,termios.TCSAFLUSH,old)
            fcntl.ioctl(fd,termios.TIOCNXCL)
    require(disks(intent["layer"],console,generic)==(dev,media),"TARGET-CHANGED")
    check_blank(dev)
    require(disks(intent["layer"],console,generic)==(dev,media),"TARGET-CHANGED")
    config=read(HERE.parent/"autoinstall.yaml")
    config["storage"]=storage(dev,root*GiB,home*GiB,generic)
    atomic(Path("/autoinstall.yaml"),config)
    Path("/run/orcaos-approved").touch(exist_ok=False)


if __name__=="__main__":
    with open("/dev/console","w",buffering=1) as console:
        try:
            main(console)
        except Exception as error:
            print("ORCAOS REFUSED",refusal(error),file=console,flush=True)
            run("systemctl","poweroff","--no-block")
            raise SystemExit(1)
