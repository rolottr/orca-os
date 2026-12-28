import os
from pathlib import Path
import re
import select
import shlex
import socket
import subprocess as sp
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orcaos.common import ROOT, atomic, require, read, run
from vm.keys import identity, public_key


def proxy(path):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(path))
        sources = [sock,0]
        while sources:
            for src in select.select(sources, [], [])[0]:
                data = sock.recv(65536) if src == sock else os.read(0, 65536)
                if not data:
                    sources.remove(src)
                    if src==0:
                        sock.shutdown(socket.SHUT_WR)
                    else:
                        sys.stdout.buffer.close()
                        return
                elif src == sock:
                    sys.stdout.buffer.write(data)
                    sys.stdout.buffer.flush()
                else:
                    sock.sendall(data)


def viewer(opts, dest, port):
    import getpass
    ticket=getpass.getpass("Private forward ticket > ")
    require(re.fullmatch(r"[a-zA-Z0-9_-]{43}",ticket),"TICKET")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",port))
        proc=sp.Popen([*opts,"-T",dest,"/usr/local/bin/orcaos desktop forward "+str(port)],
                      stdin=sp.PIPE,stdout=sp.PIPE,bufsize=0)
        try:
            proc.stdin.write((ticket+"\n").encode())
            require(select.select([proc.stdout],[],[],120)[0] and proc.stdout.readline(16)==b"READY\n",
                    "VIEWER-REFUSED")
            listener.listen(1)
            listener.settimeout(.5)
            print("Viewer ready on loopback",port,flush=True)
            while proc.poll() is None:
                try:
                    client,_=listener.accept()
                    break
                except socket.timeout:
                    pass
            else:
                return
            listener.close()
            with client:
                while proc.poll() is None:
                    for src in select.select([client,proc.stdout],[],[],1)[0]:
                        data=client.recv(65536) if src==client else os.read(proc.stdout.fileno(),65536)
                        if not data:
                            return
                        if src==client:
                            view=memoryview(data)
                            while view:
                                view=view[proc.stdin.write(view):]
                        else:
                            client.sendall(data)
        finally:
            proc.stdin.close()
            if proc.poll() is None:
                proc.terminate()
            proc.wait(15)


def pin_host(vm, alias, key):
    known = vm/"known"
    entry = alias+" "+public_key(key)+"\n"
    if os.path.lexists(known):
        require(not known.is_symlink() and known.is_file() and known.read_text() == entry,
                "Guest SSH host key changed. Verify the original VM and its backup.")
    else:
        atomic(known, entry, 0o600)


def ssh(vm, cfg, *, proxy_command=None, key=None):
    if cfg["backend"] == "vz":
        proxy_command = [sys.executable, "-I", str(Path(__file__).resolve()), str(vm/"ssh.sock")]
    transport = []
    if proxy_command:
        transport = ["-o", "ProxyCommand="+shlex.join(proxy_command).replace("%", "%%")]
    require((vm/"known").is_file() and not (vm/"known").is_symlink(), "Wait for the guest SSH host key")
    known = str(vm/"known").replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return ["ssh", "-F", "/dev/null", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
            "-o", "PreferredAuthentications=publickey", "-o", "ConnectTimeout=60",
            "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "BatchMode=yes",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", f'UserKnownHostsFile="{known}"',
            "-o", "HostKeyAlias="+cfg["instance"], "-o", "HostKeyAlgorithms=ssh-ed25519",
            "-o", "StrictHostKeyChecking=yes", "-o", "ExitOnForwardFailure=yes",
            "-i", str(key or identity(vm)), "-p", str(cfg.get("ssh") or 22), *transport]


def tunnel(vm, cfg, args):
    require(re.fullmatch(r"SHA256:[a-zA-Z0-9+/]{43}", args.fingerprint or ""), "VERIFY-HOST-KEY")
    key = public_key(args.host_key or "")
    require(run("ssh-keygen", "-lf", "-", input=key+"\n").split()[1] == args.fingerprint, "WRONG-HOST")
    pin_host(vm, cfg["instance"], key)
    opts = ssh(vm, cfg, key=args.identity)
    import shutil
    client=shutil.which("orca-ide") or (shutil.which("orca") if sys.platform=="darwin" else None)
    require(client is not None, "LOCAL-CLIENT-REQUIRED")
    pin=read(ROOT/"locks"/cfg["arch"]/"vendor.json")["orca-ide"]["version"]
    def matches(output):
        return re.search(r"(?<![0-9.])"+re.escape(pin)+r"(?![0-9.-])",output)
    require(matches(run(client,"--version")) and args.client_version in (None,pin),"CLIENT-SKEW")
    dest = cfg["user"]+"@127.0.0.1"
    result = run(*opts, dest, "orca-ide --version")
    require(matches(result), "SERVER-SKEW")
    if args.viewer:
        require(not args.pair, "SEPARATE-VIEWER-FORWARD")
        return viewer(opts,dest,args.viewer)
    cmd = ["-N"] if not args.pair else []
    remote = [] if not args.pair else [". /etc/profile.d/orcaos.sh && orca-ide pair --address 127.0.0.1 && exec sleep infinity"]
    require(not args.pair or sys.stdout.isatty(), "PRIVATE-TTY-REQUIRED")
    sp.run([*opts, "-L", "127.0.0.1:6768:127.0.0.1:6768", *cmd, dest, *remote], check=True)


if __name__ == "__main__":
    proxy(Path(sys.argv[1]))
