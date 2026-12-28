from core import *
from builds import builds
from session import after_interruption, audit, desktops, display_lifecycle, expect_failure, interrupt, recovery, restart, second_apply
from workloads import dynamic_docker, modules, reverse
import hashlib
import threading


def pulse():
    while True:
        time.sleep(20)
        print("ORCAOS-PULSE",flush=True)


def run(row,cycle):
    check(PLAN.exists() and os.getuid()>0 and not Path("/mnt/orcaos/host").exists(),"GUEST-ONLY")
    info=json.loads(Path("/etc/orcaos/instance.json").read_text())
    plan=json.loads(PLAN.read_text())["plan"]
    fields=[set(line.split(":",1)[1].split()) for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.split(":")[0].strip() in ("Features","flags")]
    check(fields,"CPU-FLAGS")
    flags=set.intersection(*fields)
    v3=info["arch"]=="amd64" and "x86-64-v3 (supported" in call("/lib64/ld-linux-x86-64.so.2","--help")
    emit("guest",cycle=cycle,lock=plan["lock"],instance=hashlib.sha256(info["instance"].encode()).hexdigest(),
         processors=len(fields),v3=v3,arch=info["arch"],
         flags=sorted(flags & set("avx avx2 fma bmi1 bmi2 xsave movbe f16c abm lzcnt sse4_2 asimd asimddp atomics".split())))
    ready=time.monotonic()+600
    while True:
        try:
            if rpc("status")["runtime"]["reachable"]:
                break
        except Exception:
            pass
        check(time.monotonic()<ready,"BOOT-RPC")
        time.sleep(2)
    wt=worktree()
    privilege(wt)
    if row=="internet":
        check(plan["profile"]["network"]=="nat","PROFILE")
        call("getent","ahostsv4","registry.npmjs.org",timeout=30)
        call("curl","-qfsS4","--max-time","30","https://registry.npmjs.org/-/ping","-o","/dev/null")
        terminal(wt, """getent ahostsv4 registry.npmjs.org >/dev/null
curl -qfsS4 --max-time 30 https://registry.npmjs.org/-/ping -o /dev/null
npm ping --fetch-retries=1 --fetch-timeout=30000
""")
        audit()
        emit("internet",cycle=cycle,shell=True,managed=True)
        return
    if row=="Q1":
        server=call("systemctl","--user","show","orcaos-server","-p","ExecStart","--value")
        check(all(flag in server for flag in ("--no-pairing","--refuse-public","127.0.0.1")),"PAIRING-POLICY")
        check(Path("/etc/cloud/cloud-init.disabled").exists(), "SEED-ACTIVE")
        marker=HOME/"seed-state"
        if cycle==0:
            marker.write_text(info["instance"])
        else:
            check(marker.read_text()==info["instance"],"SEED-REPLAY")
            emit("seed-preserved",cycle=cycle)
    if row=="Q4":
        marker=HOME/"checkpoint-data"
        if cycle==0:
            marker.write_text("before")
        elif cycle==1:
            check(marker.read_text()=="before","CHECKPOINT-INITIAL")
            marker.write_text("newer")
            interrupt(wt,False)
        else:
            check(marker.read_text()==("before" if cycle in (2,3) else "newer"),"RESTORE-MISMATCH")
            emit("restore",cycle=cycle,observed=True)
            if cycle==2:
                interrupt(wt,True,defer=True)
                return
            elif cycle==3:
                after_interruption()
            elif cycle==4:
                dynamic_docker(wt)
    if row=="Q7":
        check(Path("/etc/orcaos/enrolled").exists() and not (PLAN.parent/"pending").exists(),"ENROLLMENT")
        def snapshot(action, *opts):
            return json.loads(call("sudo","-n","orcaos","snapshot",action,*opts,"--json",timeout=600))
        home_marker=HOME/"snapshot-home"
        root_marker=Path("/var/lib/orcaos/snapshot-marker")
        if cycle==1:
            second_apply()
            first=snapshot("create")["snapshot"]
            check(snapshot("status")["snapshot"]==first,"SNAPSHOT-STATUS")
            expect_failure("sudo","-n","orcaos","snapshot","discard","--confirm","mismatch")
            check(snapshot("status")["snapshot"]==first and snapshot("discard","--confirm",first)["discarded"]
                  and not (PLAN.parent/"snapshot.json").exists(),"SNAPSHOT-DISCARD")
            emit("discard",observed=True)
            receipt=snapshot("create")
            check(receipt["snapshot"]!=first,"SNAPSHOT-REUSE")
            home_marker.write_text("after-checkpoint")
            call("sudo","-n","touch",root_marker)
            snapshot("merge","--confirm",receipt["snapshot"])
            check(snapshot("status").get("pending") is True,"SNAPSHOT-NOT-PENDING")
        else:
            check(home_marker.read_text()=="after-checkpoint" and not root_marker.exists(),"SNAPSHOT-MERGE")
            check(not Path("/var/lib/orcaos/snapshot.json").exists(),"STALE-SNAPSHOT")
            emit("snapshot",observed=True)
    if cycle==0:
        second_apply()
        if row in ("Q2","Q8"):
            negative_discovery()
            terminal(wt,"python3 /opt/scenarios/core.py --early-exit",failures=EARLY_FAILURES)
            emit("early-exit",agent="codex",exit_code=2,observed=True)
            restart(20 if row=="Q2" else 1)
            privilege(wt)
        if row=="Q4":
            recovery(wt)
        if row in ("Q5","Q6","Q8"):
            desktops(wt, browser=row!="Q5")
        if row=="Q5":
            display_lifecycle(wt)
        if row in ("Q6","Q8"):
            modules(wt)
    if cycle in (0,2):
        if row in ("Q1","Q2","Q7","Q8"):
            if row in ("Q2","Q8"):
                launches(wt,{n:AGENTS[n] for n in ("agy","codex","grok")})
            launches(wt)
        if row in ("Q1","Q2","Q3","Q7","Q8"):
            builds(wt,plan["profile"])
    if row in ("Q6","Q8") and cycle==2:
        reverse(wt)
    audit()


if __name__=="__main__":
    row,cycle,nonce,mode=sys.argv[1:]
    check(mode in ("connected","isolated"),"PROBE-MODE")
    threading.Thread(target=pulse,daemon=True).start()
    try:
        run(row,int(cycle))
        print("ORCAOS-PROOF",nonce,"complete",flush=True)
    except Exception as error:
        code=str(error) if type(error) is RuntimeError else type(error).__name__
        print("ORCAOS-PROOF",nonce,"failed",re.sub("[^A-Za-z0-9_-]","",code)[:60],flush=True)
    time.sleep(2)
    call("sudo","-n","systemctl","poweroff","--no-block")
