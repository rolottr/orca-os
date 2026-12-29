"""Private, revision-bound image receipts shared by the host builder and starter."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess as sp

from orcaos.common import ROOT, read, require, sha
from orcaos.profile import resolve

HOME = Path.home().resolve()/".orcaos-images"
IMAGE_ID = re.compile("sha256:[0-9a-f]{64}")
FILES = ("base.qcow2", "runtime.tar", "packages.tsv")


def output(*args, **kwargs):
    return sp.check_output(args, text=True, **kwargs).strip()


def engine():
    endpoint = os.environ.get("DOCKER_HOST")
    if not endpoint or os.environ.get("DOCKER_CONTEXT"):
        endpoint = output("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    require(endpoint.startswith("unix:///"), "Use a local Docker engine with a Unix socket.")
    docker = ["docker", "--host", endpoint]
    platform = output(*docker, "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
    require(platform in ("linux/amd64", "linux/arm64"), "Use a native Linux amd64 or ARM64 engine.")
    return docker, platform


def revision():
    require(not output("git", "-C", ROOT, "status", "--porcelain", "--untracked-files=all"),
            "Use a clean checkout of the reviewed commit.")
    commit = output("git", "-C", ROOT, "rev-parse", "--verify", "HEAD")
    require(re.fullmatch("[0-9a-f]{40}", commit), "Invalid revision.")
    return commit


def selection(name):
    if name in ("developer", "minimal"):
        return read(ROOT/"profiles"/(name+".json"))
    return read(Path(name))


def version(profile, platform):
    plan = resolve(profile, "amd64", overrides={})
    require("blood" not in plan["groups"], "Add Blood in the enrolled guest with sudo orcaos add blood.")
    return dict(schema=1, revision=revision(), platform=platform, arch="amd64", profile=profile,
                lock=plan["lock"], cloud=read(ROOT/"locks/images.json")["amd64"])


def identifier(build):
    return hashlib.sha256(json.dumps(build, sort_keys=True).encode()).hexdigest()


def location(build):
    return HOME/(build["revision"][:12]+"-"+build["profile"]["preset"]+"-"+identifier(build)[:16])


def private(directory):
    meta = directory.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid() and not meta.st_mode & 0o077
            and not any((p/".git").exists() for p in (directory, *directory.parents)),
            f"Use a private directory you own outside Git at {directory}.")


def regular(file):
    meta = file.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and not meta.st_mode & 0o077
            and meta.st_nlink == 1, f"Expected a private regular file at {file}.")
    return file


def checksums(path, digests):
    return "".join(digests[name]+"  "+name+"\n" for name in FILES) + sha(path/"build.json")+"  build.json\n"


def labels(build, disk):
    return {"org.orcaos.build": identifier(build), "org.orcaos.disk": disk,
            "org.opencontainers.image.revision": build["revision"]}


def verify_image(docker, record):
    image = record["image"]
    meta, = json.loads(output(*docker, "image", "inspect", image))
    build = record["build"]
    require(meta["Id"] == image and meta["Os"]+"/"+meta["Architecture"] == build["platform"] and
            all(meta["Config"]["Labels"].get(k) == v
                for k, v in labels(build, record["sha256"]["base.qcow2"]).items()),
            "Docker image does not match the preinstalled disk and source.")


def receipt(path, platform, profile=None, *, full=False):
    private(path)
    record = read(regular(path/"build.json"))
    build = version(profile if profile is not None else record["build"]["profile"], platform)
    digests = record["sha256"]
    require(record["build"] == build and IMAGE_ID.fullmatch(record["image"]) and
            IMAGE_ID.fullmatch(record["tool"]) and set(digests) == set(FILES)
            and all(re.fullmatch("[0-9a-f]{64}", digest) for digest in digests.values()) and
            regular(path/"SHA256SUMS").read_text() == checksums(path, digests),
            "Incompatible or damaged image. Use the matching revision, platform and profile.")
    for name in FILES:
        file = regular(path/name)
        if full:
            require(sha(file) == digests[name], "Damaged image file "+name)
    return record


def load(docker, path, record):
    if sp.call([*docker, "image", "inspect", record["image"]],
               stdout=sp.DEVNULL, stderr=sp.DEVNULL):
        archive = path/"runtime.tar"
        print("Verifying and importing the private Docker archive.", flush=True)
        require(sha(archive) == record["sha256"]["runtime.tar"], "Docker archive digest mismatch.")
        sp.run([*docker, "load", "-i", archive], check=True)
    verify_image(docker, record)
