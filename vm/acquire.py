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
MIRROR = {"arm64": "https://ports.ubuntu.com/ubuntu-ports/",
          "amd64": "https://archive.ubuntu.com/ubuntu/"}
# Ubuntu removes a version from the live pool once an update replaces it.
# The snapshot service keeps the archive, arm64 included, as it was at a
# recorded time. snapshot.ubuntu.com/ubuntu-ports is not publicly readable.
SNAPSHOT = {"amd64": "https://snapshot.ubuntu.com/ubuntu/",
            "arm64": "https://snapshot.ubuntu.com/ubuntu/"}


# curl exit codes that mean the network, DNS, TLS or a timeout failed rather than the file.
NETWORK_EXITS = (5, 6, 7, 28, 35, 56, 60)


class FetchError(sp.CalledProcessError):
    """A locked download that failed at every source, naming each URL."""

    def __init__(self, returncode, cmd, urls):
        super().__init__(returncode, cmd)
        self.urls = list(urls)

    def __str__(self):
        return f"curl exit {self.returncode} for " + " and ".join(self.urls)


def failure(error):
    """Describe a failed locked download for the console, naming every URL tried."""
    where = " for "+" and ".join(error.urls) if isinstance(error, FetchError) else ""
    if error.returncode in NETWORK_EXITS:
        return f"ORCAOS INTERNET UNAVAILABLE curl exit {error.returncode}{where}"
    return f"Locked download failed, curl exit {error.returncode}{where}"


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
    """Download one pinned file. A list of URLs is tried in order after HTTP errors."""
    if dest.exists() or dest.is_symlink():
        if dest.is_symlink() or not dest.is_file() or dest.stat().st_size > int(size) or digest(dest) != sha:
            raise ValueError("ARTIFACT-DIGEST "+dest.name)
        return
    urls = [url] if isinstance(url, str) else list(url)
    with tempfile.NamedTemporaryFile(dir=staging or dest.parent, prefix=f".orcaos-{sha}-", suffix=".part") as tmp:
        for index, source in enumerate(urls):
            command = ["curl", "-qfsSL", "--proto", "=https", "--proto-redir", "=https",
                       "--connect-timeout", "15", "--speed-limit", "1024", "--speed-time", "30",
                       "--retry", "3", "--retry-max-time", "60", "--max-filesize", str(size),
                       "--max-time", "1200", "-o", tmp.name, source]
            try:
                transfer(command, stop)
                break
            except sp.CalledProcessError as error:
                # curl -f exits 22 on an HTTP error such as 404. Network failures
                # are reported at once rather than retried at another source.
                if error.returncode != 22 or index == len(urls) - 1:
                    raise FetchError(error.returncode, command, urls[:index+1]) from None
                print(f"OrcaOS {source.rsplit('/', 1)[-1]} is no longer on the live archive. "
                      "Trying the dated Ubuntu snapshot", flush=True)
        if digest(Path(tmp.name)) != sha:
            raise ValueError("ARTIFACT-DIGEST "+dest.name)
        os.chmod(tmp.name, 0o444)
        os.link(tmp.name, dest)


def snapshot(locks):
    """Return the snapshot.ubuntu.com base recorded for this lock, or None."""
    if locks.name not in SNAPSHOT:
        return None
    stamp = json.loads((locks/"apt-snapshot.json").read_text())["snapshot"]
    if not re.fullmatch(r"20[0-9]{6}T[0-9]{6}Z", stamp):
        raise ValueError("SNAPSHOT-ID")
    return SNAPSHOT[locks.name]+stamp+"/"


def sources(locks, name):
    """Live pool URL first, then the dated snapshot. Digests are checked either way."""
    dated = snapshot(locks)
    return [MIRROR[locks.name]+name] + ([dated+name] if dated else [])


def acquire(locks, cache, packages_only=False, *, staging=None, skip_vendors=(), only=None):
    """Download locked inputs. With only, fetch just the package archives with those digests."""
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cache.is_symlink() or cache.stat().st_mode & 0o077:
        raise ValueError('PRIVATE-CACHE-REQUIRED')
    jobs = {}
    packages = json.loads((locks/"apt.json").read_text())
    for _, name, sha, size in packages.values():
        if not name.startswith("pool/") or ".." in name.split("/") or not name.endswith(
                ("_"+locks.name+".deb","_all.deb")):
            raise ValueError("PACKAGE-ARCH")
        if only is None or sha in only:
            jobs[sha] = (sources(locks, name), size)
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
