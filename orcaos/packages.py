import os
from pathlib import Path
import re
import time
import subprocess as sp

from .common import ARCH, CACHE, ROOT, STATE, atomic, read, require, run, sha


def verify(path, digest, size):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size == int(size)
            and sha(path) == digest, "ARTIFACT-DIGEST")


def hashes(arch):
    locks = ROOT/"locks"/arch
    result = {v[2]: int(v[3]) for v in read(locks/"apt.json").values()}
    result.update({v["sha256"]: v["size"] for v in read(locks/"vendor.json").values()})
    return result


def copy_cache(source, target, arch):
    import shutil
    target.mkdir(parents=True)
    for digest, size in hashes(arch).items():
        src = source/digest
        require(not src.is_symlink() and src.is_file() and src.stat().st_size == size, "ARTIFACT-DIGEST")
        shutil.copyfile(src, target/digest)
        verify(target/digest, digest, size)


def index():
    apt = read(ROOT/"locks"/ARCH/"apt.json")
    repo = STATE/"repo"
    repo.mkdir(exist_ok=True)
    records = []
    for name, (version, _, digest, size) in apt.items():
        path = CACHE/digest
        verify(path, digest, size)
        deb = repo/(digest+".deb")
        if not deb.exists():
            os.link(path, deb)
        require(deb.samefile(path), "APT-PATH")
        control = run("dpkg-deb", "-f", deb)
        require("Package: "+name in control.splitlines() and "Version: "+version in control.splitlines(),
                "APT-METADATA")
        records.append(f"{control}\nFilename: ./{deb.name}\nSize: {size}\nSHA256: {digest}\n\n")
    atomic(repo/"Packages", "".join(records))
    atomic(repo/"offline.list", f"deb [trusted=yes] file:{repo} ./\n")
    return repo


def shared_packages(candidates):
    """Keep installed dependencies, including alternatives and virtual providers."""
    if not candidates:
        return set()
    def names(field):
        return set(re.findall(r"(?:^|[,|])\s*([a-z0-9][a-z0-9+.-]*)",field))

    fields=r"${db:Status-Status}\t${Pre-Depends}, ${Depends}\t${Provides}\t${Package}\n"
    required=set()
    providers={}
    dependencies={}
    for row in run("dpkg-query","-W","-f="+fields).splitlines():
        status,deps,aliases,name=row.split("\t")
        if status!="installed":
            continue
        if name in candidates:
            providers.setdefault(name,set()).update({name}|names(aliases))
            dependencies.setdefault(name,set()).update(names(deps))
        else:
            required.update(names(deps))
    # A retained library can itself require another removal candidate.
    retained=set()
    while True:
        keep={n for n in providers if providers[n] & required}-retained
        if not keep:
            return retained
        for name in keep:
            required.update(dependencies[name])
        retained.update(keep)


def apt_preflight(plan, remove=()):
    """Prepare the private offline index and validate APT's complete proposal."""
    installed = set(run("dpkg-query", "-W", "-f=${db:Status-Abbrev} ${Package}\\n").splitlines())
    repo = index()
    lists = repo/"lists"
    lists.mkdir(exist_ok=True)
    archives = repo/"archives"
    archives.mkdir(exist_ok=True)
    cmd = ["apt-get", "-o", "Dir::Cache::archives="+str(archives),
           "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=",
           "-o", "Dir::Etc::sourcelist="+str(repo/"offline.list"),
           "-o", "Dir::Etc::sourceparts=-", "-o", "Dir::State::lists="+str(lists),
           "-o", "DPkg::Lock::Timeout=60", "-o", "Dpkg::Use-Pty=0", "--no-install-recommends"]
    # Refresh only this generated file repository. System update hooks and
    # package caches do not belong to an offline simulation.
    config = repo/"preflight.conf"
    atomic(config, "".join("#clear APT::Update::"+hook+";\n" for hook in
                           ("Pre-Invoke","Post-Invoke","Post-Invoke-Success")))
    run(*cmd, "-c", config, "update")
    args = ["install", *[n+"="+v for n,v in plan["packages"].items()], *[n+"-" for n in remove]]
    try:
        sim = run(*cmd, "-s", *args)
    except sp.CalledProcessError as error:
        raise ValueError("APT-SIMULATION") from error
    apt = read(ROOT/"locks"/ARCH/"apt.json")
    changes = {}
    for line in sim.splitlines():
        if not line.startswith(("Remv ", "Inst ")):
            continue
        name, sep, arch = line.split()[1].partition(":")
        require(not sep or arch==ARCH, "PACKAGE-ARCH")
        if line.startswith("Remv "):
            require(name in remove, "APT-REMOVAL")
        else:
            version = line.split("(", 1)[1].split()[0]
            require(name in apt and apt[name][0] == version, "APT-UNLOCKED")
            changes[name] = version
    return cmd, args, changes, [n for n in changes if "ii  "+n not in installed]


def apt_apply(plan, prepared, *, in_target=False):
    cmd, args, changes, added = prepared
    if "docker" in plan["groups"]:
        for unit in ["docker.service", "docker.socket", "containerd.service"]:
            run("systemctl", *(["--root=/"] if in_target else []), "mask", unit)
    run(*cmd, "-y", *args, timeout=1800, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive",
                                                  NEEDRESTART_MODE="l"))
    if not in_target:
        # Ubuntu triggers PID 1 re-exec asynchronously. Wait for its manager bus.
        for _ in range(120):
            try:
                if run("systemctl", "show", "-p", "Version", "--value",
                       timeout=5, stderr=sp.DEVNULL):
                    break
            except sp.SubprocessError:
                pass
            time.sleep(.5)
        else:
            raise ValueError("SYSTEM-MANAGER-UNAVAILABLE")
    run(*cmd, "check")
    require(not run("dpkg", "--audit"), "DPKG-AUDIT")
    return changes, added
