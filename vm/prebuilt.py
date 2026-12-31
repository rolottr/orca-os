"""Private, revision-bound image receipts shared by the host builder and starter."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess as sp
import tarfile

from orcaos.common import ROOT, read, require, sha
from orcaos.profile import resolve

HOME = Path.home().resolve()/".orcaos-images"
IMAGE_ID = re.compile("sha256:[0-9a-f]{64}")
FILES = ("base.qcow2", "runtime.tar", "packages.tsv")
ARCHES = ("amd64", "arm64")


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


def version(profile, platform, arch="amd64"):
    require(arch in ARCHES, "Unsupported guest architecture.")
    plan = resolve(profile, arch, overrides={})
    require("blood" not in plan["groups"], "Add Blood in the enrolled guest with sudo orcaos add blood.")
    return dict(schema=1, revision=revision(), platform=platform, arch=arch, profile=profile,
                lock=plan["lock"], cloud=read(ROOT/"locks/images.json")[arch])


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


def inspect_image(docker, ref, platform, *, stderr=None):
    meta, = json.loads(output(*docker, "image", "inspect", ref, stderr=stderr))
    require(IMAGE_ID.fullmatch(meta["Id"]) and meta["Os"]+"/"+meta["Architecture"] == platform,
            "Invalid Docker image ID or platform.")
    return meta


def built_image(docker, tag, platform, iidfile):
    meta = inspect_image(docker, tag, platform)
    iid = iidfile.read_text().strip()
    # Some Buildx versions write the config digest even when Docker uses the manifest as its ID.
    descriptor = meta.get("Descriptor") or {}
    config = (descriptor.get("annotations") or {}).get("config.digest")
    require(IMAGE_ID.fullmatch(iid) and (iid == meta["Id"] or
            (descriptor.get("digest") == meta["Id"] and config == iid)), "Docker build ID mismatch.")
    return meta


def archive_digests(path, image):
    # A store change can switch the local ID between these two digests. Bind both to
    # the actual single-image export, without extracting or reading the layer payloads.
    with tarfile.open(path, "r:") as archive:
        def contents(name):
            member = archive.getmember(name)
            require(member.isfile() and member.size <= 16 << 20, "Invalid Docker archive metadata.")
            return archive.extractfile(member).read()

        entry, = json.loads(contents("manifest.json"))
        config = "sha256:"+hashlib.sha256(contents(entry["Config"])).hexdigest()
        digests = {"config": config}
        if "index.json" in archive.getnames():
            descriptor, = json.loads(contents("index.json"))["manifests"]
            digest = descriptor["digest"]
            require(IMAGE_ID.fullmatch(digest), "Invalid Docker archive descriptor.")
            manifest = contents("blobs/"+digest.replace(":", "/"))
            require("sha256:"+hashlib.sha256(manifest).hexdigest() == digest and
                    json.loads(manifest)["config"]["digest"] == config, "Docker archive manifest mismatch.")
            digests["manifest"] = digest
    require(image in digests.values(), "Docker archive does not contain the built image.")
    return digests


def image_ids(record):
    image = record["image"]
    require(IMAGE_ID.fullmatch(image), "Invalid Docker image ID.")
    if "image_digests" not in record:
        return (image,)
    digests = record["image_digests"]
    require(set(digests) in ({"config"}, {"config", "manifest"}) and image in digests.values() and
            all(IMAGE_ID.fullmatch(value) for value in digests.values()), "Invalid Docker image digests.")
    return (image, *(value for value in digests.values() if value != image))


def verify_image(docker, record, image):
    require(image in image_ids(record), "Docker image does not belong to this build.")
    build = record["build"]
    meta = inspect_image(docker, image, build["platform"])
    require(meta["Id"] == image and
            all(meta["Config"]["Labels"].get(k) == v
                for k, v in labels(build, record["sha256"]["base.qcow2"]).items()),
            "Docker image does not match the preinstalled disk and source.")


def same_source(record, profile=None):
    """Require a clean checkout at the build's exact revision, profile and locks.

    Needed only to create a VM or build. A saved VM trusts its saved receipt instead.
    """
    build = record["build"]
    require(version(profile if profile is not None else build["profile"], build["platform"],
                    build.get("arch", "amd64")) == build,
            "This image belongs to another source revision, profile or lock. Use its matching clean checkout.")


def receipt(path, platform, profile=None, *, full=False, source=True, arch=None):
    """Check a private image directory. With source=False, skip the live Git comparison."""
    private(path)
    record = read(regular(path/"build.json"))
    digests = record["sha256"]
    image_ids(record)
    build = record["build"]
    if source:
        same_source(record, profile)
    require(build["platform"] == platform and (profile is None or profile == build["profile"]) and
            (arch is None or build.get("arch", "amd64") == arch) and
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
    def installed():
        for ref in image_ids(record):
            try:
                local = inspect_image(docker, ref, record["build"]["platform"], stderr=sp.DEVNULL)["Id"]
            except sp.CalledProcessError:
                continue
            verify_image(docker, record, local)
            return local

    image = installed()
    if image:
        return image
    archive = path/"runtime.tar"
    print("Verifying and importing the private Docker archive.", flush=True)
    require(sha(archive) == record["sha256"]["runtime.tar"], "Docker archive digest mismatch.")
    from .backup import archive_tags
    require(not archive_tags(archive), "The private Docker archive names a tag. Nothing was loaded.")
    sp.run([*docker, "load", "-i", archive], check=True)
    image = installed()
    require(image, "The imported Docker image does not match the build receipt.")
    return image
