"""Stream operator state between trusted guests. Also sent to pre-export guests by the starter."""
from contextlib import contextmanager, ExitStack
import ctypes
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess as sp
import sys
import tarfile
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, "/opt/orcaos/rescue")

from orcaos import common
from orcaos.common import ARCH, ETC, STATE, guard, read, require, run, unique
from orcaos.guest import health, manager
from orcaos.profile import validate
from orcaos.transaction import apply, idle

LEGACY = {"fc5f28bf3f63792b316cfdaef8198f0550ad6d53": "0.0.1a",
          "709737fb30f7baa284693965473d7d40489df193": "0.0.1b"}
TAIL = Path("/var/lib/orcaos-tailscale")
# Rootless Docker's own storage is left out: its image layers hold set-user-ID
# files the import refuses, and images can be pulled again.
DOCKER_STORAGE = "home/.local/share/docker"
SKIP = {"home/.cache", "home/.npm/_cacache", "home/.bun/install/cache",
        "home/.cargo/registry/cache", "home/.blood", "home/.local/state/orcaos/server.log",
        "home/.local/state/orcaos/server.log.1", DOCKER_STORAGE}
DOCKER_NOTICE = ("Docker images, containers and volumes are not carried over. Pull images again "
                 "afterwards, or keep what you need with docker save before exporting.")
NOTICE = "This private archive (0600) contains credentials and pairing keys in clear text. Keep it secret."


def number(value):
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)([a-z]?)", value)
    require(match, "Unknown OrcaOS version.")
    return (*map(int, match.groups()[:3]), match[4])


def stamp():
    build = read(ETC/"build.json")
    version = build.get("version") or LEGACY.get(build["commit"])
    require(version, "Unknown OrcaOS source revision. Use a guest from a known release.")
    number(version)
    return dict(version=version, revision=build["commit"])


def check(manifest, target, arch, user, preset):
    require(isinstance(manifest, dict) and set(manifest) ==
            {"schema", "version", "revision", "arch", "profile", "operator", "checksums"} and
            type(manifest["schema"]) is int and manifest["schema"] == 1 and
            re.fullmatch("[0-9a-f]{40}", manifest["revision"]), "Invalid OrcaOS migration manifest.")
    require(manifest["arch"] == arch, f"Wrong architecture. This guest needs {arch}.")
    require(number(manifest["version"]) <= number(target),
            f"Cannot import a newer OrcaOS version into {target}. Upgrade the destination first.")
    require(manifest["operator"] == [user.pw_name, user.pw_uid, user.pw_gid],
            "Create the destination with the same operator name, UID and GID.")
    profile = validate(manifest["profile"])
    require(profile["preset"] == preset, "Use a destination with the same OrcaOS profile.")
    return profile


def checksum(hashes, item, digest):
    key = item.name.split("/")[0]
    record = [item.name, item.type.decode(), item.uid, item.gid, item.mode & 0o7777,
              item.size, int(item.mtime), item.linkname, digest]
    hashes.setdefault(key, hashlib.sha256()).update(json.dumps(record).encode()+b"\n")


class HashReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size):
        chunk = self.stream.read(size)
        self.digest.update(chunk)
        return chunk


def pack(out, roots, info, exclude=None):
    hashes = {}

    def add(path, name):
        if name in SKIP or path == exclude:
            return
        meta = path.lstat()
        if stat.S_ISSOCK(meta.st_mode) or stat.S_ISFIFO(meta.st_mode):
            return
        archive.inodes.clear()  # Each regular file carries its own bytes, never a tar link.
        item = archive.gettarinfo(str(path), name)
        require(item and (item.isfile() or item.isdir() or item.issym()), f"Unsupported file in guest state: {name!r}.")
        # The import refuses these bits, so stop here, before the original VM is set aside.
        require(item.isdir() or not item.mode & 0o6000,
                f"{name!r} has a set-user-ID or set-group-ID bit, which the import refuses. "
                "Remove it with chmod u-s,g-s, then retry.")
        digest = None
        if item.isfile():
            with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW)) as source:
                stream = HashReader(source)
                archive.addfile(item, stream)
                digest = stream.digest.hexdigest()
                after = os.fstat(source.fileno())
                require(os.path.samestat(meta, after) and meta.st_mtime_ns == after.st_mtime_ns
                        and meta.st_size == after.st_size, "Files changed during export. Stop writers and retry.")
        else:
            archive.addfile(item)
        checksum(hashes, item, digest)
        if item.isdir():
            for child in path.iterdir():
                add(child, name+"/"+child.name)

    if "home" in roots and (roots["home"]/".local/share/docker").exists():
        print(DOCKER_NOTICE, file=sys.stderr, flush=True)
    with tarfile.open(fileobj=out, mode="w|") as archive:
        for key, path in roots.items():
            require(path.is_dir() and path.resolve() == path, "Unsafe guest state folder.")
            add(path, key)
        sums = {key: value.hexdigest() for key, value in hashes.items()}
        sums["metadata"] = hashlib.sha256(json.dumps(info, sort_keys=True).encode()).hexdigest()
        data = json.dumps(dict(info, checksums=sums), sort_keys=True).encode()
        item = tarfile.TarInfo("manifest.json")
        item.size = len(data)
        archive.addfile(item, io.BytesIO(data))


def unpack(source, folders):
    """Populate only new trees inside private root-owned directories. Never follow archive links."""
    hashes, directories, manifest = {}, set(), None
    staged = []
    with tarfile.open(fileobj=source, mode="r|") as archive:
        for item in archive:
            require(manifest is None, "Unexpected entry after manifest.")
            if item.name == "manifest.json":
                require(item.isfile() and item.size <= 1 << 20, "Invalid migration manifest.")
                manifest = json.loads(archive.extractfile(item).read(), object_pairs_hook=unique)
                continue
            root, *parts = item.name.split("/")
            require(root in folders and not any(p in ("", ".", "..") for p in parts)
                    and (not parts or item.name.rpartition("/")[0] in directories)
                    and item.name not in SKIP and (item.isdir() or not item.mode & 0o6000)
                    and 0 <= item.uid < 2**32-1 and 0 <= item.gid < 2**32-1,
                    "Unsafe migration path, owner or mode.")
            target = folders[root].joinpath(root, *parts)
            digest = None
            if item.isdir():
                target.mkdir(mode=0o700)
                directories.add(item.name)
            elif item.isfile() and parts:
                with target.open("xb") as dest:
                    stream = HashReader(archive.extractfile(item))
                    shutil.copyfileobj(stream, dest, 1 << 20)
                    digest = stream.digest.hexdigest()
            else:
                require(parts and root == "home" and item.issym(), "Unsupported migration entry.")
                target.symlink_to(item.linkname)
            staged.append((target, item))
            checksum(hashes, item, digest)
    require("home" in directories and isinstance(manifest, dict), "Incomplete OrcaOS archive.")
    sums = {key: value.hexdigest() for key, value in hashes.items()}
    info = {k: v for k, v in manifest.items() if k != "checksums"}
    sums["metadata"] = hashlib.sha256(json.dumps(info, sort_keys=True).encode()).hexdigest()
    require(manifest.get("checksums") == sums, "OrcaOS archive checksum mismatch.")
    for target, item in reversed(staged):
        attributes(target, item)
    return manifest


def attributes(path, item):
    meta = path.lstat()
    if (meta.st_uid, meta.st_gid) != (item.uid, item.gid):
        os.chown(path, item.uid, item.gid, follow_symlinks=False)
    if not item.issym():
        path.chmod(item.mode & (0o3777 if item.isdir() else 0o1777))
        os.utime(path, (item.mtime, item.mtime))
    elif os.utime in os.supports_follow_symlinks:
        os.utime(path, (item.mtime, item.mtime), follow_symlinks=False)


@contextmanager
def locked():
    if hasattr(common, "writer"):
        with common.writer(STATE):
            yield
    else:  # 0.0.1a uses the same mutex without a helper.
        with (STATE/"writer").open("a") as mutex:
            fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


def stable():
    profile = read(ETC/"profile.json")
    require(not (STATE/"pending").exists() and read(STATE/"state.json")["plan"]["profile"] == profile,
            "Finish the pending OrcaOS update before migrating.")
    return validate(profile)


def units(profile):
    return ["orcaos-server.service"] + ["orcaos-"+m+".service" for m in ("t3", "docker")
                                        if m in profile["modules"]]


def export(out, exclude=None, shutdown=False):
    user = pwd.getpwnam(guard())
    with locked():
        profile = stable()
        home = Path(user.pw_dir)
        roots = {"home": home}
        if "tailscale" in profile["modules"] and TAIL.exists():
            roots["tailscale"] = TAIL
        info = dict(stamp(), schema=1, arch=ARCH, profile=profile,
                    operator=[user.pw_name, user.pw_uid, user.pw_gid])
        idle(user.pw_name)
        with ExitStack() as resume:
            for unit in units(profile):
                if manager(user.pw_name, "show", unit, "-p", "ActiveState", "--value") == "active":
                    resume.callback(manager, user.pw_name, "start", unit)
                manager(user.pw_name, "stop", unit)
            if "tailscale" in roots and sp.run(["systemctl", "is-active", "--quiet",
                                                "orcaos-tailscaled.service"]).returncode == 0:
                resume.callback(run, "systemctl", "start", "orcaos-tailscaled.service")
                run("systemctl", "stop", "orcaos-tailscaled.service")
            pack(out, roots, info, exclude)
            out.flush()
            if shutdown:
                resume.pop_all()


def swap(staged, live):
    """One Linux rename keeps the old tree in staging even if power is lost."""
    if not os.path.lexists(live):
        staged.rename(live)
        return
    require(live.is_dir() and not live.is_symlink(), "Unsafe destination directory.")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(staged), -100, os.fsencode(live), 2):
        raise OSError(ctypes.get_errno(), "Cannot exchange guest directories")
    print(f"Previous {live} set aside at {staged}.", flush=True)


def restore(source):
    user = pwd.getpwnam(guard())
    home = Path(user.pw_dir)
    require(home.resolve() == home and home.is_dir(), "Unsafe operator home.")
    with ExitStack() as cleanup:
        folders = {}
        for key, path in (("home", home), ("tailscale", TAIL)):
            folders[key] = Path(tempfile.mkdtemp(dir=path.parent, prefix=".orcaos-import-"))
            cleanup.callback(shutil.rmtree, folders[key])
        try:
            manifest = unpack(source, folders)
        except tarfile.TarError:
            raise ValueError("Invalid or truncated OrcaOS archive.") from None
        current = read(ETC/"profile.json")
        profile = check(manifest, stamp()["version"], ARCH, user, current["preset"])
        staged = folders["home"]/"home"
        tail = folders["tailscale"]/"tailscale"
        require(staged.stat().st_uid == user.pw_uid and
                (not tail.exists() or ("tailscale" in profile["modules"] and tail.stat().st_uid == 0)),
                "Invalid migration roots.")
        if (STATE/"pending").exists():
            require(read(STATE/"pending")["plan"]["profile"] == profile, "Finish the pending update first.")
            apply(profile, resume=True)
        elif profile != current:
            apply(profile)
        with locked():
            require(stable() == profile, "Guest profile changed. Retry the import.")
            idle(user.pw_name)
            if "blood" in profile["languages"]:
                run("cp", "-a", "--", home/".blood", staged/".blood")
            if "tailscale" in profile["modules"]:
                from orcaos.modules import tailscale
                tailscale.off()
            services = units(profile)
            manager(user.pw_name, "stop", *services)
            # From here on staging may contain the user's previous files. Never clean it up.
            cleanup.pop_all()
            swap(staged, home)
            if tail.exists():
                swap(tail, TAIL)
            else:
                folders["tailscale"].rmdir()  # Staged nothing. rmdir removes only an empty folder.
            manager(user.pw_name, "daemon-reload")
            manager(user.pw_name, "enable", "--now", *services)
            from orcaos.transaction import install_skills
            install_skills(user.pw_name)
            health(user.pw_name)


def command(action, file):
    require(file, "Supply the archive file name.")
    print(NOTICE, file=sys.stderr, flush=True)
    if action == "export":
        path = Path(file)
        with open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
            os.fchmod(out.fileno(), 0o600)
            export(out, path.resolve())
            os.fsync(out.fileno())
    elif file == "-":
        restore(sys.stdin.buffer)
    else:
        with open(file, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as src:
            require(stat.S_ISREG(os.fstat(src.fileno()).st_mode), "Use a regular archive file.")
            restore(src)


if __name__ == "__main__" and len(sys.argv) == 2:
    # One-time export from a guest that predates the guest CLI command.
    guard()
    command("export", sys.argv[1])
