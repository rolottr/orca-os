"""Fetch the locked inputs over HTTPS before a local-only installation."""
import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import threading
from pathlib import Path
import subprocess as sp
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def transfer(command, stop):
    with sp.Popen(command, stdin=sp.DEVNULL) as child:
        while child.poll() is None:
            if stop is not None and stop.is_set():
                child.kill()
                raise concurrent.futures.CancelledError()
            try:
                child.wait(timeout=0.25)
            except sp.TimeoutExpired:
                continue
        if child.returncode:
            raise sp.CalledProcessError(child.returncode, command)


def fetch(dest, url, sha, size, staging=None, stop=None):
    if dest.exists() or dest.is_symlink():
        if dest.is_symlink() or not dest.is_file() or dest.stat().st_size > int(size) or digest(dest) != sha:
            raise ValueError("ARTIFACT-DIGEST "+dest.name)
        return
    with tempfile.NamedTemporaryFile(dir=staging or dest.parent, prefix=f".orcaos-{sha}-", suffix=".part") as tmp:
        transfer(["curl", "-qfsSL", "--proto", "=https", "--proto-redir", "=https",
                  "--connect-timeout", "15", "--speed-limit", "1024", "--speed-time", "30",
                  "--retry", "3", "--retry-max-time", "60", "--max-filesize", str(size),
                  "--max-time", "1200", "-o", tmp.name, url], stop)
        if digest(Path(tmp.name)) != sha:
            raise ValueError("ARTIFACT-DIGEST "+dest.name)
        os.chmod(tmp.name, 0o444)
        os.link(tmp.name, dest)


def acquire(locks, cache, packages_only=False, *, staging=None, skip_vendors=()):
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cache.is_symlink() or cache.stat().st_mode & 0o077:
        raise ValueError('PRIVATE-CACHE-REQUIRED')
    jobs = {}
    packages = json.loads((locks/"apt.json").read_text())
    mirror = {"arm64":"https://ports.ubuntu.com/ubuntu-ports/",
              "amd64":"https://archive.ubuntu.com/ubuntu/"}[locks.name]
    for _, name, sha, size in packages.values():
        if not name.startswith("pool/") or ".." in name.split("/") or not name.endswith(
                ("_"+locks.name+".deb","_all.deb")):
            raise ValueError("PACKAGE-ARCH")
        jobs[sha] = (mirror+name, size)
    if not packages_only:
        for name, item in json.loads((locks/"vendor.json").read_text()).items():
            if name not in skip_vendors:
                jobs[item["sha256"]] = (item["url"], item["size"])
    if not packages_only and any(p.name not in jobs or not p.is_file() or p.is_symlink()
                                 for p in cache.iterdir()):
        raise ValueError("UNEXPECTED-CACHE-CONTENT")

    if staging:
        staging = Path(staging)
        staging.mkdir(mode=0o700, exist_ok=True)
        if staging.is_symlink() or staging.stat().st_uid != os.getuid() or staging.stat().st_mode & 0o077:
            raise ValueError("PRIVATE-STAGING-REQUIRED")
        for path in staging.iterdir():
            match = re.fullmatch(r"[.]orcaos-([a-f0-9]{64})-[a-z0-9_]{8}[.]part", path.name)
            if (match and match[1] in jobs and not path.is_symlink() and path.is_file()
                    and path.stat().st_uid == os.getuid()):
                path.unlink()

    stop = threading.Event()

    def download(sha, url, size):
        if stop.is_set():
            return
        fetch(cache/sha, url, sha, size, staging, stop)
        if (cache/sha).stat().st_size != int(size):
            raise ValueError("ARTIFACT-SIZE "+sha)

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        tasks = [pool.submit(download, sha, url, size) for sha, (url, size) in jobs.items()]
        try:
            for count, future in enumerate(concurrent.futures.as_completed(tasks), 1):
                future.result()
                if staging and (count % 50 == 0 or count == len(tasks)):
                    print(f"OrcaOS verified {count}/{len(tasks)} files", flush=True)
        finally:
            stop.set()
            for task in tasks:
                task.cancel()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("arch", choices=("arm64", "amd64"))
    parser.add_argument("cache", type=Path)
    parser.add_argument("--packages-only", action="store_true")
    args = parser.parse_args()
    acquire(ROOT/"locks"/args.arch, args.cache, args.packages_only)
