#!/usr/bin/env python3
"""One private VM at a time. Never interpret a VMM exit as guest success."""
import argparse
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import secrets
import select
import shutil
import subprocess as sp
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from orcaos.common import ROOT, atomic, read, require, sha, unique
from vm import run as vm
from vm.launch import guest_size, QEMU_OVERHEAD_GIB
from vm.keys import create_identity
from vm.tunnel import pin_host, ssh

MATRIX=read(ROOT/"e2e/matrix.json")
SCALARS={"step","index","elapsed","shell","managed","terminal_handle","session","marker","observed",
         "exit_code","processors","v3","pending",
         "agent","tool","cycle","lock","instance","count","kernel","arch","listeners","disk_used",
         "memory_available","screens","broker_restart","sandbox","compose","rpc","cache","writer","wizard"}

def observation(line,cycle,cfg):
    require(len(line)<4096 and b"\r" not in line,"PROBE-FRAME")
    event=json.loads(line[6:],object_pairs_hook=unique)
    require(type(event) is dict and type(event.get("step")) is str,"PROBE-FORMAT")
    safe={k:v for k,v in event.items() if k in SCALARS and
          (type(v) in (int,bool) or (type(v)==str and re.fullmatch("[a-zA-Z0-9 ._+-]{1,80}",v)))}
    if event["step"]=="pressure":
        for key in ("oom","oom_kill","oom_group_kill","armed","collected"):
            value=event.get(key)
            require(type(value) is (bool if key in ("armed","collected") else int)
                    and abs(value)<1<<63,"PRESSURE-FORMAT")
            safe[key]=value
    if event["step"]=="guest":
        require(type(event.get("cycle")) is int and event["cycle"]==cycle,"GUEST-CYCLE")
        require(all(type(event.get(k)) is str and re.fullmatch("[0-9a-f]{64}",event[k])
                    for k in ("instance","lock")),"GUEST-IDENTITY")
        if "instance" in cfg:
            require(event["instance"]==hashlib.sha256(cfg["instance"].encode()).hexdigest(),"INSTANCE-CHANGED")
        require(type(event.get("flags")) is list and all(type(x) is str for x in event["flags"]),"GUEST-FLAGS")
        safe["flags"]=[x for x in event["flags"] if x in "avx avx2 fma bmi1 bmi2 xsave movbe f16c abm lzcnt sse4_2 asimd asimddp atomics".split()]
    return safe


def verify_cycles(report,cycles):
    guests=[event for event in report["observations"] if event.get("step")=="guest"]
    require([event["cycle"] for event in guests]==list(cycles),"GUEST-CYCLES")
    require(len({event["instance"] for event in guests})==1,"INSTANCE-CHANGED")


def limits(row, connected):
    if platform.system()=="Linux":
        cg=Path("/sys/fs/cgroup")
        status=Path("/proc/self/status").read_text()
        interfaces={p.name:p for p in Path("/sys/class/net").iterdir() if p.is_dir()}
        dormant={"gre0","gretap0","erspan0","ip_vti0","ip6_vti0","sit0","tunl0","ip6tnl0","ip6gre0"}
        require(os.getuid()!=0 and Path("/.dockerenv").exists() and
                Path("/proc/self/cgroup").read_text().strip()=="0::/" and
                status.split("NoNewPrivs:")[1].split()[0]=="1" and
                int(status.split("CapEff:")[1].split()[0],16)==0 and "lo" in interfaces, "ISOLATION")
        allowed={"lo","eth0"} if connected else {"lo"}
        routes=[line.split() for line in Path("/proc/net/route").read_text().splitlines()[1:]]
        require(all(name in dormant and not int((p/"flags").read_text(),16)&1
                    for name,p in interfaces.items() if name not in allowed) and
                all(line.split()[-1] in allowed for line in Path("/proc/net/ipv6_route").read_text().splitlines()),
                "ISOLATION")
        if connected:
            require("eth0" in interfaces and all(r[0]=="eth0" for r in routes) and
                    any(r[1]=="00000000" and int(r[3],16)&3==3 for r in routes),"BRIDGE-EGRESS")
        else:
            require(not routes,"ISOLATION")
        cores,ram=guest_size(row)
        require(int((cg/"pids.max").read_text())<=2048,"PIDS-LIMIT")
        require(int((cg/"memory.max").read_text())==(ram+QEMU_OVERHEAD_GIB)<<30,"MEMORY-LIMIT")
        quota,period=map(int,(cg/"cpu.max").read_text().split())
        require(0<quota==cores*period,"CPU-LIMIT")
    require(shutil.disk_usage(vm.BASE).free >= 24<<30,"CAPACITY")


def probes(path, cfg, row, cycle, nonce, mode, host_key):
    from vm.payload import observer
    alias = cfg.get("instance", path.name)
    pin_host(path, alias, host_key)
    key = path.parent/"identity" if path.name == "recovered" else None
    opts = ssh(path, dict(cfg, instance=alias), key=key)
    script = "/opt/scenarios/guest.py"
    if row == "Q7":
        script = ".proof/scenarios/guest.py"
        if cycle == 1:
            stream = io.BytesIO()
            observer(stream)
            digest = hashlib.sha256(stream.getvalue()).hexdigest()
            sp.run([*opts, "-T", "orca@127.0.0.1",
                    "umask 077 && mkdir .proof && cd .proof && cat > observer.tgz && "
                    f"echo '{digest}  observer.tgz' | sha256sum -c - && tar xzf observer.tgz"],
                   input=stream.getvalue(), capture_output=True, check=True, timeout=180)
    return sp.Popen([*opts, "-tt", "orca@127.0.0.1", "python3", "-u", script, row, str(cycle), nonce, mode],
                    stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)


SETUP_MENU=b"type r and Enter to retry now, d for details or p to power off"


# The steps vm/firstboot.py and stick/enroll.py name in ORCAOS SETUP FAILED.
# Any other text is recorded as "other", so console text is never copied.
SETUP_STEPS=("checking the virtual hardware","planning the locked packages","waiting for the network",
             "downloading locked packages and tools","creating the operator account","enrolling the SSH key",
             "activating preinstalled tools","verifying the private cache","installing the selected tools",
             "checking network and SSH")
NETWORK_CHECKS=("dhcp","dns","https","clock")
ERROR_CODE=re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*")
EXCEPTION=re.compile(r"[A-Z][A-Za-z0-9]*(?:Error|Exception|Expired|Interrupt)")


def setup_failure(line,cycle):
    """A bounded record of a first-boot failure line: a known step and an error family.

    Reasons can hold URLs, paths or tool output. Only a code, an exception
    name, the failed network checks and a curl exit status are kept.
    """
    found=re.fullmatch(rb"ORCAOS SETUP FAILED while (.{1,200}?): (.{0,4096})",line,re.S)
    step=found[1].decode(errors="replace") if found else ""
    reason=found[2].decode(errors="replace").strip() if found else ""
    record=dict(cycle=cycle,step=step if step in SETUP_STEPS else "other",reason="unrecognized")
    curl=re.search(r"\bcurl exit ([0-9]{1,3})\b",reason)
    if reason.startswith("ORCAOS INTERNET UNAVAILABLE"):
        record["reason"]="INTERNET-UNAVAILABLE"
        words=reason.split()[3:]
        checks=[word for word in words if word in NETWORK_CHECKS]
        if checks:
            record["checks"]=checks
    elif reason.startswith("Locked download failed"):
        record["reason"]="DOWNLOAD-FAILED"
    elif len(reason)<=64 and (ERROR_CODE.fullmatch(reason) or EXCEPTION.fullmatch(reason)):
        record["reason"]=reason
    if curl and record["reason"] in ("INTERNET-UNAVAILABLE","DOWNLOAD-FAILED"):
        record["curl_exit"]=int(curl[1])
    return record


def announcements(buf):
    """The console without first-boot failure lines, which can quote ORCAOS markers in their reason."""
    return re.sub(rb"ORCAOS SETUP FAILED[^\n]*",b"",buf)


def announced(buf,marker):
    return marker in announcements(buf)


def setup_line(line,proc,report,cycle):
    """Record a first-boot failure and answer its menu with power off. True for a failure line.

    Nobody answers the guest's recovery menu in a test run. Answering at once
    stops the 10-minute wait. Real users still get the menu (orcaos/console.py).
    """
    if SETUP_MENU in line:
        proc.stdin.write(b"p\r")
        proc.stdin.flush()
    if not line.startswith(b"ORCAOS SETUP FAILED"):
        return False
    failures=report.setdefault("setup_failures",[])
    require(len(failures)<20,"RESULT-BOUNDS")
    failures.append(setup_failure(line,cycle))
    return True


def execute(path,cfg,row,cycle,report,deadline,media=None,refusal=None,stop_enrollment=False):
    if media:
        attempts=report["media_attempts"]
        attempt=dict(index=len(attempts)+1,expected=media,wrong_rtc=cfg["wrong_rtc"],
                     refusal=None,verified=False)
        attempts.append(attempt)
    nonce=secrets.token_hex(16)
    expected=("ORCAOS-PROOF "+nonce+" ").encode()
    selected=False
    confirmed=False
    secured=False
    identified=False
    client=None
    marker=b"ORCAOS INTERNET UNAVAILABLE" if report["isolated"] else b"ORCAOS READY"
    mode="isolated" if report["isolated"] else "connected"
    ready=False
    sent=False
    guest_seen=False
    proof=False
    failed=None
    buf=b""
    last=time.monotonic()
    proc=sp.Popen(vm.command(path,cfg),cwd=path,stdin=sp.PIPE,stdout=sp.PIPE,
                  stderr=sp.DEVNULL,start_new_session=True)
    report["stopped"]=False
    try:
        while proc.poll() is None:
            now=time.monotonic()
            require(now<deadline and now-last<2400,"WATCHDOG")
            source = client.stdout if client else proc.stdout
            if not select.select([source],[],[],3)[0]:
                continue
            data=os.read(source.fileno(),8192)
            if not data:
                require(not client or proof, failed or "SSH-PROBE-DISCONNECTED")
                break
            last=now
            if sent:
                require(len(buf)+len(data)<=65536,"CONSOLE-LINE-BOUNDS")
            buf=(buf+data)[-65536:]
            if stop_enrollment:
                require(not announced(buf,b"ORCAOS READY") and not announced(buf,b"ORCAOS INTERNET UNAVAILABLE")
                        and b"login: " not in buf,"EARLY-LOGIN")
                if b"OrcaOS enrolling SSH key" in buf and not proof and failed is None:
                    vm.poweroff(path,cfg,proc)
                    proof=True
                    report["interrupted_at"]="key-enrollment"
                # Setup can fail before enrollment. Its menu must still be answered.
                while b"\n" in buf:
                    line,buf=buf.split(b"\n",1)
                    if setup_line(line.removesuffix(b"\r"),proc,report,cycle) and failed is None and not proof:
                        failed="SETUP-FAILED"
                continue
            if not report["isolated"] and b"ORCAOS INTERNET UNAVAILABLE" in buf:
                failed_checks=re.search(rb"ORCAOS INTERNET UNAVAILABLE((?: (?:dhcp|dns|https|clock))+)\r?\n",
                                      announcements(buf))
                if failed_checks:
                    report["failed_checks"]=failed_checks[1].decode().split()
                    raise ValueError("GUEST-INTERNET")
            ready = ready or announced(buf,marker)
            if not sent and not media and not refusal and ready:
                host = re.search(rb"(?m)^ORCAOS SSH orca (ssh-ed25519 [A-Za-z0-9+/]{68})\r*\n", buf)
                if host:
                    client = probes(path,cfg,row,cycle,nonce,mode,host[1].decode())
                    sent=True
                    buf=b""
                    continue
            if media and media != "READ-ONLY" and not selected and b"Install on blank virtual disk" in buf:
                proc.stdin.write(b"\x1b[B\r")
                proc.stdin.flush()
                selected=True
            secured = secured or b"ORCAOS SECURE-BOOT VERIFIED" in buf
            if media:
                identified = identified or ("ORCAOS MEDIA "+report["intent"]).encode() in buf
            if media and selected and not confirmed:
                challenge=re.search(rb"Type (orcaos-0-[0-9a-f]{8}) to install",buf)
                if challenge:
                    require(identified and report["case"]!="cpu","UNEXPECTED-CONSENT")
                    if report.get("case")=="changed":
                        disk=vm.regular(path/"disk.raw")
                        with disk.open("r+b") as output:
                            output.seek(1<<20)
                            output.write(b"orcaos-hot-change")
                            output.flush()
                            os.fsync(output.fileno())
                        report["changed_disk"]=sha(disk)
                    confirm=media=="INSTALL" or report.get("case")=="changed"
                    proc.stdin.write((challenge[1] if confirm else b"")+b"\r")
                    proc.stdin.flush()
                    confirmed=True
            while b"\n" in buf:
                line,buf=buf.split(b"\n",1)
                line=line.removesuffix(b"\r")
                if media and identified and (counts:=re.fullmatch(rb"ORCAOS DISKS ([0-9]{1,4}) ([0-9]{1,4})",line)):
                    attempt.update(boot_partitions=int(counts[1]),target_candidates=int(counts[2]))
                if media and b"ORCAOS STAGED" in line:
                    require(media=="INSTALL" and confirmed and not proof and failed is None,"UNEXPECTED-STAGING")
                    proof=True
                if media and b"ORCAOS REFUSED " in line:
                    require(not proof and failed is None and line.count(b"ORCAOS REFUSED ")==1,
                            "DUPLICATE-MEDIA-RESULT")
                    reason=re.search(rb"ORCAOS REFUSED ([A-Za-z0-9-]{1,64})\r?$",line)
                    require(reason,"MEDIA-REFUSAL-FORMAT")
                    failed=reason[1].decode()
                    attempt["refusal"]=failed
                    proof=media!="INSTALL" and failed==media
                    if proof:
                        # Keep the legacy last matching refusal alongside the ordered attempts.
                        report["refusal"]=failed
                if sent and line.startswith(b"PROBE "):
                    safe=observation(line,cycle,cfg)
                    if safe.get("step")=="guest":
                        require(not guest_seen and not proof,"DUPLICATE-OR-LATE-GUEST")
                        guest_seen=True
                    require(len(report["observations"])<300,"RESULT-BOUNDS")
                    report["observations"].append(safe)
                if sent and line.startswith(expected):
                    require(not proof and failed is None,"DUPLICATE-PROOF")
                    result=line[len(expected):]
                    proof=result==b"complete"
                    if not proof:
                        failed=re.sub("[^A-Za-z0-9_-]","",result.decode(errors="ignore"))[:60]
                if setup_line(line,proc,report,cycle) and failed is None and not proof:
                    failed="SETUP-FAILED"
                if refusal:
                    require(b"ORCAOS packages" not in line and b"ORCAOS READY" not in line,
                            "RESTRICTED-ACTIVATION")
                    if line==("ORCAOS PRECHECK "+refusal+" UNACTIVATED").encode():
                        report["refusal"]=refusal
                        proof=True
                elif b"ORCAOS PRECHECK HW-" in line:
                    failed="CPU-REFUSED"
        code=proc.wait(60)
        report["exits"].append(code)
        if media:
            attempt.update(exit_code=code,identified=identified,secure_verified=secured)
        require(code==0 and proof,failed or "NO-POSITIVE-PROOF")
        require(not sent or guest_seen,"MISSING-GUEST")
        require(not media or identified,"MEDIA-IDENTITY")
        require(not media or media=="READ-ONLY" or selected,"MEDIA-MENU-UNOBSERVED")
        require(media!="CANCELLED" or confirmed,"MEDIA-CANCEL-UNOBSERVED")
        require(not media or not cfg.get("secure") or secured, "SECURE-BOOT-UNPROVEN")
        if media:
            attempt["verified"]=True
    finally:
        if proc.poll() is None:
            try:
                vm.poweroff(path,cfg,proc)
                proc.wait(45)
            except Exception:
                proc.terminate()
                try:
                    proc.wait(15)
                except sp.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if client:
            if client.poll() is None:
                client.terminate()
            client.wait(15)
        report["stopped"]=proc.poll() is not None


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("row",choices=[*MATRIX,"internet"])
    parser.add_argument("--arch",choices=("arm64","amd64"),required=True)
    parser.add_argument("--cpu",default="max")
    parser.add_argument("--media",type=Path)
    parser.add_argument("--usb",action="store_true")
    parser.add_argument("--secure",action="store_true")
    parser.add_argument("--layered",action="store_true")
    parser.add_argument("--case",choices=("idle","cancel","no-target","two","small","signature","partition","data","rtc","install","enroll-restart","cpu","changed","ambiguous","corrupt","ram"),default="idle")
    parser.add_argument("--timeout",type=int,default=14400)
    args=parser.parse_args()
    require(args.cpu in (("max","Nehalem","qemu64") if args.arch=="amd64" else ("max","cortex-a72")), "CPU")
    require(args.cpu=="max" or args.row in ("Q3","Q7") or
            (args.arch=="amd64" and args.row in ("Q1","Q2")), "CPU-CONTROL-ROW")
    require(not args.secure or (args.row=="Q7" and args.arch=="amd64"), "SECURE-X86")
    if args.row=="Q7":
        require((args.case=="cpu")== (args.cpu!="max"), "RESTRICTED-MEDIA-CPU")
        require(not(args.case=="corrupt" and args.layered),"THIN-CORRUPT-ONLY")
    connected=args.row=="internet"
    if connected:
        require(args.arch=="amd64" and args.cpu=="max" and platform.system()=="Linux"
                and not (args.media or args.usb or args.secure or args.layered) and args.case=="idle",
                "INTERNET-RUN")
    row=MATRIX["Q2" if connected else args.row]
    os.umask(0o077)
    root=vm.private(vm.BASE)
    lock=(root/"runner.lock").open("a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    name="run-"+secrets.token_hex(8)
    path=root/name
    start=time.monotonic()
    backend="vz" if vm.DARWIN and args.arch=="arm64" and args.cpu=="max" and args.row!="Q7" else "qemu"
    report=dict(row=args.row,arch=args.arch,cpu=args.cpu,backend=backend,verdict="blocked",
                observations=[],exits=[],remaining=[] if connected else row["unverified"],stopped=False,
                isolated=platform.system()=="Linux" and not connected,
                commit=(ROOT/"REVISION").read_text().strip() if (ROOT/"REVISION").is_file() else
                sp.check_output(["git","-C",ROOT,"rev-parse","HEAD"],text=True).strip())
    if backend=="qemu":
        from vm.qemu import cpu_model
        report["effective_cpu"]=cpu_model(report)
    if args.row=="Q7":
        from e2e.storage import fixture, media_profile, verify_media
        report.update(case=args.case,usb=args.usb,transport="usb" if args.usb else "optical",
                      layered=args.layered,secure=args.secure,profile=media_profile(args),media_attempts=[])
    try:
        limits(row, connected)
        if args.row=="Q7":
            require(args.media,"MEDIA-REQUIRED")
            path.mkdir()
            report["stopped"]=True
            media=report["transport"]+".iso"
            vm.clone(args.media.absolute(),path/media)
            report["media"]=sha(path/media)
            report["intent"]=verify_media(path/media,args,report["commit"])
            cfg, expected, before = fixture(path,args,media)
            report.update(expected=expected,ram=cfg["ram"],cores=cfg["cores"])
            execute(path,cfg,args.row,0,report,start+args.timeout,media=expected)
            if args.case=="rtc":
                require(sha(path/"disk.raw")==before["disk.raw"],"RTC-DISK")
                report["media_attempts"][-1]["unchanged"]=len(before)
                cfg["wrong_rtc"]=False
                execute(path,cfg,args.row,0,report,start+args.timeout,media="CANCELLED")
            if args.case=="changed":
                before["disk.raw"]=report["changed_disk"]
            if expected!="INSTALL":
                require(all(sha(path/n)==h for n,h in before.items()),"DISK-CHANGED")
                report["unchanged"]=len(before)
                report["media_attempts"][-1]["unchanged"]=len(before)
            else:
                require(sha(path/"disk.raw")!=before["disk.raw"],"NO-INSTALL")
                create_identity(path)
                cfg.update(drives=["disk.raw"], ssh=2222)
                if args.case=="enroll-restart":
                    execute(path,cfg,args.row,0,report,min(start+args.timeout,time.monotonic()+2400),
                            stop_enrollment=True)
                for cycle in (1,2):
                    execute(path,cfg,args.row,cycle,report,start+args.timeout)
                verify_cycles(report,(1,2))
        else:
            profile=root/(name+".json")
            atomic(profile,dict(schema=1,preset=row["preset"],network="nat",
                                languages=row["extra"],modules=row["modules"]))
            vm.create(argparse.Namespace(arch=args.arch,cpu=args.cpu,profile=str(profile),backend=backend,
                                         ssh=None,management=False,user="orca",test=True,qualification_update=args.row=="Q4"),path)
            profile.unlink()
            cfg=read(path/"config")
            report.update(payload=cfg["manifest"],ram=cfg["ram"],cores=cfg["cores"],
                          image=read(ROOT/"locks/images.json")[args.arch])
            if args.cpu=="qemu64" or (args.row=="Q3" and args.cpu!="max"):
                expected="HW-X86-V3-REQUIRED" if args.arch=="amd64" else "HW-ARM64-DOTPROD-LSE-REQUIRED"
                if args.cpu=="qemu64":
                    expected="HW-SSE42-REQUIRED"
                report.update(expected=expected,remaining=[*row["unverified"],"positive compile on capable guest"])
                execute(path,cfg,args.row,0,report,start+args.timeout,refusal=expected)
            else:
                cycles=2 if connected else 5 if args.row=="Q4" else 3
                for cycle in range(cycles):
                    if args.row=="Q4" and cycle==2:
                        recovered=vm.copy_stopped(path/"previous",previous,path/"recovered",False)
                    if args.row=="Q4" and cycle in (2,3):
                        execute(path/"recovered",recovered,args.row,cycle,report,start+args.timeout)
                    else:
                        execute(path,cfg,args.row,cycle,report,start+args.timeout)
                    if args.row!="Q1" or cycle!=0:
                        cfg["drives"]=["disk.raw"]
                    if args.row=="Q4" and cycle==0:
                        previous=vm.copy_stopped(path,cfg,path/"previous",True)
                verify_cycles(report,range(cycles))
                if connected:
                    proof=[e for e in report["observations"] if e["step"]=="internet"]
                    require([e.get("cycle") for e in proof]==[0,1] and
                            all(e.get("managed") is True and e.get("shell") is True for e in proof),
                            "INTERNET-PROOF")
        report["probes"]="pass"
        if not report["remaining"]:
            report["verdict"]="pass"
    except Exception as error:
        report["reason"]=str(error) if type(error)==ValueError else type(error).__name__
        if report["observations"] or report["stopped"]:
            report["verdict"]="fail"
    finally:
        if path.exists() and report["stopped"]:
            shutil.rmtree(path)
        report.update(elapsed=int(time.monotonic()-start),cleaned=not path.exists())
        atomic(root/(name+".result.json"),report,0o600)
        print(name,args.row,report["verdict"],report.get("reason",report["remaining"]))
    return 0 if report["verdict"]=="pass" else 2


if __name__=="__main__":
    sys.exit(main())
