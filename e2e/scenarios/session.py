from core import *


def second_apply():
    before = PLAN.read_bytes()
    service = ["systemctl","--user","show","orcaos-server","--property=MainPID","--value"]
    pid = call(*service)
    for _ in range(2):
        call("sudo","-n","orcaos","apply","--profile","/etc/orcaos/profile.json", timeout=900)
        check(before == PLAN.read_bytes() and pid == call(*service),"NONDETERMINISTIC")
    emit("idempotent",count=2)


def restart(count):
    for i in range(count):
        start = time.monotonic()
        call("systemctl","--user","restart","orcaos-server")
        while True:
            try:
                if rpc("status")["runtime"]["reachable"]:
                    break
            except Exception:
                pass
            check(time.monotonic()-start < 600, "RESTART-TIMEOUT")
            time.sleep(2)
        emit("restart",index=i+1,elapsed=int(time.monotonic()-start))


def expect_failure(*args):
    p = sp.run(args,capture_output=True,timeout=300)
    check(p.returncode != 0,"EXPECTED-REFUSAL")


def interrupt(wt, activated, defer=False):
    drain_fixtures()
    state = json.loads(PLAN.read_text())
    journal = PLAN.parent/"journal"
    offset = journal.stat().st_size
    unit = "orcaos-test-"+uuid.uuid4().hex+".service"
    call("sudo","-n","systemd-run","--unit="+unit,"--collect","--quiet",
         "/usr/local/bin/orcaos","add","agent:copilot")
    phase = "activating" if activated else "staging"
    limit = time.monotonic()+3600
    while True:
        check(time.monotonic()<limit,"INTERRUPT-TIMEOUT")
        with journal.open() as stream:
            stream.seek(offset)
            events = [json.loads(line) for line in stream if line.endswith("\n")]
        check(not any(e["event"] in ("healthy","failed") for e in events),"INTERRUPT-MISSED")
        if any(e["event"]==phase for e in events) and (
                not activated or BIN.resolve().name!=state["generation"]):
            break
        time.sleep(.1)
    call("sudo","-n","systemctl","stop",unit)
    check((PLAN.parent/"pending").exists(),"INTERRUPT-MISSING-JOURNAL")
    marker = wt/"after-interrupt"
    marker.write_text("newer")
    pending_diagnostic()
    if activated and defer:
        with (HOME/"interrupted-activation").open("x") as receipt:
            json.dump(dict(state=state,marker=str(marker)),receipt)
        emit("activation-pending",observed=True)
        return
    recover_interruption(state,marker,activated)


def pending_diagnostic():
    result=sp.run(["orcaos","doctor","--json"],capture_output=True,timeout=600)
    check(result.returncode==1 and json.loads(result.stdout)["checks"]["pending"]=="unhealthy",
          "INTERRUPT-DOCTOR")


def after_interruption():
    receipt=json.loads((HOME/"interrupted-activation").read_text())
    state=receipt["state"]
    check((PLAN.parent/"pending").exists() and json.loads(PLAN.read_text())==state and
          BIN.resolve().name!=state["generation"],"ACTIVATION-NOT-PRESERVED")
    pending_diagnostic()
    recover_interruption(state,Path(receipt["marker"]),True)


def recover_interruption(state,marker,activated):
    drain_fixtures()
    if activated:
        call("sudo","-n","orcaos","rollback",state["generation"],timeout=900)
        check(json.loads(PLAN.read_text())==state,"INTERRUPT-ROLLBACK")
    else:
        call("sudo","-n","orcaos","update","resume",timeout=3600)
        check("agent:copilot" in json.loads(PLAN.read_text())["plan"]["groups"],"INTERRUPT-RESUME")
        call("sudo","-n","orcaos","remove","agent:copilot",timeout=3600)
    check(marker.read_text()=="newer" and not (PLAN.parent/"pending").exists(),"RECOVERY-DATA")
    generations=[p for p in BIN.parent.iterdir() if re.fullmatch("[0-9a-f]{32}",p.name)]
    check(len(generations)<=2 and BIN.resolve() in generations,"PRUNE")
    emit("interrupt",marker="activating" if activated else "staging",observed=True)


def forward_update(folder):
    import base64
    import hashlib
    archive=Path(__file__).with_name("pnpm-forward.tgz")
    pin=json.loads(archive.with_suffix(".json").read_text())
    payload=archive.read_bytes()
    check(len(payload)==pin["size"] and hashlib.sha256(payload).hexdigest()==pin["sha256"] and
          pin["verification"]=="npm sha512-"+base64.b64encode(hashlib.sha512(payload).digest()).decode(),
          "UPDATE-FIXTURE")
    cache=PLAN.parent/"cache"/pin["sha256"]
    check(not cache.exists(),"UPDATE-DIRTY")
    call("sudo","-n","install","-m","0644",archive,cache)
    previous=json.loads(PLAN.read_text())["plan"]
    proposal=folder/"forward.json"
    previous["vendor"]["pnpm"]=pin
    proposal.write_text(json.dumps(previous,sort_keys=True))
    digest=hashlib.sha256(proposal.read_bytes()).hexdigest()
    opts=["--manifest",proposal,"--sha256",digest]
    changes=json.loads(call("sudo","-n","orcaos","update","plan",*opts,"--json"))
    check(set(changes)=={"pnpm"} and changes["pnpm"]["to"]==pin,"UPDATE-PLAN")
    call("sudo","-n","orcaos","update","apply",*opts,"--confirm",digest,timeout=3600)
    active=json.loads(PLAN.read_text())["plan"]
    check(active["lock"]!=previous["lock"] and active["vendor"]["pnpm"]==pin and
          call("pnpm","--version")==pin["version"],"UPDATE-ACTIVATION")
    diagnostic()
    emit("forward-update",tool="pnpm",observed=True)
    return pin


def staging_failure():
    drain_fixtures()
    initial=PLAN.read_bytes()
    generation=BIN.resolve()
    pid=call("systemctl","--user","show","orcaos-server","-p","MainPID","--value")
    journal=PLAN.parent/"journal"
    offset=journal.stat().st_size
    directory=HOME/".blood"
    directory.mkdir(mode=0o700)
    try:
        result=sp.run(["sudo","-n","orcaos","add","blood"],capture_output=True,timeout=3600)
        check(result.returncode==1 and b'"BLOOD-UNMANAGED"' in result.stdout,"STAGE-REFUSAL")
    finally:
        directory.rmdir()
    with journal.open() as stream:
        stream.seek(offset)
        events=[json.loads(line) for line in stream]
    check([e["event"] for e in events]==["packages","staging","failed","restored"],"STAGE-JOURNAL")
    partial=events[1]["generation"]
    check(re.fullmatch("[0-9a-f]{32}",partial) and events[2]["generation"]==partial and
          not (BIN.parent/partial).exists() and events[-1]["generation"]==generation.name and
          not (PLAN.parent/"pending").exists() and BIN.resolve()==generation and PLAN.read_bytes()==initial,
          "STAGE-RECOVERY")
    check(call("systemctl","--user","show","orcaos-server","-p","MainPID","--value")==pid,"STAGE-HEALTH")
    diagnostic()
    emit("staging-refusal",observed=True)


def console_add_go():
    # Keep console stdin on sudo, as in "sudo orcaos add go >log 2>&1".
    check(os.isatty(0) and os.tcgetpgrp(0)==os.getpgrp(),"PACKAGE-CONSOLE")
    with tempfile.TemporaryFile() as log:
        result=sp.run(["sudo","-n","orcaos","add","go"],stdout=log,stderr=sp.STDOUT)
    check(result.returncode==0 and not (PLAN.parent/"pending").exists(),"PACKAGE-COMMIT")
    state=json.loads(PLAN.read_text())
    version=state["plan"]["packages"]["golang-go"]
    check(state["packages"].get("golang-go")==version and
          call("dpkg-query","-W","-f=${Version}","golang-go")==version and
          not call("sudo","-n","dpkg","--audit"),"PACKAGE-CHANGE")
    emit("console-package",tool="go",observed=True)


def recovery(wt):
    drain_fixtures()
    import pty
    import fcntl
    import termios
    initial = PLAN.read_bytes()
    with tempfile.TemporaryDirectory() as d:
        path = Path(d)
        def wizard(lines):
            master,slave = pty.openpty()
            try:
                p=sp.Popen(["orcaos","install","--output",path/"intent"],stdin=slave,cwd=d,
                           stdout=sp.DEVNULL,stderr=sp.DEVNULL)
                os.write(master,lines)
                check(p.wait(timeout=60)==0,"WIZARD")
            finally:
                os.close(master)
                os.close(slave)
        wizard(b"cancel\n")
        check(not (path/"intent").exists() and PLAN.read_bytes()==initial,"CANCEL")
        wizard(b"developer\n\n\nsave\n\n")
        call("orcaos","profile","export","--output",path/"bundle")
        check(json.loads(call("orcaos","plan","--profile",path/"intent","--json"))==
              json.loads((path/"bundle/resolved.json").read_text()),"REPLAY")
        for bad in ('{"schema":1,"schema":1}', '{"secret":"PRIVATE-SENTINEL"}'):
            (path/"invalid").write_text(bad)
            expect_failure("sudo","-n","orcaos","apply","--profile",path/"invalid")
        expect_failure("sudo","-n","orcaos","remove","bun")
        expect_failure("sudo","-n","orcaos","update","apply","--manifest",path/"bundle/resolved.json",
                       "--sha256","0"*64)
        check(PLAN.read_bytes()==initial,"MUTATED")
        check(call("sudo","-n","flock","/var/lib/orcaos/writer","sh","-c",
              "orcaos add go >/dev/null 2>&1 || echo refused")=="refused","WRITER")
        # Mount a tiny private filesystem in the disposable guest namespace only.
        space=sp.run(["sudo","-n","unshare","-m","--propagation","private","sh","-ec",
                      """mount --bind /opt/orcaos/rescue "$1"
mount -t tmpfs -o size=2m,nodev,nosuid tmpfs /opt/orcaos
mkdir /opt/orcaos/rescue
mount --bind "$1" /opt/orcaos/rescue
exec /usr/local/bin/orcaos add go""","guard",path],capture_output=True,timeout=300)
        check(space.returncode and b'"SPACE"' in space.stdout and PLAN.read_bytes()==initial and
              not (PLAN.parent/"pending").exists(),"LOW-DISK")
        emit("low-disk",observed=True)
        staging_failure()
        pin=forward_update(path)
        sentinel = wt/"keep"
        sentinel.write_text("persistent")
        for component in ("go","blood"):
            if component=="go":
                console_add_go()
            else:
                call("sudo","-n","orcaos","add",component,timeout=3600)
            call(component,"version" if component=="go" else "--version")
            call("sudo","-n","orcaos","remove",component,timeout=3600)
            check(sentinel.read_text()=="persistent","DATA-LOSS")
            check(call("pnpm","--version")==pin["version"],"UPDATE-DOWNGRADE")
        call("orcaos","profile","export","--output",path/"forward")
        export=path/"forward"
        check(json.loads((export/"vendor.json").read_text())["pnpm"]==pin and
              json.loads((export/"resolved.json").read_text())==json.loads(
                    call("orcaos","plan","--profile",export/"profile.json","--json")),"UPDATE-EXPORT")
        second_apply()
        old=json.loads(PLAN.read_text())
        cache = Path("/var/lib/orcaos/cache")/old["plan"]["vendor"]["bun"]["sha256"]
        backup = cache.with_suffix(".original")
        call("sudo","-n","cp",cache,backup)
        try:
            call("sudo","-n","truncate","-s","1",cache)
            expect_failure("sudo","-n","orcaos","add","go")
            bad=sp.run(["orcaos","doctor","--json"],capture_output=True,timeout=600)
            check(bad.returncode==1 and json.loads(bad.stdout)["checks"]["cache.bun"]!="ok","CACHE-DOCTOR")
        finally:
            call("sudo","-n","mv",backup,cache)
        check(json.loads(PLAN.read_text())==old,"CACHE-CHANGED-GENERATION")
        import socket
        with socket.socket() as conflict:
            conflict.bind(("127.0.0.1",3773))
            conflict.listen(1)
            collision=sp.run(["sudo","-n","orcaos","add","t3"],capture_output=True,timeout=3600)
            check(collision.returncode and b"T3-PORT-IN-USE" in collision.stdout,"T3-CONFLICT")
        check(not (PLAN.parent/"pending").exists() and json.loads(PLAN.read_text())==old and
              BIN.resolve().name==old["generation"] and rpc("status")["runtime"]["reachable"],"AUTO-RESTORE")
        diagnostic()
        emit("auto-rollback",observed=True)
        generations=[p for p in BIN.parent.iterdir() if re.fullmatch("[a-f0-9]{32}",p.name)]
        check(len(generations)<=2 and BIN.resolve() in generations,"PRUNE")
        check("PRIVATE-SENTINEL" not in json.dumps(diagnostic()),"DOCTOR")
        emit("recovery",wizard=True,cache=True,writer=True)


def mcp_screenshot():
    import base64
    requests=[
        dict(id=1,method="initialize",params={"protocolVersion":"2025-06-18","capabilities":{},
                                              "clientInfo":{"name":"orcaos-check","version":"1"}}),
        dict(method="notifications/initialized"),
        dict(id=2,method="tools/list"),
        dict(id=3,method="tools/call",params={"name":"screenshot","arguments":{}})]
    stream="".join(json.dumps(dict(jsonrpc="2.0",**r))+"\n" for r in requests)
    data=sp.run(["orcaos","desktop","mcp"],input=stream,text=True,capture_output=True,check=True,timeout=420)
    answer=[json.loads(line) for line in data.stdout.splitlines()]
    check([item["id"] for item in answer]==[1,2,3],"MCP-REPLIES")
    check(answer[0]["result"]["protocolVersion"]=="2025-06-18","MCP-INIT")
    check({t["name"] for t in answer[1]["result"]["tools"]}=={"start","exec","screenshot","stop"},"MCP-TOOLS")
    image,=answer[2]["result"]["content"]
    check(image["mimeType"]=="image/png" and image["type"]=="image" and
          base64.b64decode(image["data"],validate=True).startswith(b"\x89PNG\r\n\x1a\n"),"MCP-PNG")


def desktops(wt, browser=False):
    check(not list(Path("/tmp/.X11-unix").glob("X*")), "DISPLAY-NOT-IDLE")
    barrier=wt/("barrier-"+uuid.uuid4().hex)
    barrier.mkdir()
    def client(i):
        exercise = ""
        if browser:
            test = shlex.quote(str(Path(__file__).with_name("browser.cjs")))
            exercise = f"orcaos desktop exec orcaos-browser {test} display{i}"
        script = f"""d={shlex.quote(str(barrier))}
orcaos desktop start > "$d/{i}.display"
trap 'orcaos desktop stop' EXIT
orcaos desktop exec xterm -title Fixture{i} -e sh -c 'echo screen{i}; sleep 1800' &
for t in {{1..90}}; do orcaos desktop exec xdotool search --name Fixture{i} && break; sleep 1; done
orcaos desktop exec xdotool search --name Fixture{i}
orcaos desktop exec xdotool type abc{i}
echo clip{i} | orcaos desktop exec xclip -selection clipboard
orcaos desktop screenshot "$d/{i}.png"
python3 {shlex.quote(str(Path(__file__).resolve()))} --mcp
if ORCA_TERMINAL_HANDLE=invalid orcaos desktop exec true; then exit 1; fi
orcaos desktop exec printenv XAUTHORITY > "$d/{i}.auth"
{exercise}
touch "$d/{i}.ready"
for t in {{1..900}}; do test -e "$d/go" && break; sleep 1; done
test -e "$d/go"
test "$(orcaos desktop exec xclip -o -selection clipboard)" = clip{i}
if XAUTHORITY=$(cat "$d/{1-i}.auth") DISPLAY=$(cat "$d/{i}.display") xdpyinfo 2>/dev/null; then exit 1; fi
"""
        terminal(wt,script,1800)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(client,i) for i in range(2)]
        try:
            deadline=time.monotonic()+900
            while len(list(barrier.glob("*.ready")))<2:
                for j in jobs:
                    if j.done():
                        j.result()
                check(time.monotonic()<deadline,"DESKTOP-START")
                time.sleep(2)
            for ext in (".display",".png",".auth"):
                a,b=[(barrier/(str(i)+ext)).read_bytes() for i in range(2)]
                check(a and b and a!=b,"DISPLAY-COLLISION")
            if browser:
                a,b=[(wt/f"proof-display{i}.png").read_bytes() for i in range(2)]
                check(a and b and a!=b,"BROWSER-COLLISION")
                emit("browser",screens=2,sandbox=True)
            for handle in handles_for(wt):
                expect_failure("env","ORCA_TERMINAL_HANDLE="+handle,"orcaos","desktop","exec","true")
            emit("mcp",screens=2)
            call("systemctl","--user","restart","orcaos-desktop")
        finally:
            (barrier/"go").touch()
        for job in jobs:
            job.result()
    for _ in range(3):
        time.sleep(2)
        check(not list(Path("/tmp/.X11-unix").glob("X*")),"DISPLAY-LEAK")
    emit("desktop",screens=2,broker_restart=True)


def pressure_result(proc, before, after, collected):
    delta={key:after[key]-before[key] for key in ("oom","oom_kill","oom_group_kill")}
    armed=proc.stdout==b"armed\n"
    emit("pressure",exit_code=proc.returncode,armed=armed,collected=collected,**delta)
    check(armed,"PRESSURE-NOT-ARMED")
    check(proc.returncode>0,"PRESSURE-EXIT")
    check(delta["oom"]>0,"PRESSURE-NO-OOM")
    check(delta["oom_kill"]>0,"PRESSURE-NO-KILL")
    # OOMPolicy=kill counts a group event separately from its victims.
    check(delta["oom_group_kill"]==1,"PRESSURE-GROUP-KILL")
    check(collected,"PRESSURE-NOT-COLLECTED")
    emit("scoped-oom",observed=True)


def scoped_pressure(lease):
    check(re.fullmatch("[0-9a-f]{24}",lease["id"]),"PRESSURE-ID")
    name="orcaosdesk"+lease["id"]+".slice"
    group=call("systemctl","--user","show",name,"-p","ControlGroup","--value")
    uid=os.getuid()
    check(group==f"/user.slice/user-{uid}.slice/user@{uid}.service/"+name,"PRESSURE-SLICE")
    parent=Path("/sys/fs/cgroup"+group)
    check(int((parent/"memory.max").read_text())==1536<<20 and
          int((parent/"memory.current").read_text())<1<<30 and
          int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0])>512<<10,
          "PRESSURE-HEADROOM")
    def events():
        counts=dict(line.split() for line in (parent/"memory.events").read_text().splitlines())
        check({"oom","oom_kill","oom_group_kill"}<=counts.keys(),"PRESSURE-COUNTERS")
        return {key:int(value) for key,value in counts.items()}
    before=events()
    unit="orcaos-pressure-"+uuid.uuid4().hex+".service"
    program="""from pathlib import Path
import sys
path=Path("/sys/fs/cgroup"+Path("/proc/self/cgroup").read_text().strip().split("::",1)[1])
if (path!=Path(sys.argv[1]) or int((path/"memory.max").read_text())!=48<<20
        or int((path/"memory.swap.max").read_text())!=0 or int((path/"pids.max").read_text())!=4
        or int((path/"memory.oom.group").read_text())!=1):
    raise SystemExit(2)
print("armed",flush=True)
memory=bytearray(96<<20)
"""
    proc=sp.run(["systemd-run","--user","--quiet","--collect","--wait","--pipe","--slice="+name,"--unit="+unit,
                 "-p","MemoryMax=48M","-p","MemorySwapMax=0","-p","TasksMax=4","-p","OOMPolicy=kill",
                 "-p","RuntimeMaxSec=45","/usr/bin/python3","-I","-c",program,parent/unit],
                stdin=sp.DEVNULL,capture_output=True,timeout=90)
    for _ in range(40):
        if not (parent/unit).exists():
            break
        time.sleep(.5)
    pressure_result(proc,before,events(),not (parent/unit).exists())


def display_lifecycle(wt):
    import signal
    runtime=Path(os.environ["XDG_RUNTIME_DIR"])/"orcaos"
    store=runtime/"leases.json"
    barrier=wt/("life-"+uuid.uuid4().hex)
    barrier.mkdir()
    other=worktree()

    def leases():
        return list(json.loads(store.read_text()).values())

    def wait_for(test, limit, code):
        end=time.monotonic()+limit
        while not test():
            check(time.monotonic()<end,code)
            time.sleep(1)

    def holder(i):
        script=f"""d={shlex.quote(str(barrier))}
orcaos desktop start > "$d/{i}"
trap 'orcaos desktop stop' EXIT
orcaos desktop exec printenv DISPLAY | cmp "$d/{i}" -
(for t in {{1..900}}; do test -e "$d/go" && break; sleep 1; done; test -e "$d/go") &
shell_job=$!
touch "$d/{i}.started"
wait "$shell_job"
test -e "$d/go"
orcaos desktop exec xdpyinfo >/dev/null
test "$((17*17))" = 289
"""
        terminal(other if i==2 else wt,script,1500)

    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        jobs=[pool.submit(holder,i) for i in range(3)]
        try:
            def started():
                for j in jobs:
                    if j.done():
                        j.result()
                return len(list(barrier.glob("*.started")))==3
            wait_for(started,600,"DISPLAY-LIMIT-START")
            before=leases()
            check(len(before)==3 and len({v["worktree"] for v in before})==2,"DISPLAY-COUNT")
            terminal(wt,"if orcaos desktop start >limit.log 2>&1; then exit 1; fi\ngrep -q DISPLAY-CAPACITY limit.log")
            target=before[0]
            scoped_pressure(target)
            check({v["id"]:v["xfiles"] for v in leases()}=={v["id"]:v["xfiles"] for v in before},
                  "OOM-PEER")
            for lease in before:
                check(re.fullmatch("[0-9a-f]{24}",lease["id"]) and lease["number"] in (20,21,22),
                      "OOM-DISPLAY")
                peer=sp.run(["xdpyinfo","-display",":"+str(lease["number"])],
                            env=dict(os.environ,XAUTHORITY=str(runtime/lease["id"]/"auth")),
                            stdout=sp.DEVNULL,stderr=sp.DEVNULL,timeout=15)
                check(peer.returncode==0,"OOM-DISPLAY")
            suffix="/orcaosdesk"+target["id"]+".service"
            matches=[]
            for p in Path("/proc").glob("[0-9]*"):
                try:
                    if (p/"cgroup").read_text().strip().endswith(suffix) and (p/"comm").read_text().strip()=="Xtigervnc":
                        matches.append(p)
                except OSError:
                    pass
            victim,=matches
            fd=os.pidfd_open(int(victim.name))
            try:
                check(victim.stat().st_uid==os.getuid() and (victim/"exe").samefile("/usr/bin/Xtigervnc") and
                      (victim/"cgroup").read_text().strip().endswith(suffix),"DISPLAY-OWNER")
                signal.pidfd_send_signal(fd,signal.SIGTERM)
            finally:
                os.close(fd)
            wait_for(lambda:any(t["id"]==target["id"] and t.get("restarts")==1 for t in leases()),270,
                     "DISPLAY-RESTART")
            after={v["id"]:v for v in leases()}
            check(len(after)==3 and all(after[v["id"]]["xfiles"]==v["xfiles"] for v in before[1:]),
                  "PEER-RESTART")
        finally:
            (barrier/"go").touch()
        for job in jobs:
            job.result()
    check(not leases(),"LEASE-LEAK")
    terminal(wt,"orcaos desktop start")
    first,=leases()
    wait_for(lambda:any(v["id"]==first["id"] and v["detached"] and v["missing"]>=2 for v in leases()),
             90,"DETACH-UNOBSERVED")
    for location in (wt,other):
        terminal(location,"orcaos desktop start")
    prior={v["id"]:v["xfiles"] for v in leases()}
    check(len(prior)==3 and first["id"] in prior,"DETACHED-CAP")
    terminal(other,"orcaos desktop start")
    replaced={v["id"]:v["xfiles"] for v in leases()}
    check(len(replaced)==3 and set(prior)-set(replaced)=={first["id"]} and
          all(prior[i]==replaced[i] for i in prior.keys() & replaced.keys()) and
          not (runtime/first["id"]).exists(),"DETACHED-EVICTION")
    emit("oldest-detached",observed=True)
    call("systemctl","--user","set-environment","ORCAOS_DESKTOP_GRACE=5")
    try:
        call("systemctl","--user","restart","orcaos-desktop")
        wait_for(lambda:not leases(),50,"EVICTED-PEER-EXPIRY")
        terminal(wt,"orcaos desktop start")
        check(len(leases())==1,"GRACE-MISSING")
        wait_for(lambda:not leases(),50,"DESKTOP-EXPIRY")
        check(not list(Path("/tmp/.X11-unix").glob("X*")),"STALE-SOCKET")
        emit("display-recovery",screens=3,observed=True)
    finally:
        call("systemctl","--user","unset-environment","ORCAOS_DESKTOP_GRACE")
        call("systemctl","--user","restart","orcaos-desktop")
    identities=set()
    for i in range(10):
        record=barrier/("repeat-"+str(i))
        terminal(wt,f"""orcaos desktop start
trap 'orcaos desktop stop' EXIT
orcaos desktop exec printenv ORCAOS_DESKTOP_DIR > {shlex.quote(str(record))}
orcaos desktop start
orcaos desktop exec printenv ORCAOS_DESKTOP_DIR | cmp {shlex.quote(str(record))} -
""")
        identity=Path(record.read_text().strip())
        check(identity.parent==runtime and identity not in identities and not identity.exists() and
              not leases() and not list(Path("/tmp/.X11-unix").glob("X*")),"DISPLAY-REUSE")
        identities.add(identity)
    emit("desktop-repeat",count=len(identities))


def audit():
    diagnostic()
    listeners=call("ss","-Hlnt").splitlines()
    info=json.loads(Path("/etc/orcaos/instance.json").read_text())
    allowed=[]
    if info.get("public") and info["console"] in ("ttyS0","ttyAMA0"):
        sys.path.insert(0,"/opt/orcaos/rescue")
        from orcaos.network import MANAGEMENT_ADDRESS
        allowed=[MANAGEMENT_ADDRESS+":22"]
    check([line.split()[3] for line in listeners if not line.split()[3].startswith(("127.","[::1]:"))]
          ==allowed,"LISTENER")
    check(not census(AGENTS),"ORPHAN")
    emit("audit",listeners=len(listeners),disk_used=shutil.disk_usage("/").used,
         kernel=os.uname().release,arch=os.uname().machine,
         memory_available=int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]))


if __name__=="__main__" and sys.argv[1:]==["--mcp"]:
    mcp_screenshot()
