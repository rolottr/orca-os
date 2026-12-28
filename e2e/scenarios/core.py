"""Run as the disposable guest account. Emit only classifications, never terminal contents."""
import concurrent.futures
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid

HOME = Path.home()
PLAN = Path("/var/lib/orcaos/state.json")
BIN = Path("/opt/orcaos/current")
AGENTS = {"agy": "antigravity", "claude": "claude", "codex": "codex",
          "grok": "grok", "opencode2": "opencode2"}


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def emit(step, **values):
    print("PROBE "+json.dumps(dict(step=step, **values)), flush=True)


def call(*args, timeout=300, cwd=None):
    p = sp.run(args, cwd=cwd, capture_output=True, timeout=timeout, text=True, stdin=sp.DEVNULL)
    check(p.returncode == 0, "COMMAND-"+Path(args[0]).name+"-"+str(p.returncode))
    return p.stdout.strip()


def diagnostic():
    result=sp.run(["orcaos","doctor","--json"],capture_output=True,timeout=600)
    data=json.loads(result.stdout)
    checks=data["checks"]
    if sys.argv[-1:] == ["isolated"]:
        # Only the existing networkless outer runner expects the guest's
        # public probes to fail. Still require real DHCP and all local checks.
        failed={k for k,v in checks.items() if v!="ok"}
        check(result.returncode==1 and data["healthy"] is False and
              failed in ({"dns","https"},{"https"}) and checks["dhcp"]=="ok","ISOLATED-DOCTOR")
    else:
        check(result.returncode==0 and data["healthy"] and checks["https"]=="ok","DOCTOR")
    return data


def rpc(*args):
    j = json.loads(call("orca-ide", *args, "--json"))
    check(j["ok"], "RPC-"+args[0])
    return j["result"]


def worktree():
    name = "probe-"+uuid.uuid4().hex[:8]
    repo = HOME/name
    call("git", "init", "-q", "-b", "main", repo)
    call("git", "-C", repo, "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
         "commit", "-q", "--allow-empty", "-m", "Initial")
    rpc("repo", "add", "--path", str(repo))
    branch = "proof-"+name
    rpc("worktree", "create", "--repo", "path:"+str(repo), "--name", branch, "--base-branch", "main",
        "--setup", "skip", "--no-parent")
    wt, = [Path(i["path"]) for i in rpc("worktree","list")["worktrees"]
           if not i["isMainWorktree"] and Path(i["path"]).name == branch]
    check((wt/".git").is_file(), "WORKTREE")
    (wt/".orcaos-qualification").write_text(json.loads(Path("/etc/orcaos/instance.json").read_text())["instance"])
    return wt


def close(handle):
    rpc("terminal", "close", "--terminal", handle)


def terminal(wt, script, timeout=900, *, failures=None):
    token = uuid.uuid4().hex
    job = wt/(".job-"+token)
    receipt = wt/(".done-"+token)
    job.write_text("set -euo pipefail\ncd -- "+shlex.quote(str(wt))+"\n"+script+"\n")
    cmd = f'test "$PWD" = {shlex.quote(str(wt))} && bash {job.name}; rc=$?; echo "$rc" >{receipt.name}; sleep 60'
    handle = rpc("terminal", "create", "--worktree", "path:"+str(wt), "--command", cmd)["terminal"]["handle"]
    try:
        until = time.monotonic()+timeout
        while not receipt.exists() or not receipt.stat().st_size:
            check(time.monotonic()<until, "PTY-TIMEOUT")
            time.sleep(.5)
        with receipt.open("rb") as stream:
            status=stream.read(5)
        check(re.fullmatch(rb"(0|[1-9][0-9]{0,2})\n",status) and int(status)<=255,"PTY-RECEIPT")
        if int(status):
            reason=(failures or {}).get(int(status),"PTY-FAILED")
            emit("pty-failed",exit_code=int(status),marker=reason)
            raise RuntimeError(reason)
    finally:
        close(handle)
        job.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)


SUDO = """test "$(id -u)" -ne 0
grep -Eq '^NoNewPrivs:[[:space:]]+0$' /proc/self/status
sudo -k
test "$(timeout 10 sudo -n id -u </dev/null)" = 0
sudo -k
test "$(timeout 10 sudo id -u </dev/null)" = 0
"""


def privilege(wt):
    call("bash", "-ec", SUDO)
    terminal(wt, SUDO+"""
test -t 0
echo "$((17*17))" > arithmetic
test -n "$ORCA_TERMINAL_HANDLE"
printf '%s' "${ORCA_SESSION_ID:+present}" > session-flag
""")
    check((wt/"arithmetic").read_text().strip()=="289", "DEMO")
    emit("sudo", shell=True, managed=True, terminal_handle=True, session=bool((wt/"session-flag").read_text()))
    call("sudo", "-n", "useradd", "-M", "negative")
    try:
        result = sp.run(["sudo","-n","runuser","-u","negative","--","sudo","-n","id","-u"],
                        capture_output=True, timeout=15)
        check(result.returncode == 1 and b"sudo" in result.stderr, "NEGATIVE-SUDO")
    finally:
        call("sudo", "-n", "userdel", "negative")


def census(agents):
    found = {}
    paths = {(BIN/n/"native").resolve(): n for n in agents}
    for path in Path("/proc").glob("[0-9]*"):
        try:
            if path.stat().st_uid != os.getuid():
                continue
            exe = (path/"exe").resolve(strict=True)
            name = paths.get(exe)
            if "gemini" in agents and exe.name == "node" and any(
                    b"/gemini/native" in arg for arg in (path/"cmdline").read_bytes().split(b"\0")):
                name = "gemini"
            if name:
                tick = (path/"stat").read_text().rsplit(")",1)[1].split()[19]
                found[(int(path.name),tick)] = (name, (path/"cwd").resolve(),
                                                "orcaos-agent-" in (path/"cgroup").read_text())
        except OSError:
            pass
    return found


def handles_for(wt):
    data = rpc("terminal","list")
    check(not data["truncated"] and len(data["terminals"])==data["totalCount"],"PARTIAL-LIST")
    return {t["handle"] for t in data["terminals"] if t.get("worktreePath")==str(wt)}


def drain_fixtures():
    data=rpc("terminal","list")
    check(not data["truncated"] and len(data["terminals"])==data["totalCount"],"PARTIAL-LIST")
    instance=json.loads(Path("/etc/orcaos/instance.json").read_text())["instance"]
    for row in data["terminals"]:
        wt=Path(row["worktreePath"])
        marker=wt/".orcaos-qualification"
        check(wt.name.startswith("proof-probe-") and not marker.is_symlink() and
              marker.is_file() and marker.read_text()==instance,"UNRELATED-PTY")
        close(row["handle"])
    check(rpc("terminal","list")["totalCount"]==0,"DRAIN")


def launches(wt, agents=AGENTS):
    vendor = json.loads(PLAN.read_text())["plan"]["vendor"]
    detected = {i["id"] for i in rpc("agent","installed")["agents"]}
    check(set(agents.values()) <= detected, "DISCOVERY")
    for n in agents:
        check(vendor[n]["version"] in call(n,"--version"), "VERSION-"+n)
    emit("discovery", agents=sorted(agents))
    check(not census(agents), "DIRTY-START")
    original = handles_for(wt)
    handles = {}
    barrier = __import__("threading").Barrier(len(agents))
    def launch(n):
        barrier.wait(timeout=60)
        receipt = rpc("agent","launch","--agent",agents[n],"--worktree","path:"+str(wt),
                      "--surface","terminal")["outcome"]
        check(receipt["kind"]=="terminal", "RECEIPT")
        handles[n] = receipt["handle"]
    seen = set()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(agents)) as pool:
            jobs = [pool.submit(launch,n) for n in agents]
            deadline = time.monotonic()+600
            while time.monotonic()<deadline:
                for n, cwd, scoped in census(agents).values():
                    if cwd == wt and scoped:
                        seen.add(n)
                if len(seen)==len(agents) and all(j.done() for j in jobs):
                    break
                time.sleep(.2)
            for job in jobs:
                job.result()
        time.sleep(15)
        bad = []
        for n, h in handles.items():
            stream = rpc("terminal","read","--terminal",h)["terminal"]
            screen = rpc("terminal","read","--screen","--terminal",h)["terminal"]
            check(screen["source"]=="screen","SCREEN-"+n)
            text = " ".join(re.findall("[a-z0-9]+", " ".join(screen["tail"]+stream["tail"]).lower()))
            marker = next((p for p in ("sign in","log in","login","authenticate","authorize","api key",
                          "connect","trust","theme","provider","welcome","not signed","ask anything",
                          "get started","network","offline","enter select") if p in text), None)
            if not marker and n=="opencode2" and {"opencode","ask","build","tab","ctrl"}<=set(text.split()):
                marker="interactive prompt"
            emit("launch", agent=n, observed=n in seen, marker=marker)
            if not marker or n not in seen:
                bad.append(n)
        check(not bad, "UNCLASSIFIED-"+",".join(bad))
        if "codex" in agents:
            before=census({"codex":"codex"})
            check(bool(before),"CODEX-EARLY-EXIT")
            rpc("terminal","send","--terminal",handles["codex"],"--interrupt")
            time.sleep(2)
            check(bool(before.keys() & census({"codex":"codex"}).keys()),"CTRL-C-EXIT")
            emit("ctrl-c",agent="codex",observed=True)
    finally:
        failed = []
        for n,h in handles.items():
            try:
                close(h)
            except Exception:
                failed.append(n)
        deadline = time.monotonic()+90
        empty = 0
        while empty<3:
            check(time.monotonic()<deadline, "LEAK")
            time.sleep(2)
            remaining = handles_for(wt)-original
            for handle in remaining:
                close(handle)
            empty = 0 if remaining or census(agents) else empty+1
        emit("cleanup",observed=True)
        check(not failed, "CLOSE-"+",".join(failed))
    check(rpc("status")["runtime"]["reachable"], "RPC-AFTER-LAUNCH")
    emit("concurrent",count=len(agents))


def negative_discovery():
    def installed():
        return {a["id"] for a in rpc("agent","installed")["agents"]}
    original=installed()
    check(set(AGENTS.values())<=original,"AGY-DISCOVERY")
    source=BIN/"bin/agy"
    hidden=source.with_name(".held-"+uuid.uuid4().hex)
    check(source.is_symlink() and not hidden.exists(),"AGY-FIXTURE")
    call("sudo","-n","mv",source,hidden)
    try:
        check(installed()==original-{"antigravity"},"AGY-FALSE-POSITIVE")
    finally:
        call("sudo","-n","mv",hidden,source)
    check(installed()==original,"AGY-RESTORE")
    emit("agy-control",observed=True)


# The outer PTY reports only the job status. Reserve distinct failure codes
# for this probe instead of sending terminal text to the controller.
EARLY_FAILURES=dict(enumerate((
    "EARLY-PTY","EARLY-DIRTY","EARLY-PIPE","EARLY-TIMEOUT","EARLY-IDENTITY",
    "EARLY-OPTION","EARLY-WORKTREE","EARLY-SCOPE","EARLY-EXIT","EARLY-OUTPUT",
    "EARLY-DIAGNOSTIC","EARLY-LEAK"),70))


def early_child(option):
    # Hold the first diagnostic write until /proc has identified the native
    # child. A fast argument error can otherwise fall between two censuses.
    r,w=os.pipe()
    with os.fdopen(r,"rb",buffering=0) as source, os.fdopen(w,"wb",buffering=0) as sink:
        capacity=fcntl.fcntl(w,fcntl.F_GETPIPE_SZ)
        check(0<capacity<=1<<20,"EARLY-PIPE")
        padding=memoryview(bytes(capacity))
        while padding:
            written=sink.write(padding)
            check(written and written>0,"EARLY-PIPE")
            padding=padding[written:]
        proc=sp.Popen(["codex",option],stdin=sp.DEVNULL,stdout=sink,stderr=sink)
        sink.close()
        try:
            path=Path("/proc",str(proc.pid))
            tick=(path/"stat").read_text().rsplit(")",1)[1].split()[19]
            end=time.monotonic()+60
            while True:
                check(time.monotonic()<end,"EARLY-TIMEOUT")
                check(proc.poll() is None,"EARLY-IDENTITY")
                seen=census({"codex":"codex"})
                if seen:
                    check(set(seen)=={(proc.pid,tick)},"EARLY-IDENTITY")
                    # During exec the new exe can be visible before argv.
                    argv=(path/"cmdline").read_bytes()
                    if argv:
                        check(option.encode() in argv.split(b"\0"),"EARLY-OPTION")
                        break
                time.sleep(.01)
            _,cwd,scoped=seen[(proc.pid,tick)]
            scoped=scoped and bool(re.search(r"/orcaos-agent-[0-9a-f]{32}\.scope$",
                                             (path/"cgroup").read_text().strip()))
            remaining=capacity
            while remaining:
                data=source.read(remaining)
                check(data and not any(data),"EARLY-PIPE")
                remaining-=len(data)
            message=bytearray()
            while True:
                check(select.select([source],[],[],max(0,end-time.monotonic()))[0],"EARLY-TIMEOUT")
                chunk=source.read(4096)
                if not chunk:
                    break
                message.extend(chunk)
                check(len(message)<=65536,"EARLY-OUTPUT")
            return cwd,scoped,proc.wait(timeout=max(0,end-time.monotonic())),message
        except sp.TimeoutExpired:
            raise RuntimeError("EARLY-TIMEOUT") from None
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except sp.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=15)


def early_exit():
    check(os.environ.get("ORCA_TERMINAL_HANDLE") and sys.stdin.isatty(),"EARLY-PTY")
    agent={"codex":"codex"}
    check(not census(agent),"EARLY-DIRTY")
    option="--orcaos-invalid-"+uuid.uuid4().hex
    cwd,scoped,code,message=early_child(option)
    check(cwd==Path.cwd(),"EARLY-WORKTREE")
    check(scoped,"EARLY-SCOPE")
    check(code==2,"EARLY-EXIT")
    check(option.encode() in message and b"unexpected argument" in message,"EARLY-DIAGNOSTIC")
    for _ in range(3):
        time.sleep(2)
        check(not census(agent),"EARLY-LEAK")


if __name__ == "__main__":
    check(os.getuid()>0 and PLAN.exists(), "GUEST-ONLY")
    if sys.argv[1:]==["--early-exit"]:
        try:
            early_exit()
        except RuntimeError as error:
            for code,reason in EARLY_FAILURES.items():
                if str(error)==reason:
                    raise SystemExit(code) from None
            raise
        raise SystemExit(0)
    wt = worktree()
    privilege(wt)
    launches(wt)
