"""Opt-in probes for a private, disposable management guest. Never print viewer credentials."""
import hashlib
import pty
import select
import socket
from core import *
import rfb


def diagnostic():
    if os.environ.get("SSH_CONNECTION"):
        groups=json.loads(PLAN.read_text())["plan"]["groups"]
        expected=f"unix:///run/user/{os.getuid()}/docker.sock" if "docker" in groups else None
        check(os.environ.get("DOCKER_HOST")==expected,"SSH-DOCKER-ENV")
    result=json.loads(call("orcaos","doctor","--json",timeout=600))
    check(result["healthy"] and result["checks"]["managed_sudo"]=="ok","DOCTOR")
    stable={k:result[k] for k in ("commit","arch","lock","generation","checks")}
    emit("doctor-digest",marker=hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).hexdigest())


def offer(path):
    master,slave=pty.openpty()
    try:
        sp.run(["orcaos","desktop","attach"],stdout=slave,stderr=sp.DEVNULL,check=True,timeout=420)
        output=b""
        while output.count(b"\n")<3:
            check(len(output)<4096 and select.select([master],[],[],5)[0],"ATTACH")
            output+=os.read(master,4096)
        port=re.search(rb"VNC port (592[0-2])",output)
        ticket=re.search(rb"forward ticket ([A-Za-z0-9_-]{43})",output)
        password=re.search(rb"Viewer password ([A-Za-z0-9_-]{8})",output)
        check(port and ticket and password,"OFFER")
        color=int.from_bytes(os.urandom(3),"big")
        rfb.paint(color)
        with socket.socket(socket.AF_UNIX) as link:
            link.settimeout(180)
            link.connect(path)
            link.sendall(port[1]+ticket[1]+password[1]+color.to_bytes(3,"big"))
            check(link.recv(1)==b"!","CANCELLED")
    finally:
        os.close(slave)
        os.close(master)


def viewer(wt):
    check(os.environ.get("SSH_CONNECTION"),"PRIVATE-SSH-ONLY")
    with tempfile.TemporaryDirectory(dir=os.environ["XDG_RUNTIME_DIR"]) as tmp:
        with socket.socket(socket.AF_UNIX) as listener, concurrent.futures.ThreadPoolExecutor(1) as pool:
            endpoint=tmp+"/offer"
            listener.bind(endpoint)
            listener.listen(1)
            listener.settimeout(420)
            script=("orcaos desktop start\ntrap 'orcaos desktop stop' EXIT\norcaos desktop exec python3 "+
                    shlex.quote(str(Path(__file__).resolve()))+" offer "+shlex.quote(endpoint))
            job=pool.submit(terminal,wt,script)
            link,_=listener.accept()
            with link:
                link.settimeout(30)
                message=link.recv(58,socket.MSG_WAITALL)
                check(len(message)==58,"TICKET")
                cmd=["orcaos","desktop","forward",message[:4].decode()]
                ticket=message[4:47]
                check(sp.run(cmd,input=b"0"*43+b"\n",capture_output=True,timeout=90).returncode,
                      "INVALID-TICKET")
                with sp.Popen(cmd,stdin=sp.PIPE,stdout=sp.PIPE,stderr=sp.DEVNULL,bufsize=0) as proc:
                    try:
                        rfb.verify(proc,ticket,message[47:55],int.from_bytes(message[55:],"big"))
                        emit("viewer-pixel",observed=True)
                        link.sendall(b"!")
                        job.result(timeout=90)
                        proc.wait(timeout=10)
                        check(sp.run(cmd,input=ticket+b"\n",capture_output=True,timeout=90).returncode,
                              "VIEWER-REPLAY")
                    finally:
                        if proc.poll() is None:
                            proc.terminate()
            emit("viewer-gateway",observed=True)


if __name__=="__main__":
    check((Path("/etc/orcaos/instance.json")).is_file() and os.getuid()>0 and
          Path("/opt/scenarios/guest.py").is_file() and call("systemd-detect-virt","--vm") in
          ("apple","qemu","kvm"),"QUALIFICATION-GUEST-ONLY")
    if sys.argv[1:]==["doctor"]:
        diagnostic()
    elif sys.argv[1:]==["viewer"]:
        viewer(worktree())
    elif len(sys.argv)==3 and sys.argv[1]=="offer":
        offer(sys.argv[2])
    else:
        raise SystemExit(2)
