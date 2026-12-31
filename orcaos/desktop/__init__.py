from pathlib import Path
import json
import re
import os
import secrets
import shutil
import socket
import struct
import subprocess as sp
import sys
import time
import xml.etree.ElementTree as ET
from .. import errors
from ..common import ETC, OPT, STATE, atomic, read, require, run, sha

BASE = Path("/run/user")/str(os.getuid())/"orcaos"
SOCKET = BASE/"desk"
BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
STORE = BASE/"leases.json"
REPLACED = "The desktop was replaced. Restart any apps you need and reattach your viewer."


def inventory():
    data = json.loads(run("orca-ide", "terminal", "list", "--json", timeout=60))["result"]
    require(not data["truncated"] and len(data["terminals"]) == data["totalCount"], "PARTIAL")
    return {i["handle"]: i for i in data["terminals"] if not i["orphaned"]}


def process(pid):
    proc = Path("/proc", str(pid))
    require(proc.stat().st_uid == os.getuid(), "OWNER")
    fields = (proc/"stat").read_text().rsplit(")",1)[1].split()
    return int(fields[1]), int(fields[3]), int(fields[4]), int(fields[19])


def attest_host(parent,leader):
    # Orca uses sibling scopes for daemon, terminal host and individual PTYs.
    uid=os.getuid()
    base=f"0::/user.slice/user-{uid}.slice/user@{uid}.service/"
    def scope(pid,name):
        proc=Path("/proc",str(pid))
        group=(proc/"cgroup").read_text().strip()
        match=re.fullmatch(re.escape(base+"app.slice/"+name+"-")+r"([0-9a-f-]{36})\.scope",group)
        require(match,"SERVER-SCOPE")
        return match[1].replace("-","_")
    def executable(pid,expected):
        actual=Path("/proc",str(pid),"exe")
        require(actual.stat().st_uid==0 and (actual.samefile(expected) or sha(actual)==sha(expected)),
                "SERVER-EXECUTABLE")
    daemon=process(parent)[0]
    process(daemon)
    host_scope=scope(parent,"orca-terminal-host")
    agent_scope=scope(daemon,"orca-daemon")
    server,=(OPT/"current/orca-ide").glob("orca-server-*-linux-*")
    node,=(server/"runtimes").glob("node-*/bin/node")
    executable(parent,server/"orcad/bin/orca-terminal-host")
    executable(daemon,node)
    prefix=base+"orca_ptys_orca_terminal_host_"+host_scope+".slice/orca_pty_orca_daemon_"+agent_scope
    require(re.fullmatch(re.escape(prefix)+r"_[0-9]+\.scope",(leader/"cgroup").read_text().strip()),
            "PTY-SCOPE")


def identify(pid):
    _, sid, tty, _ = process(pid)
    require(tty>0 and sid>1, "MANAGED-PTY-ONLY")
    parent, leader, device, tick = process(sid)
    require(leader==sid and device==tty, "SESSION-CHANGED")
    proc = Path("/proc", str(sid))
    require((proc/"comm").read_text().strip() in ("bash","sh","zsh","fish"),"SHELL")
    fd = proc/"fd/0"
    require(os.readlink(fd).startswith("/dev/pts/") and fd.stat().st_rdev==tty, "WRONG-PTY")
    instance = read(ETC/"instance.json")["instance"]
    attest_host(parent,proc)
    keys = (b"ORCA_TERMINAL_HANDLE",b"ORCA_WORKTREE_ID",b"ORCA_TAB_ID",b"ORCA_INSTANCE_ID")
    env = {k:v.decode() for k,sep,v in (row.partition(b"=") for row in
           (proc/"environ").read_bytes().split(b"\0")) if sep and k in keys}
    handle = env[b"ORCA_TERMINAL_HANDLE"]
    caller = Path("/proc",str(pid),"environ").read_bytes().split(b"\0")
    require(all(v==b"ORCA_TERMINAL_HANDLE="+handle.encode() for v in caller
                if v.startswith(b"ORCA_TERMINAL_HANDLE=")), "HANDLE-MISMATCH")
    item = inventory()[handle]
    require(item["executionHostId"]=="local" and item["worktreeId"]==env[b"ORCA_WORKTREE_ID"] and
            item["tabId"]==env[b"ORCA_TAB_ID"] and env[b"ORCA_INSTANCE_ID"]==instance,"IDENTITY")
    require(item["connected"] and item["writable"] and process(sid)==(parent,sid,tty,tick)
            and process(pid)[1:3]==(sid,tty), "DETACHED")
    return dict(handle=handle, generation=item["incarnationId"], worktree=item["worktreeId"],
                instance=instance, sid=sid, tty=tty, tick=tick)


def env(lease):
    d = BASE/lease["id"]
    return dict(DISPLAY=":"+str(lease["number"]), XAUTHORITY=str(d/"auth"),
                DBUS_SESSION_BUS_ADDRESS="unix:path="+str(d/"bus"), XDG_CACHE_HOME=str(d/"cache"),
                TMPDIR=str(d/"tmp"), ORCAOS_DESKTOP_DIR=str(d))


def unit(lease):
    return "orcaosdesk"+lease["id"]


def desktop_up(lease):
    try:
        display = dict(os.environ, **env(lease))
        return "window id #" in run("xprop","-root","_NET_SUPPORTING_WM_CHECK",env=display,
                                    timeout=3,stderr=sp.DEVNULL)
    except sp.SubprocessError:
        return False


def xfiles(number):
    require(number in (20,21,22),"DISPLAY-NUMBER")
    return [Path(f"/tmp/.X11-unix/X{number}"),Path(f"/tmp/.X{number}-lock")]


def fingerprint(path):
    st=path.lstat()
    require(st.st_uid==os.getuid() and not path.is_symlink(),"X11-OWNER")
    return [st.st_dev,st.st_ino,st.st_ctime_ns]


def start(lease):
    d = BASE/lease["id"]
    d.mkdir(mode=0o700,exist_ok=True)
    for folder in ("tmp","cache","browser"):
        (d/folder).mkdir(exist_ok=True,mode=0o700)
    atomic(d/"owned",BOOT,0o600)
    atomic(d/"input-target",secrets.token_hex(12),0o600)
    for name in ("auth","rfb","viewer","ticket","bus"):
        (d/name).unlink(missing_ok=True)
    params = env(lease)
    run("xauth","-f",d/"auth", input=f'add {params["DISPLAY"]} . {secrets.token_hex(16)}\n')
    password = secrets.token_urlsafe(6)
    atomic(d/"viewer",password,0o600)
    with (d/"rfb").open("wb") as file:
        sp.run(["tigervncpasswd","-f"],input=(password+"\n").encode(),stdout=file,check=True)
    name = unit(lease)
    sp.run(["systemctl","--user","reset-failed",name+".service",name+".slice"],capture_output=True,timeout=30)
    run("systemd-run","--user","--collect","--unit="+name,"--slice="+name+".slice",
        "-p","MemoryMax=1536M","-p","MemorySwapMax=256M","-p","TasksMax=256",
        "-p","KillMode=control-group","-p","UMask=0077",
        *["--setenv="+k+"="+v for k,v in params.items()], "/usr/local/bin/orcaos","desktop","display")
    run("systemctl", "--user", "set-property","--runtime",name+".slice",
        "MemoryMax=1536M","MemorySwapMax=256M","TasksMax=256")
    for _ in range(480):
        if desktop_up(lease):
            lease["xfiles"]=[fingerprint(p) for p in xfiles(lease["number"])]
            atomic(d/"display",dict(number=lease["number"],xfiles=lease["xfiles"]),0o600)
            return
        time.sleep(.25)
    raise RuntimeError("DISPLAY-UNHEALTHY")


def openbox_env(directory, defaults=Path("/etc/xdg/openbox/rc.xml")):
    """Provide a fallback below the user's own Openbox settings."""
    try:
        tree = ET.parse(defaults)
    except (OSError, ET.ParseError):
        return None
    keyboard = tree.find("{*}keyboard")
    if keyboard is None:
        return None
    rebind = keyboard.find("{*}rebindOnMappingNotify")
    if rebind is None:
        rebind = ET.SubElement(keyboard,keyboard.tag.replace("keyboard","rebindOnMappingNotify"))
    rebind.text = "no"
    for binding in keyboard.findall("{*}keybind"):
        if binding.get("key") not in ("Print","A-Print","W-e"):
            continue
        command = binding.findtext("{*}action/{*}command","").split()
        if command and command[0] in ("scrot","kfmclient") and not shutil.which(command[0]):
            keyboard.remove(binding)
    if keyboard.tag.startswith("{"):
        ET.register_namespace("",keyboard.tag[1:].split("}")[0])
    config = directory/"openbox"
    config.mkdir(exist_ok=True,mode=0o700)
    tree.write(config/"rc.xml",encoding="utf-8")
    return dict(os.environ,XDG_CONFIG_DIRS=str(directory)+":"+(os.getenv("XDG_CONFIG_DIRS") or "/etc/xdg"))


def display():
    d = Path(os.environ["ORCAOS_DESKTOP_DIR"])
    number = os.environ["DISPLAY"]
    procs = []
    try:
        procs.append(sp.Popen(["Xtigervnc",number,"-geometry","1440x900","-depth","24",
            "-localhost","yes","-nolisten","tcp","-auth",d/"auth","-SecurityTypes","VncAuth",
            "-PasswordFile",d/"rfb","-AcceptCutText=0","-SendCutText=0","-AlwaysShared=0",
            "-AcceptSetDesktopSize=0"]))
        for _ in range(900):
            if sp.run(["xdpyinfo"],capture_output=True).returncode == 0:
                break
            time.sleep(.1)
        else:
            raise RuntimeError("X11")
        procs.append(sp.Popen(["dbus-daemon","--session","--nofork","--address="+os.environ["DBUS_SESSION_BUS_ADDRESS"]]))
        procs.append(sp.Popen(["openbox","--sm-disable"],env=openbox_env(d)))
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()


def stop(lease, clean=True):
    require(re.fullmatch("[0-9a-f]{24}",lease["id"]),"LEASE-ID")
    (BASE/lease["id"]/"ticket").unlink(missing_ok=True)
    (BASE/lease["id"]/"input-target").unlink(missing_ok=True)
    name = unit(lease)
    for suffix in (".service", ".slice"):
        sp.run(["systemctl","--user","stop",name+suffix],capture_output=True,timeout=30)
        status = run("systemctl","--user","show",name+suffix,"-p","ActiveState","--value")
        require(status in ("inactive","failed"),"DISPLAY-CLEANUP")
    receipt=BASE/lease["id"]/"display"
    if receipt.is_file():
        saved=read(receipt)
        for path,identity in zip(xfiles(saved["number"]),saved["xfiles"]):
            if os.path.lexists(path):
                require(fingerprint(path)==identity,"X11-REPLACED")
                path.unlink()
        receipt.unlink()
    if clean and (BASE/lease["id"]).is_dir():
        shutil.rmtree(BASE/lease["id"])


def recover(leases):
    known = {lease["id"] for lease in leases.values()}
    names = run("systemctl","--user","list-units","--all","--plain","--no-legend",
                "orcaosdesk*.service","orcaosdesk*.slice")
    found = set(re.findall(r"^orcaosdesk([0-9a-f]{24})\.(?:service|slice)\s",names,re.M))
    owned={d.name for d in BASE.iterdir() if re.fullmatch("[0-9a-f]{24}",d.name) and
           not d.is_symlink() and (d/"owned").is_file() and (d/"owned").read_text()==BOOT}
    for ident in (found|owned)-known:
        if ident in owned:
            stop(dict(id=ident))
        else:
            print("Unknown desktop service. Allocation blocked.",file=sys.stderr)
            raise ValueError("UNOWNED-SERVICE")
    for lease in list(leases.values()):
        if lease["boot"]!=BOOT:
            stop(lease)
            del leases[lease["handle"]]


def observe(leases, grace):
    try:
        terms = inventory()
    except Exception:
        for lease in leases.values():
            lease["missing"]=0
        return
    for key, lease in list(leases.items()):
        try:
            item = terms.get(key)
            if (item and item["incarnationId"] == lease["generation"] and item["connected"]
                    and item["worktreeId"]==lease["worktree"]):
                lease.update(missing=0, detached=0)
                if not desktop_up(lease):
                    stop(lease,False)
                    start(lease)
                    lease["restarts"]=lease.get("restarts",0)+1
                    lease["replaced"]=True
            else:
                lease["missing"] += 1
                if lease["missing"] >= 2:
                    lease["detached"] = lease["detached"] or time.monotonic()
                    if time.monotonic()-lease["detached"] >= grace:
                        stop(lease)
                        del leases[key]
        except (OSError,sp.SubprocessError,RuntimeError,ValueError,KeyError):
            try:
                stop(lease)
                del leases[key]
            except (OSError,sp.SubprocessError,ValueError):
                lease["cleanup_failed"]=True


def allocate(leases,owner):
    waiting = [v for v in leases.values() if v["detached"] and v["missing"]>=2]
    if len(leases)>=3 and waiting:
        expired = min(waiting,key=lambda v:v["detached"])
        stop(expired)
        del leases[expired["handle"]]
        atomic(STORE,leases,0o600)
    mem = Path("/proc/meminfo").read_text()
    available = int(mem.split("MemAvailable:")[1].split()[0])
    total = int(mem.split("MemTotal:")[1].split()[0])
    require(available>3*1024*1024 and len(leases)<3 and total>(len(leases)+1)*1536*1024+2048*1024,
            "DISPLAY-CAPACITY")
    taken = {v["number"] for v in leases.values()}
    slots = [i for i in range(20,23) if i not in taken and
             not os.path.lexists(f"/tmp/.X11-unix/X{i}") and not os.path.lexists(f"/tmp/.X{i}-lock")]
    require(slots,"DISPLAY-SOCKETS")
    key = owner["handle"]
    lease = dict(owner,id=secrets.token_hex(12),number=slots[0],missing=0,detached=0,boot=BOOT)
    leases[key] = lease
    atomic(STORE,leases,0o600)
    try:
        start(lease)
    except Exception:
        stop(lease)
        del leases[key]
        atomic(STORE,leases,0o600)
        raise


def serve():
    os.umask(0o077)
    grace=int(os.environ.get("ORCAOS_DESKTOP_GRACE","1800"))
    require(5<=grace<=86400, "GRACE")
    leases = read(STORE) if STORE.exists() else {}
    recover(leases)
    SOCKET.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(SOCKET))
        SOCKET.chmod(0o600)
        server.listen(8)
        server.settimeout(1)
        next_poll = 0
        while True:
            if time.monotonic() >= next_poll:
                next_poll = time.monotonic()+15
                observe(leases,grace)
                atomic(STORE,leases,0o600)
            try:
                peer, _ = server.accept()
            except socket.timeout:
                continue
            with peer:
                peer.settimeout(10)
                try:
                    pid, uid, _ = struct.unpack("3i",peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                    require(uid==os.getuid(),"PEER")
                    owner = identify(pid)
                    key = owner["handle"]
                    action = peer.recv(64).decode()
                    require(action in ("start","exec","stop","attach","screenshot","input"), "ACTION")
                    if key not in leases:
                        require(action=="start","NO-LEASE")
                        allocate(leases,owner)
                    lease = leases[key]
                    require(all(lease[k]==v for k,v in owner.items()),"OWNER")
                    require(not lease.get("cleanup_failed") or action=="stop","UNHEALTHY")
                    if action == "stop":
                        stop(lease)
                        del leases[key]
                    elif action=="attach":
                        atomic(BASE/lease["id"]/"ticket",secrets.token_urlsafe(32),0o600)
                    atomic(STORE,leases,0o600)
                    peer.sendall(json.dumps(lease).encode())
                    lease.pop("replaced",None)
                except Exception as exc:
                    try:
                        code = str(exc) if type(exc) is ValueError and re.fullmatch(
                            "[A-Z0-9-]{1,48}",str(exc)) else type(exc).__name__
                        peer.sendall(json.dumps({"error":code}).encode())
                    except OSError:
                        pass


def request(action):
    run("systemctl","--user","start","orcaos-desktop.service")
    deadline = time.monotonic()+45
    while True:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(360)
            try:
                client.connect(str(SOCKET))
            except (ConnectionRefusedError, FileNotFoundError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.25)
                continue
            client.sendall(action.encode())
            lease = json.loads(client.recv(4096))
            break
    require("error" not in lease,lease.get("error","BROKER"))
    return lease


def display_command(lease, action, argv):
    if action=="screenshot":
        require(len(argv)==1,"OUTPUT-PATH")
        argv=["import","-window","root",str(Path(argv[0]).absolute())]
    require(argv,"COMMAND")
    return ["systemd-run","--user","--quiet","--scope",
            "--slice="+unit(lease)+".slice","--","/usr/bin/env",
            *[k+"="+v for k,v in env(lease).items()], *argv]


def require_desktop():
    require("desktop" in read(STATE/"state.json")["plan"]["groups"], "ENABLE-DESKTOP")


# Actions that take no arguments of their own.
PLAIN = ("start","stop","attach","mcp","broker","display")
USAGE = ("Use orcaos desktop start, stop, attach, exec COMMAND, screenshot FILE or one of the "
         "desktop controls such as windows.")


def main(args):
    try:
        return dispatch(args)
    except ValueError as error:
        sys.exit(errors.text(error))


def dispatch(args):
    from . import controls
    require(args and args[0] in (*PLAIN,"forward","exec","screenshot",*controls.TOOLS), USAGE)
    action, *argv = args
    require(action not in PLAIN or not argv, f"orcaos desktop {action} takes no arguments.")
    require(action!="forward" or len(argv)==1, "Use orcaos desktop forward PORT.")
    require_desktop()
    if action=="mcp":
        from .adapter import mcp
        return mcp()
    if action=="forward":
        from .adapter import forward
        return forward(int(argv[0]))
    if action=="broker":
        return serve()
    if action=="display":
        return display()
    if action in controls.TOOLS:
        try:
            values = controls.arguments(action,argv,cli=True)
            lease = request("input")
            if lease.get("replaced"):
                print(REPLACED,file=sys.stderr)
            print(controls.perform(lease,action,values))
        except ValueError as error:
            sys.exit(errors.text(error))
        except (OSError,sp.SubprocessError):
            sys.exit("Desktop input failed. Check orcaos desktop windows before retrying.")
        return
    if action=="attach":
        require(sys.stdout.isatty(),"PRIVATE-TTY")
    lease = request(action)
    if lease.get("replaced") and action!="stop":
        print(REPLACED,file=sys.stderr)
    if action=="attach":
        print("Guest loopback VNC port",5900+lease["number"])
        print("Private forward ticket", (BASE/lease["id"]/"ticket").read_text())
        print("Viewer password", (BASE/lease["id"]/"viewer").read_text())
    elif action=="start":
        print(env(lease)["DISPLAY"])
    elif action in ("exec","screenshot"):
        os.execvp("systemd-run",display_command(lease,action,argv))
