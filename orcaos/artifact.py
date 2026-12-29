import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess as sp
import tarfile
import tempfile
import zipfile

from .common import ARCH, CACHE, ROOT, as_user, require, run, sha
from .packages import verify
from .profile import AGENTS


def bounded(stream, target, limit):
    written = 0
    while True:
        chunk = stream.read(min(1 << 20, limit-written+1))
        if not chunk:
            return written
        written += len(chunk)
        require(written <= limit, "ARCHIVE-BOUNDS")
        target.write(chunk)


def unpack(src, dest):
    dest.mkdir()
    total = 0

    def write(name, mode, size, stream):
        nonlocal total
        path = dest/name
        limit = min(1 << 30, (4 << 30)-total)
        require(not Path(name).is_absolute() and ".." not in Path(name).parts
                and dest.resolve() in path.resolve().parents and 0 <= size <= limit, "ARCHIVE-BOUNDS")
        path.parent.mkdir(parents=True, exist_ok=True)
        with stream, path.open("xb") as out:
            count = bounded(stream, out, size)
            require(count==size, "ARCHIVE-SHORT")
            total += count
        path.chmod(0o755 if mode & 0o111 else 0o644)

    if zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as z:
            for i in z.infolist():
                mode = i.external_attr >> 16
                require(stat.S_IFMT(mode) in (0, stat.S_IFREG, stat.S_IFDIR), "ARCHIVE-TYPE")
                if not i.is_dir():
                    write(i.filename, mode, i.file_size, z.open(i))
    else:
        with tarfile.open(src) as t:
            for i in t:
                if i.issym() and dest.name == "node" and i.name.endswith(("/bin/npm", "/bin/npx")):
                    continue
                require(i.isdir() or i.isfile(), "ARCHIVE-TYPE")
                if i.isfile():
                    write(i.name, i.mode, i.size, t.extractfile(i))


def verify_elf(user, path):
    def inspect(*args):
        if user is None:
            # The offline target has no operator, user session or instance metadata.
            return run("setpriv", "--reuid=nobody", "--regid=nogroup", "--clear-groups",
                       "--no-new-privs", "env", "-i", "PATH=/usr/bin:/bin", "LC_ALL=C", *args)
        return as_user(user, *args)

    head = inspect("readelf", "-h", "-l", "-n", path)
    require("ELF64" in head and "little endian" in head and "x86-64-v4" not in head, "ELF-ABI")
    require(("AArch64" if ARCH == "arm64" else "Advanced Micro Devices X86-64") in head,
            "ELF-ARCH")
    interp = re.search("Requesting program interpreter: ([^]]+)", head)
    if interp:
        loader = interp.group(1)
        require(loader == ("/lib/ld-linux-aarch64.so.1" if ARCH=="arm64" else "/lib64/ld-linux-x86-64.so.2"), "ELF-ABI")
        require("not found" not in inspect(loader, "--list", path), "ELF-LIBS")


def blood(user, plan, dest):
    src = plan["vendor"]
    clang = run("clang", "--version")
    require(int(re.search(r"version (\d+)", clang)[1]) >= 16, "BLOOD-CLANG")
    home = Path(pwd.getpwnam(user).pw_dir)
    install = home/".blood"
    version = src["blood"]["version"]
    require(version==src["installer"]["version"]==src["sums"]["version"], "BLOOD-LOCK")
    tool = install/"toolchains"/("v"+version)/"blood"
    if install.exists():
        require(not install.is_symlink() and tool.is_file() and
                (install/"default").resolve() == tool.parent and sha(tool) == src["blood"]["executable"],
                "BLOOD-UNMANAGED")
    else:
        staged = dest/"blood-preflight"
        unpack(CACHE/src["blood"]["sha256"], staged)
        require(sha(staged/"blood")==src["blood"]["executable"], "BLOOD-IDENTITY")
        verify_elf(user, staged/"blood")
        shutil.rmtree(staged)
        as_user(user, "/bin/sh", CACHE/src["installer"]["sha256"], "--version", version,
                "--archive", CACHE/src["blood"]["sha256"], "--checksums", CACHE/src["sums"]["sha256"])
    require((tool.parent/"std-store/sysroot.k2").is_file() and sha(tool) == src["blood"]["executable"],
            "BLOOD-IDENTITY")
    verify_elf(user, tool)
    (dest/"bin/blood").symlink_to(tool)


def stage(user, plan, dest):
    dest.mkdir()
    commands = dest/"bin"
    commands.mkdir()
    if "browser" in plan["groups"]:
        (commands/"orcaos-browser").symlink_to(ROOT/"guest/browser")
    for name, item in plan["vendor"].items():
        if name in ("sums", "installer"):
            continue
        if name == "blood":
            blood(user, plan, dest)
            continue
        src = CACHE/item["sha256"]
        target = dest/name
        if name == "grok":
            target.mkdir()
            with tarfile.open(src) as t, (target/"grok").open("xb") as out:
                info = t.getmember("package/bin/grok.br")
                require(info.isfile() and info.size <= 1<<30, "GROK-ARCHIVE")
                with tempfile.TemporaryFile(dir=target) as compressed:
                    require(bounded(t.extractfile(info),compressed,info.size)==info.size,"GROK-SHORT")
                    compressed.seek(0)
                    with sp.Popen(["timeout","180","brotli","-d","-c"], stdin=compressed, stdout=sp.PIPE) as proc:
                        try:
                            bounded(proc.stdout,out,1<<30)
                        finally:
                            proc.stdout.close()
                        require(proc.wait(timeout=190)==0,"GROK-DECODE")
            (target/"grok").chmod(0o755)
        else:
            unpack(src, target)
        exe = target/item["entry"]
        require(sha(exe) == item["executable"], "EXECUTABLE-DIGEST")
        if name not in ("orca-ide", "pnpm", "playwright"):
            verify_elf(user, exe)
        if name == "tailscale":
            daemon = exe.with_name("tailscaled")
            require(sha(daemon) == item["daemon"], "EXECUTABLE-DIGEST")
            verify_elf(user, daemon)
            # Only the managed command may select the private daemon socket.
            continue
        if name in ("chrome", "playwright") or (name == "node" and "developer" not in plan["groups"]):
            continue
        if name in AGENTS:
            (commands/name).symlink_to(ROOT/"guest/launch")
            (target/"native").symlink_to(item["entry"])
        else:
            (commands/name).symlink_to("../"+name+"/"+item["entry"])
        if name == "bun":
            (commands/"bunx").symlink_to("bun")
        if name == "node":
            for tool in ("npm", "npx"):
                (commands/tool).symlink_to("../node/"+Path(item["entry"]).parts[0]+"/lib/node_modules/npm/bin/"+tool+"-cli.js")
