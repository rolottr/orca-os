import base64
import hashlib
import io
import secrets
from pathlib import Path
import os
import struct
import subprocess as sp
import tempfile
from orcaos.common import ROOT, read, require, sha
from orcaos.profile import resolve
from vm import run as vm
from vm.launch import GUEST_SIZES


def media_profile(args):
    blood=args.case=="cpu" and args.cpu in ("Nehalem","cortex-a72")
    return "developer-blood" if blood else "developer"


def media_name(args):
    name=args.arch if args.usb else args.arch+"-orcaos"
    if media_profile(args)=="developer-blood":
        name+="-blood"
    if args.layered:
        name+="-layered"
    return name+("-usb.img" if args.usb else ".iso")


def verify_media(path,args,commit):
    profile=read(ROOT/"profiles"/(media_profile(args)+".json"))
    plan=resolve(profile,args.arch)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        target=Path(tmp)/"intent.json"
        sp.run(["xorriso","-indev",path,"-osirrox","on","-extract","/orcaos/intent.json",target],
               capture_output=True,check=True,timeout=120)
        require(vm.regular(target).stat().st_size<=4096,"MEDIA-INTENT")
        intent=read(target)
        require(intent["arch"]==args.arch and intent["commit"]==commit and intent["user"]=="orca" and
                intent["layer"] is args.layered and intent["profile"]==profile and intent["lock"]==plan["lock"],
                "MEDIA-PROFILE-OR-REVISION")
        return sha(target)


class Enrollment:
    """The disposable console account exists only on this run's new disk."""
    def __init__(self, isolated):
        self.mode="isolated" if isolated else "connected"
        self.password=secrets.token_urlsafe(27).encode()+b"!7aZ\n"

    def begin(self,cycle):
        self.done=False
        self.steps=[(b"login: ",b"orca\n"),(b"Password: ",self.password)]
        if cycle==1:
            self.steps[:0]=[(b"OrcaOS local enrollment",b""),
                            (b"New password: ",self.password),
                            (b"Retype new password: ",self.password),
                            (b"ORCAOS INTERNET UNAVAILABLE" if self.mode=="isolated" else b"ORCAOS READY",b"")]

    def answer(self,buf,cycle,nonce):
        while self.steps:
            prompt,reply=self.steps[0]
            if prompt not in buf:
                return
            self.steps.pop(0)
            if reply:
                return reply
            buf=buf.split(prompt,1)[1]
        if b"$ " not in buf:
            return
        self.done=True
        if cycle==1:
            from vm.payload import observer
            stream=io.BytesIO()
            observer(stream)
            digest=hashlib.sha256(stream.getvalue()).hexdigest()
            data=base64.encodebytes(stream.getvalue())
            return (b"stty -echo; unset PROMPT_COMMAND; umask 077; mkdir .proof && cd .proof\n"
                    b"base64 -d > observer.tgz <<'END'\n"+data+b"END\n"+
                    f"echo '{digest}  observer.tgz' | sha256sum -c - && tar xzf observer.tgz && "
                    f"python3 -u scenarios/guest.py Q7 {cycle} {nonce} {self.mode}\n".encode())
        return (f"stty -echo; unset PROMPT_COMMAND; cd .proof && "
                f"python3 -u scenarios/guest.py Q7 {cycle} {nonce} {self.mode}\n").encode()


def fixture(path,args,media):
    drives=[]
    before={}
    if args.case!="no-target":
        with (path/"disk.raw").open("xb") as disk:
            disk.truncate((12 if args.case=="small" else 64)<<30)
            if args.case=="partition":
                disk.seek(446)
                disk.write(struct.pack("<BBBBBBBBII",0,0,2,0,131,254,63,255,2048,8192))
                disk.seek(510)
                disk.write(b"\x55\xaa")
            if args.case=="signature":
                disk.seek(1080)
                disk.write(b"\x53\xef")
            if args.case in ("signature","partition","data"):
                disk.seek(1<<20)
                disk.write(b"orcaos-protected-sentinel")
        before["disk.raw"]=sha(path/"disk.raw")
        drives.append("disk.raw")
    if not args.layered and args.case not in ("idle","no-target"):
        images = Path(os.environ.get("ORCAOS_IMAGES",vm.BASE/"images"))
        if args.case=="corrupt":
            from vm.payload import iso
            empty=path/"corrupt"
            empty.mkdir()
            (empty/"invalid").write_text("missing locked blobs")
            iso(empty,path/"inputs.iso","ORCAOS")
        else:
            vm.clone(images/(args.arch+".iso"),path/"inputs.iso")
        drives.append("inputs.iso")
    if args.case=="two":
        with (path/"other.raw").open("xb") as f:
            f.truncate(16<<30)
        before["other.raw"]=sha(path/"other.raw")
        drives.append("other.raw")
    drives.append(media)
    if args.case=="ambiguous":
        vm.clone(path/media,path/"other.iso")
        drives.append("other.iso")
    cores,ram=GUEST_SIZES["developer"]
    cfg=dict(arch=args.arch,cpu=args.cpu,backend="qemu",network="nat",cores=cores,ram=2 if args.case=="ram" else ram,drives=drives,
             wrong_rtc=args.case=="rtc",secure=args.secure)
    expected={"idle":"READ-ONLY","cancel":"CANCELLED","no-target":"AMBIGUOUS-TARGET",
              "two":"AMBIGUOUS-TARGET","changed":"NONEMPTY-DISK","corrupt":"ARTIFACT-DIGEST",
              "ambiguous":"AMBIGUOUS-BOOT","ram":"HARDWARE","small":"SPACE","signature":"DISK-SIGNATURE",
              "partition":"INELIGIBLE-TARGET","data":"NONEMPTY-DISK","rtc":"RTC-INVALID","install":"INSTALL",
              "enroll-restart":"INSTALL"}
    if args.cpu!="max":
        expected["cpu"]="HW-SSE42-REQUIRED" if args.cpu=="qemu64" else (
            "HW-X86-V3-REQUIRED" if args.arch=="amd64" else "HW-ARM64-DOTPROD-LSE-REQUIRED")
    return cfg,expected[args.case],before
