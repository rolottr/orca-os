from core import *

DOCKER = """
sudo -n /usr/bin/python3 -I /opt/scenarios/peer.py --preflight
export DOCKER_HOST=unix:///run/user/$(id -u)/docker.sock
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
mkdir docker-fixture
cd docker-fixture
cp /usr/bin/busybox .
printf 'FROM scratch\nCOPY busybox /busybox\nENTRYPOINT ["/busybox"]\n' >Dockerfile
cat >compose.yaml <<'YAML'
services:
  web:
    image: orcaos-local:proof
    build: .
    ports: ['18080:8080']
    mem_limit: 96m
    volumes: [proof:/data]
    command: [sh,-c,"test -f /data/index.html || echo 289 >/data/index.html; exec /busybox httpd -f -p 8080 -h /data"]
  peer:
    image: orcaos-local:proof
    pull_policy: never
    command: [sleep,'3600']
volumes:
  proof:
YAML
trap 'docker compose down -v --rmi local; docker image rm orcaos-local:proof || true' EXIT
docker compose build
docker compose up --pull never -d
test "$(docker compose exec -T peer /busybox wget -qO- http://web:8080)" = 289
test "$(curl -fsS http://127.0.0.1:18080)" = 289
ss -Hlnt "sport = :18080" | grep -Eq "(0[.]0[.]0[.]0|\\*|\\[::\\]):18080"
sudo -n /usr/bin/python3 -I /opt/scenarios/peer.py
docker compose exec -T web /busybox sh -c 'echo persist >/data/proof'
systemctl --user restart orcaos-docker
for t in {1..120}; do docker info >/dev/null 2>&1 && break; sleep 1; done
docker info --format '{{json .SecurityOptions}}' | grep -q rootless
docker compose up --pull never -d
test "$(docker compose exec -T web /busybox cat /data/proof)" = persist
"""


def removal_error(tail):
    # Transaction progress may precede the CLI's final --json record.
    line=tail.rstrip(b"\n").rsplit(b"\n",1)[-1]
    allowed=("APT-SIMULATION","APT-REMOVAL","APT-UNLOCKED","PACKAGE-ARCH","DPKG-AUDIT","CHECKPOINT-REQUIRED",
             "RESUME-OR-ROLLBACK","SPACE","STALE-PLAN","CLOSE-MANAGED-TERMINALS","STOP-DESKTOPS",
             "RPC-UNREACHABLE","BROWSER-APPARMOR","BROWSER-PATH","CalledProcessError",
             "TimeoutExpired","BlockingIOError","FileNotFoundError","PermissionError")
    try:
        # Accept either key order, but never extra or duplicate fields.
        pairs=json.loads(line.decode("utf-8"),object_pairs_hook=tuple)
        if type(pairs) is tuple and len(pairs)==2:
            record=dict(pairs)
            if record.get("healthy") is False and record.get("error") in allowed:
                return record["error"]
    except (ValueError,RecursionError):
        pass
    return "UNCLASSIFIED"


def remove_module(name):
    check(name in ("desktop","browser","docker","t3","agent:copilot","agent:gemini"),"UNKNOWN-MODULE")
    with tempfile.TemporaryFile() as output:
        try:
            proc=sp.run(["sudo","-n","orcaos","remove",name,"--json"],timeout=3600,
                        stdin=sp.DEVNULL,stdout=output,stderr=sp.DEVNULL)
        except sp.TimeoutExpired:
            raise RuntimeError("REMOVE-TIMEOUT-"+name.replace(":","-")) from None
        if proc.returncode:
            output.seek(max(0,output.tell()-1024))
            code=removal_error(output.read(1024))
            tool=name.replace(":","-")
            emit("remove-failed",tool=tool,exit_code=proc.returncode,marker=code,
                 pending=(PLAN.parent/"pending").exists())
            raise RuntimeError("REMOVE-"+tool+"-"+code)
    check(not (PLAN.parent/"pending").exists(),"REMOVE-PENDING")


def dynamic_docker(wt):
    uid=os.getuid()
    initial=json.loads(PLAN.read_text())["plan"]
    check(initial["profile"]["preset"]=="developer" and "docker" not in initial["groups"],"DOCKER-BASE")
    drop=Path(f"/etc/systemd/system/user@{uid}.service.d/90-orcaos-delegate.conf")
    unit=f"user@{uid}.service"
    group=call("systemctl","show",unit,"-p","ControlGroup","--value")
    check(group.endswith("/"+unit) and drop.is_file(),"USER-DELEGATION")
    controllers=Path("/sys/fs/cgroup"+group,"cgroup.controllers").read_text().split()
    check({"cpu","memory","pids"}<=set(controllers),"LIVE-DELEGATION")
    pid=call("systemctl","show",unit,"-p","MainPID","--value")
    terminal(wt,'test -z "${DOCKER_HOST+x}"')
    drain_fixtures()
    call("sudo","-n","orcaos","add","docker",timeout=3600)
    terminal(wt,'''test "$DOCKER_HOST" = "unix:///run/user/$(id -u)/docker.sock"
systemctl --user is-active --quiet orcaos-docker
docker info --format '{{json .SecurityOptions}}' | grep -q name=rootless
docker compose version
''')
    diagnostic()
    drain_fixtures()
    remove_module("docker")
    terminal(wt,'test -z "${DOCKER_HOST+x}"')
    check(call("systemctl","show",unit,"-p","MainPID","--value")==pid and drop.is_file(),"MANAGER-CHANGED")
    check(not Path(f"/run/user/{uid}/docker.sock").exists() and
          not Path("/etc/orcaos/docker-env").exists() and
          json.loads(PLAN.read_text())["plan"]==initial and not (PLAN.parent/"pending").exists(),
          "DOCKER-REMOVE")
    diagnostic()
    emit("dynamic-docker",observed=True)


def modules(wt):
    script = Path(__file__).with_name("browser.cjs")
    terminal(wt, "orcaos-browser "+shlex.quote(str(script))+" headless")
    emit("browser",sandbox=True)
    terminal(wt, DOCKER, 1800)
    emit("docker", compose=True)
    call("systemctl","--user","restart","orcaos-t3")
    for _ in range(100):
        try:
            if "<html" in call("curl","-fsS","http://127.0.0.1:3773/").lower():
                break
        except RuntimeError:
            pass
        time.sleep(2)
    else:
        raise RuntimeError("T3")
    terminal(wt,"test $((17*17)) = 289")
    emit("t3",rpc=True)
    launches(wt,{"copilot":"copilot","gemini":"gemini"})


def reverse(wt):
    state=json.loads(PLAN.read_text())
    plan=state["plan"]
    for name in reversed(plan["profile"]["modules"]):
        drain_fixtures()
        remove_module(name)
        previous=state
        state=json.loads(PLAN.read_text())
        check(name not in state["plan"]["groups"],"REMOVE")
        check(rpc("status")["runtime"]["reachable"],"RPC-AFTER-REMOVE")
        if plan["profile"]["preset"] == "developer":
            terminal(wt,"test \"$(bun -e 'console.log(17*17)')\" = 289")
        if name=="browser":
            required={"libx11-6","libxext6"} & set(previous["owned"])
            check(required<=set(state["retained_shared"])<=set(state["owned"]),"BROWSER-SHARED")
            check(not shutil.which("orcaos-browser") and not Path("/etc/apparmor.d/orcaos-browser").exists(),
                  "BROWSER-LEAK")
            terminal(wt,"""orcaos desktop start
trap 'orcaos desktop stop' EXIT
orcaos desktop exec xdpyinfo >/dev/null
orcaos desktop exec xterm -version""")
            emit("desktop-after-browser",observed=True,count=len(state["retained_shared"]))
        emit("removed",tool=name.replace(":","-"))
    check(not Path("/run/user",str(os.getuid()),"docker.sock").exists(),"DOCKER-LEAK")
    check(not call("ss","-Hlnt","sport = :3773"),"T3-LEAK")
    check(not list(Path("/tmp/.X11-unix").glob("X*")), "DISPLAY-LEAK")
