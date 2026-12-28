import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess as sp
import sys
import termios
import time
import tty

from orcaos.profile import validate
from orcaos.common import ROOT, atomic, read, require, sha
from . import qemu
from .payload import seed
from .keys import create_identity, read_public
from .tunnel import pin_host, ssh
from .launch import check_container_network, guest_size

BASE = Path(os.environ.get("ORCAOS_HOME", Path.home()/".local/state/orcaos")).absolute()
DARWIN = platform.system() == "Darwin"


def private(path):
    require(path.is_dir() and not path.is_symlink() and path.stat().st_uid == os.getuid()
            and path.stat().st_mode & 0o077 == 0, "PRIVATE-SCRATCH-REQUIRED")
    return path


def regular(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1, "REGULAR-FILE-REQUIRED")
    return path


def clone(src, dest):
    require(not dest.exists() and not dest.is_symlink(), "DESTINATION-EXISTS")
    sp.run(["cp", "-c" if DARWIN else "--reflink=auto", regular(src), dest], check=True)
    dest.chmod(0o600)


def copy_stopped(vm, cfg, dest, snapshot):
    require(cfg["drives"]==["disk.raw"] and bool(cfg.get("checkpoint"))!=snapshot,
            "DETACH-SEED-AND-VERIFY-CHECKPOINT")
    dest.mkdir(mode=0o700)
    try:
        for name in ("disk.raw", "efi", "identity.pub", "known"):
            clone(vm/name, dest/name)
        result = dict(cfg,checkpoint=snapshot)
        atomic(dest/"config", result, 0o600)
        return result
    except BaseException:
        shutil.rmtree(dest)
        raise


def location(name):
    require(re.fullmatch("[a-z][a-z0-9-]{0,40}", name), "INVALID-VM-ID")
    return BASE/name


def create(args, vm):
    profile = read(ROOT/"profiles"/(args.profile+".json") if args.profile in ("minimal","developer")
                   else Path(args.profile))
    validate(profile)
    backend = args.backend or ("vz" if DARWIN and args.arch == "arm64" else "qemu")
    require(backend != "vz" or (DARWIN and args.arch == "arm64"), "VZ-ARM64-ONLY")
    if backend == "qemu" and args.ssh is None:
        args.ssh = 2222
    require(args.ssh is None or (backend == "qemu" and 1024 <= args.ssh <= 65535), "SSH-PORT")
    require(args.cpu in (("max", "Nehalem", "qemu64") if args.arch == "amd64" else ("max", "cortex-a72")), "CPU")
    minimal = profile["preset"] == "minimal"
    cores, ram = guest_size(profile)
    cfg = dict(arch=args.arch, backend=backend, cores=cores, ram=ram,
               network=profile["network"], mac="02:"+secrets.token_bytes(5).hex(":"),
               cpu=args.cpu, ssh=args.ssh, drives=["disk.raw", "seed.iso", "inputs.iso"])
    images = Path(os.environ.get("ORCAOS_IMAGES", BASE/"images"))
    image = images/(args.arch+".raw")
    require(sha(regular(image)) == (image.with_suffix(".sha256")).read_text().strip(), "BASE-DIGEST")
    vm.mkdir(mode=0o700)
    try:
        clone(image, vm/"disk.raw")
        os.truncate(vm/"disk.raw", (32 if minimal else 64)<<30)
        inputs = images/(args.arch+".iso")
        require(sha(regular(inputs)) == (images/(args.arch+".iso.sha256")).read_text().strip(),"INPUT-DIGEST")
        clone(inputs, vm/"inputs.iso")
        public = getattr(args, "public_key", None)
        create_identity(vm, read_public(public) if public else None)
        cfg.update(user=args.user)
        fixture=regular(images/"qualification-pnpm.tgz") if getattr(args,"qualification_update",False) else None
        info = seed(vm, args.arch, profile, args.user, backend, getattr(args,"test",False), fixture, mac=cfg["mac"])
        cfg.update(instance=info["instance"], manifest=info["manifest"], public=info["public"])
        atomic(vm/"config", cfg, 0o600)
    except BaseException:
        shutil.rmtree(vm)
        raise


def command(vm, cfg):
    require(cfg.get("network") == "nat", "NEW-CONNECTED-VM-REQUIRED")
    if "instance" in cfg or "mac" in cfg:
        require(re.fullmatch(r"02(:[0-9a-f]{2}){5}", cfg.get("mac","")), "UPLINK-MAC")
    port = cfg.get("ssh")
    require(port is None or (cfg["backend"]=="qemu" and type(port) is int and 1024 <= port <= 65535),
            "SSH-PORT")
    for name in cfg["drives"]:
        require(name in ("disk.raw","seed.iso","inputs.iso","optical.iso","usb.iso","other.raw","other.iso"),
                "UNEXPECTED-DISK")
        regular(vm/name)
    if (vm/"efi").is_symlink() or (vm/"efi").exists():
        regular(vm/"efi")
    if cfg["backend"] == "vz":
        return [regular(BASE/"boot"), str(cfg["cores"]), str(cfg["ram"]), cfg["mac"], *cfg["drives"]]
    return qemu.command(vm, cfg)


def poweroff(vm, cfg, proc):
    if proc.poll() is None:
        if cfg["backend"] == "vz":
            proc.send_signal(signal.SIGUSR1)
        else:
            qemu.stop(vm)


def serve(vm, cfg):
    check_container_network()
    endpoint = vm/"console"
    endpoint.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(endpoint))
        server.listen(1)
        proc = sp.Popen(command(vm, cfg), cwd=vm, stdin=sp.PIPE, stdout=sp.PIPE, start_new_session=True)
        client = None
        tail = b""
        try:
            while proc.poll() is None:
                for source in select.select([server, proc.stdout]+([client] if client else []), [], [], 1)[0]:
                    if source == server:
                        peer, _ = server.accept()
                        peer.settimeout(2)
                        action = peer.recv(1)
                        if action == b"S":
                            poweroff(vm, cfg, proc)
                        elif action == b"A" and client is None:
                            client = peer
                            continue
                        elif action == b"?":
                            peer.sendall(b"running")
                        peer.close()
                    elif source == proc.stdout:
                        data = os.read(source.fileno(), 8192)
                        tail = (tail+data)[-16384:]
                        while b"\n" in tail:
                            line, tail = tail.split(b"\n", 1)
                            marker = b"ORCAOS SSH "+cfg["user"].encode()+b" "
                            if line.startswith(marker):
                                pin_host(vm, cfg["instance"], line[len(marker):].decode().strip())
                                print(f"Private shell: bin/orcaos-vm ssh {vm.name}", flush=True)
                            elif line.startswith((b"ORCAOS READY", b"ORCAOS INTERNET UNAVAILABLE")):
                                print(line.decode().strip(), flush=True)
                        if client:
                            try:
                                client.sendall(data)
                            except OSError:
                                client.close()
                                client = None
                    elif source == client:
                        data = source.recv(4096)
                        if not data:
                            client.close()
                            client = None
                        else:
                            proc.stdin.write(data)
                            proc.stdin.flush()
            return proc.returncode
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(15)
                except sp.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            endpoint.unlink(missing_ok=True)


def console(vm, op):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(str(vm/"console"))
        conn.sendall(op)
        if op == b"?":
            print(conn.recv(20).decode())
        if op != b"A":
            return
        old = termios.tcgetattr(0)
        tty.setraw(0)
        try:
            conn.sendall(b"\r")
            while True:
                for source in select.select([0, conn], [], [])[0]:
                    buf = os.read(0, 4096) if source == 0 else conn.recv(8192)
                    if not buf or (source == 0 and b"\x1d" in buf):
                        return
                    if source == 0:
                        conn.sendall(buf)
                    else:
                        os.write(1, buf)
        finally:
            termios.tcsetattr(0, termios.TCSADRAIN, old)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices="create start stop status attach ssh snapshot restore destroy detach-seed".split())
    parser.add_argument("id", nargs="?", default=None)
    parser.add_argument("--arch", choices=("arm64","amd64"), default="arm64" if DARWIN else "amd64")
    parser.add_argument("--backend", choices=("vz","qemu"))
    parser.add_argument("--profile", default="developer")
    parser.add_argument("--user", default="orca")
    parser.add_argument("--cpu", default="max")
    parser.add_argument("--ssh", type=int)
    parser.add_argument("--management", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--public-key", type=Path, help="Trusted Ed25519 public key for create")
    parser.add_argument("--identity", type=Path, help="External private key for SSH or a tunnel")
    parser.add_argument("--qualification",dest="test",action="store_true",
                        help="include functional probes in a new disposable guest")
    parser.add_argument("--tunnel", action="store_true")
    parser.add_argument("--client-version")
    parser.add_argument("--host-key")
    parser.add_argument("--fingerprint")
    parser.add_argument("--viewer", type=int, choices=range(5920,5923))
    parser.add_argument("--pair", action="store_true")
    parser.add_argument("--to")
    args = parser.parse_args()
    require(not args.test or args.action=="create","QUALIFICATION-CREATE-ONLY")
    require(not args.public_key or args.action=="create", "PUBLIC-KEY-CREATE-ONLY")
    BASE.mkdir(parents=True, mode=0o700, exist_ok=True)
    private(BASE)
    if args.action == "create":
        import uuid
        name = args.id or "vm-"+uuid.uuid4().hex[:12]
        create(args, location(name))
        print(name)
        return
    require(args.id, "VM-ID-REQUIRED")
    vm = private(location(args.id))
    cfg = read(regular(vm/"config"))
    if args.action in ("snapshot", "restore"):
        require(cfg.get("network") == "nat", "NEW-CONNECTED-VM-REQUIRED")
    if args.action == "ssh":
        require(not cfg.get("checkpoint"), "RESTORE-TO-FRESH-ID")
        opts = ssh(vm, cfg, key=args.identity)
        os.execvp("ssh", [*opts, cfg["user"]+"@127.0.0.1"])
    if args.action == "attach" and args.tunnel:
        from .tunnel import tunnel
        return tunnel(vm, cfg, args)
    if args.action in ("status", "stop", "attach"):
        try:
            return console(vm, {"status": b"?", "stop": b"S", "attach": b"A"}[args.action])
        except (FileNotFoundError, ConnectionRefusedError):
            if args.action != "status":
                raise
            print("stopped")
            return
    with (vm/"exclusive").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "start":
            require(not cfg.get("checkpoint"), "RESTORE-TO-FRESH-ID")
            require(cfg.get("public") and cfg["public"] == read_public(vm/"identity.pub"),
                    "Restore the matching SSH public key or use the original checkout for a legacy VM")
            sys.exit(serve(vm, cfg))
        elif args.action == "destroy":
            shutil.rmtree(vm)
        elif args.action == "detach-seed":
            cfg["drives"] = ["disk.raw"]
            atomic(vm/"config", cfg, 0o600)
        else:
            require(args.to and cfg["drives"] == ["disk.raw"], "DETACH-SEED-AND-SPECIFY-TO")
            copy_stopped(vm, cfg, location(args.to), args.action == "snapshot")
