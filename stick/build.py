import argparse
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from orcaos.common import ROOT, atomic, read, require, run, sha, username
from orcaos.profile import resolve
from vm.payload import payload
from orcaos.packages import copy_cache, hashes

parser = argparse.ArgumentParser()
parser.add_argument("arch",choices=("arm64","amd64"))
parser.add_argument("inputs",type=Path)
parser.add_argument("output",type=Path)
parser.add_argument("--profile",default=ROOT/"profiles/developer.json",type=Path)
parser.add_argument("--cache",type=Path)
parser.add_argument("--user",default="orca")
args=parser.parse_args()
username(args.user)
out=args.output.absolute()
require(not out.exists() and not out.is_symlink() and out.parent.stat().st_mode & 0o077==0,"NEW-PRIVATE-OUTPUT")
src=args.inputs/f"ubuntu-26.04.1-live-server-{args.arch}.iso"
require(src.is_file() and not src.is_symlink(),"SOURCE-ISO")
run("gpgv","--keyring","/usr/share/keyrings/ubuntu-archive-keyring.gpg",args.inputs/"SHA256SUMS.gpg",
    args.inputs/"SHA256SUMS")
expected=read(ROOT/"locks/media.json")[args.arch][1]
require(expected+" *"+src.name in (args.inputs/"SHA256SUMS").read_text().splitlines() and sha(src)==expected,"ISO-DIGEST")
profile=read(args.profile)
plan=resolve(profile,args.arch)
with tempfile.TemporaryDirectory(dir=out.parent) as temp:
    tmp=Path(temp)
    tree=tmp/"tree"
    osdir=tree/"orcaos"
    (tree/"boot/grub").mkdir(parents=True)
    layout=run("xorriso","-indev",src,"-report_el_torito","plain","-osirrox","on",
               "-extract","/casper/install-sources.yaml",tmp/"sources",
               "-extract","/md5sum.txt",tmp/"md5","-ls","/casper")
    require("UEFI" in layout and "ubuntu-server-minimal.squashfs" in layout and
            re.search(r"id: ubuntu-server-minimal\s+.*?path: ubuntu-server-minimal\.squashfs",
                      (tmp/"sources").read_text(),re.S),"MISSING-MINIMAL")
    digest=payload(osdir/"payload")
    for f in ("early.py","late.py","enroll.py"):
        shutil.copyfile(ROOT/"stick"/f,osdir/f)
    version=(ROOT/"REVISION").read_text().strip() if (ROOT/"REVISION").is_file() else run("git","-C",ROOT,"rev-parse","HEAD")
    atomic(osdir/"intent.json",dict(profile=profile,arch=args.arch,user=args.user,manifest=digest,
                                   commit=version,lock=plan["lock"],layer=bool(args.cache)))
    atomic(osdir/"hashes.json",hashes(args.arch))
    if args.cache:
        copy_cache(args.cache, osdir/"cache", args.arch)
    console="ttyS0" if args.arch=="amd64" else "ttyAMA0"
    menu="set timeout=20\nset default=0\n"
    if args.arch=="amd64":
        menu+="serial --speed=115200\nterminal_input console serial\nterminal_output console serial\n"
    # Keep the live installer off external mirrors. Only options after
    # the separator are meant for the installed kernel.
    for label,mode in [("Read-only diagnostics","inspect"),("Install on blank virtual disk","install"),
                       ("Install on another hypervisor (blank disk)","generic")]:
        menu+=f"""menuentry "OrcaOS | {label}" {{
 linux /casper/vmlinuz module_blacklist=virtio_net autoinstall orcaos.mode={mode} console={console},115200 ---
 initrd /casper/initrd
}}
"""
    atomic(tree/"boot/grub/grub.cfg",menu)
    atomic(tree/"autoinstall.yaml",dict(version=1,locale="en_US.UTF-8",keyboard={"layout":"us"},
           source={"id":"ubuntu-server-minimal"},network={"version":2,"ethernets":{}},
           apt={"geoip":False,"fallback":"offline-install"},
           storage={"layout":{"name":"lvm","match":{"path":"/dev/ORCAOS-REFUSED"}}},
           identity={"username":args.user,"password":"!","hostname":"orcaos"},
           ssh={"install-server":False,"allow-pw":False},shutdown="poweroff",
           **{"refresh-installer":{"update":False},
              "early-commands":["python3 -I /cdrom/orcaos/early.py"],
              "late-commands":["python3 -I /cdrom/orcaos/late.py"]}))
    sums=[s for s in (tmp/"md5").read_text().splitlines() if not s.endswith("./boot/grub/grub.cfg")]
    for f in sorted(tree.rglob("*")):
        if f.is_file():
            sums.append(run("md5sum",f).split()[0]+"  ./"+str(f.relative_to(tree)))
    atomic(tree/"md5sum.txt","\n".join(sums)+"\n")
    target=tmp/"result.iso"
    run("xorriso","-indev",src,"-outdev",target,"-map",tree,"/","-boot_image","any","replay",
        "-commit","-end",timeout=3600)
    audit=run("xorriso","-indev",target,"-report_el_torito","plain","-ls","/orcaos")
    require("UEFI" in audit and "payload" in audit, "BOOT-INVENTORY")
    os.link(target,out)
print(sha(out),out.name)
