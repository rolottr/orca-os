"""Back up and restore a stopped OrcaOS VM started by bin/orcaos-start.

A Docker VM is its host folder (receipt, SSH key, pinned host key), its
named volume (the guest disk) and its image. A QCOW2 VM is its host folder,
which holds the disk. A backup is a new private folder with a manifest that
lists the SHA-256 of every file, so a restore can refuse a damaged copy.

Backups hold a fixed set of files. A backup refuses a VM that is open, a
missing or foreign Docker volume and an incomplete guest. A restore accepts
only that file set, copies it into a private staging folder, verifies the
copies and uses nothing else. It needs an empty VM folder and never replaces
an existing VM or volume: two running copies of one VM would share its
identity and keys.

The hashes in a backup detect damage. They do not prove who made it, so
restore only backups you made or received from someone you trust.
"""
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess as sp
import sys
import tarfile
import time
import uuid

from orcaos.common import atomic, read, require
from vm.diskcheck import base_path, check_path, check_stream
from vm.keys import identity, public_key

FORMAT = 1
MANIFEST = "manifest.json"
# The files of each kind of VM, relative to its folder. Anything else in the
# folder, such as session.json while it runs, is not part of the VM.
DOCKER_HOST = ("guest.json", "identity", "identity.pub")
DOCKER_HOST_OPTIONAL = ("known", "memory.json")
QCOW2_GUEST = ("qemu/guest/uuid", "qemu/guest/base", "qemu/guest/efi", "qemu/guest/disk.qcow2",
               "qemu/guest/identity", "qemu/guest/identity.pub")
QCOW2_HOST = ("guest.json", "base.qcow2", *QCOW2_GUEST)
QCOW2_HOST_OPTIONAL = ("qemu/guest/known", "qemu/guest/size.json", "memory.json")
# The guest folder in a Docker VM's volume, as vm/launch.py writes it.
VOLUME_DIRS = ("guest",)
VOLUME_FILES = ("guest/uuid", "guest/base", "guest/efi", "guest/disk.qcow2", "guest/identity.pub")
VOLUME_OPTIONAL = ("guest/size.json",)
RESTORE_LABEL = "org.orcaos.restore"
RETRY_LABEL = "org.orcaos.restore-of"
# In the VM folder while a restore runs. It names the volume the restore
# creates, so a restore that stopped abruptly can be cleared, see resume_restore().
RESTORING = "restoring.json"
SECURE = ["--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
          "--security-opt=no-new-privileges", "--log-driver=none"]
DAMAGED = "The backup file {} is missing or damaged. Do not restore from this backup."


def layout(kind):
    """(required, optional) manifest paths of a backup of this kind."""
    if kind == "docker":
        return ({"host/"+n for n in DOCKER_HOST} | {"volume.tar", "image.tar"},
                {"host/"+n for n in DOCKER_HOST_OPTIONAL})
    return {"host/"+n for n in QCOW2_HOST}, {"host/"+n for n in QCOW2_HOST_OPTIONAL}


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


SLOT = re.compile(r"developer|minimal|vm-[a-z][a-z0-9-]{0,40}")


def slot(state):
    """The VM's slot, from its folder name ~/.orcaos-SLOT."""
    name = state.name.removeprefix(".orcaos-")
    require(SLOT.fullmatch(name), f"Unexpected VM folder {state}.")
    return name


NOT_BACKUP = "Not an OrcaOS backup, or from a newer OrcaOS."
MANIFEST_LIMIT = 1 << 20


def read_manifest(folder):
    """Read a backup's manifest once: a regular file of at most 1 MiB in a real
    folder, opened without following links and without blocking, so a link,
    FIFO or device fails at once. Return the checked record. The restore uses
    this one snapshot for the slot, the engine and every later check."""
    folder = folder.absolute()
    try:
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise ValueError(f"{folder} is not a backup folder.") from None
    try:
        try:
            fd = os.open(MANIFEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except OSError:
            raise ValueError(NOT_BACKUP) from None
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(fd)
            require(stat.S_ISREG(meta.st_mode) and meta.st_size <= MANIFEST_LIMIT, NOT_BACKUP)
            data = stream.read(MANIFEST_LIMIT + 1)
    finally:
        os.close(directory)
    require(len(data) <= MANIFEST_LIMIT, NOT_BACKUP)
    try:
        record = json.loads(data)
    except ValueError:
        raise ValueError(NOT_BACKUP) from None
    require(isinstance(record, dict) and record.get("orcaos_backup") == FORMAT and
            record.get("format") in ("docker", "qcow2") and isinstance(record.get("files"), dict) and
            isinstance(record.get("slot"), str) and SLOT.fullmatch(record["slot"]), NOT_BACKUP)
    return record


def preset(receipt):
    """The profile preset recorded in a VM receipt (guest.json)."""
    if "download" in receipt:
        return receipt["download"]["preset"]
    if "prebuilt" in receipt:
        return receipt["prebuilt"]["build"]["profile"]["preset"]
    return "developer"  # A source-built VM is always Developer.


def holder(name):
    return name+(".keep" if name.startswith("orcaos-vm-") else "-keep")


def named_vm(name, slot=None):
    match = re.fullmatch(r"orcaos-(vm-[a-z][a-z0-9-]{0,40})(?:\.upgrade-[0-9a-f]{12})?", name)
    return bool(match and (slot is None or match[1] == slot))


def docker_name(record):
    """Keep the original Docker name across restarts and restores, including older UUID names."""
    legacy = "orcaos-"+str(uuid.UUID(record["machine"]))
    name = record.get("docker_name", legacy)
    require(name == legacy or named_vm(name), "Invalid Docker VM name.")
    return name


def helper(name, role, keep):
    flags = [] if keep else ["--rm"]
    if keep or name.startswith("orcaos-vm-"):
        flags.extend(["--name", name+"."+role])
    return flags


def docker_volume(record):
    name = docker_name(record)
    volume = record.get("volume", name)
    require(volume == name or re.fullmatch(re.escape(name)+r"\.retry-[1-9][0-9]*", volume),
            "Invalid Docker VM volume.")
    return volume


def keep(docker, name, image, volume):
    """Create a container that is never started, so prunes keep the image and volume.

    docker image prune -a and docker volume prune -a skip images and volumes
    that any container uses, stopped or not. docker container prune and
    docker system prune remove it, see docs/distribution.md. An existing
    container with the holder's name must be this VM's holder.
    """
    found = sp.run([*docker, "container", "inspect", holder(name)], stdin=sp.DEVNULL,
                   stdout=sp.PIPE, stderr=sp.DEVNULL, text=True)
    if found.returncode == 0:
        container, = json.loads(found.stdout)
        mounts = [(m.get("Type"), m.get("Name"), m.get("Destination"), m.get("RW")) for m in container["Mounts"]]
        require(container["Image"] == image and
                (container["Config"].get("Labels") or {}).get("org.orcaos.keep") == name and
                mounts == [("volume", volume, "/state", False)],
                f"The Docker container {holder(name)} is not this VM's holder. "
                f"Check it, remove it with docker rm {holder(name)}, then start the VM again.")
        return
    sp.run([*docker, "create", "--name", holder(name), "--label", "org.orcaos.keep="+name,
            *SECURE, "-v", volume+":/state:ro", image], stdin=sp.DEVNULL, stdout=sp.DEVNULL, check=True)


def new_folder(path):
    path = path.absolute()
    require(not os.path.lexists(path), f"{path} already exists. Choose a new folder for the backup.")
    require(not any(c in str(path) for c in ",:"), "Use a backup path without commas or colons.")
    # A missing parent, such as ~/orcaos-backups on a first backup, is made private too.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.mkdir(mode=0o700)
    return path


def regular_file(root, relative):
    """root/relative as a regular file reached without links. None when it is absent."""
    path = root
    for part in Path(relative).parts[:-1]:
        path = path/part
        if not os.path.lexists(path):
            return None
        require(stat.S_ISDIR(os.lstat(path).st_mode), f"Unexpected link or file {path}.")
    path = path/Path(relative).name
    if not os.path.lexists(path):
        return None
    require(stat.S_ISREG(os.lstat(path).st_mode), f"Unexpected file {path}. Only regular files are expected.")
    return path


def vm_files(state, required, optional):
    """The VM's files that exist, relative to its folder. Every required file must be there."""
    found = []
    for name in (*required, *optional):
        path = regular_file(state, name)
        require(path is not None or name in optional,
                f"The VM in {state} is incomplete: {name} is missing. Start it once and shut it down, "
                "or restore it from an earlier backup.")
        if path is not None:
            found.append(name)
    return found


BLOCK = 1 << 16
ZEROS = bytes(BLOCK)


def write_all(fd, data, offset):
    """pwrite until every byte is written. A write that makes no progress is an error."""
    view = memoryview(data)
    while view:
        written = os.pwrite(fd, view, offset)
        if written <= 0:
            raise OSError(errno.ENOSPC, "No space left to write the copy")
        view = view[written:]
        offset += written


def feed_zeros(h, count):
    while count > 0:
        h.update(ZEROS[:min(count, BLOCK)])
        count -= BLOCK


def sparse_copy(source, dest):
    """Copy a file and keep disk images sparse: skip the source's holes and all-zero blocks.

    Works with any cp or none (BusyBox has no --sparse) and on macOS. Falls back to
    reading the whole file where the file system cannot report holes. Reads the
    copy back and returns its SHA-256 only if it matches the bytes read from the source.
    """
    with open(source, "rb") as src, open(dest, "xb") as out:
        fd, size = src.fileno(), os.fstat(src.fileno()).st_size
        h = hashlib.sha256()
        try:
            ranges = list(data_ranges(fd, size))
        except OSError:
            ranges = [(0, size)]
        position = 0
        for start, end in ranges:
            end = min(end, size)
            feed_zeros(h, start-position)
            offset = start
            while offset < end:
                chunk = os.pread(fd, min(BLOCK, end-offset), offset)
                if not chunk:
                    raise OSError(errno.EIO, f"{source} shrank while it was copied")
                h.update(chunk)
                if chunk.count(0) != len(chunk):
                    write_all(out.fileno(), chunk, offset)
                offset += len(chunk)
            position = end
        feed_zeros(h, size-position)
        os.ftruncate(out.fileno(), size)
        os.fsync(out.fileno())
        if os.fstat(fd).st_size != size:
            raise OSError(errno.EIO, f"{source} changed while it was copied")
    copied = digest(dest)
    if copied != h.hexdigest():
        raise OSError(errno.EIO, f"The copy of {source} does not match it")
    return copied


def data_ranges(fd, size):
    if not hasattr(os, "SEEK_DATA"):
        raise OSError("no hole reporting")
    offset = 0
    while offset < size:
        try:
            start = os.lseek(fd, offset, os.SEEK_DATA)
        except OSError as error:
            if error.errno == errno.ENXIO:
                return  # Only a hole is left.
            raise
        end = os.lseek(fd, start, os.SEEK_HOLE)
        yield start, end
        offset = end


def copy_file(source, dest, mode=0o600):
    """Copy into a new file, creating private parent folders. Return the copy's SHA-256."""
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    value = sparse_copy(source, dest)
    os.chmod(dest, mode)
    return value


def bounded(stream, limit=1 << 20):
    data = stream.read(limit+1)
    require(len(data) <= limit, "Unexpected large file in an archive.")
    return data


def check_volume(path, machine, public):
    """Check a Docker VM's volume archive: only the expected guest files, of this guest,
    with a whole disk overlay and firmware variable store.

    Reads every member to the end, so a truncated archive fails here.
    """
    seen, members = {}, {}
    try:
        with tarfile.open(path, "r:") as archive:
            for member in archive:
                name = os.path.normpath(member.name)
                require(name not in seen and (name in VOLUME_DIRS and member.isdir() or
                                              name in (*VOLUME_FILES, *VOLUME_OPTIONAL) and member.isreg()),
                        f"Unexpected entry {member.name!r} in the guest volume. Do not use this backup.")
                seen[name], members[name] = None, member
                if member.isreg():
                    with archive.extractfile(member) as stream:
                        seen[name] = stream.read(8192)
                        while stream.read(1 << 20):
                            pass
            missing = [name for name in (*VOLUME_DIRS, *VOLUME_FILES) if name not in seen]
            require(not missing, "The guest volume is incomplete: "+", ".join(missing)+" is missing.")
            try:
                backing = base_path(seen["guest/base"].decode())
            except UnicodeDecodeError:
                backing = None
            require(backing, "The guest volume's base record is damaged. Do not use this backup.")
            for name, kind in (("guest/disk.qcow2", "disk"), ("guest/efi", "efi")):
                with archive.extractfile(members[name]) as stream:
                    check_stream(stream, members[name].size, kind, backing, "in the guest volume")
    except (tarfile.TarError, EOFError) as error:
        raise ValueError(f"The guest volume archive is damaged: {error}") from None
    try:
        same = (seen["guest/uuid"].decode().strip() == machine and
                public_key(seen["guest/identity.pub"].decode()) == public)
    except (UnicodeDecodeError, ValueError):
        same = False
    require(same, "The guest volume belongs to another VM.")


def image_ids(path, expected_tag=None):
    """The image IDs a docker save archive proves by content: the OCI index entry
    (containerd image store) and the config (classic image store)."""
    ids = set()
    try:
        with tarfile.open(path, "r:*") as archive:
            names = {member.name: member for member in archive.getmembers()}
            if expected_tag:
                require(len(names) == len(archive.getmembers()), "Duplicate Docker archive entries.")

            def blob(name):
                member = names.get(name)
                if member is None or not member.isreg():
                    return None
                h = hashlib.sha256()
                with archive.extractfile(member) as stream:
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        h.update(chunk)
                return h.hexdigest()

            def document(name):
                member = names.get(name)
                if member is None or not member.isreg():
                    return None
                with archive.extractfile(member) as stream:
                    return json.loads(bounded(stream))
            index = (document("index.json") or {}).get("manifests", [])
            manifest = document("manifest.json") or []
            if expected_tag:
                # docker save writes a qualified OCI name and just the tag
                # component in ref.name, alongside classic RepoTags.
                allowed = {expected_tag, "docker.io/library/"+expected_tag}
                tags = [tag for item in manifest for tag in item.get("RepoTags") or []]
                for item in index:
                    annotations = item.get("annotations") or {}
                    name = annotations.get("io.containerd.image.name")
                    ref = annotations.get("org.opencontainers.image.ref.name")
                    if name:
                        tags.append(name)
                    if ref and not (name in allowed and ref == expected_tag.partition(":")[2]):
                        tags.append(ref)
                for repo, versions in (document("repositories") or {}).items():
                    tags.extend(repo+":"+version for version in versions)
                require(len(index) <= 1 and len(manifest) <= 1 and tags and set(tags) <= allowed,
                        f"Expected only the Docker tag {expected_tag}. Nothing was loaded.")
            for entry in index:
                match = re.fullmatch("sha256:([0-9a-f]{64})", str(entry.get("digest")))
                if match and blob("blobs/sha256/"+match[1]) == match[1]:
                    ids.add(match[0])
            for entry in manifest if isinstance(manifest, list) else []:
                config = str(entry.get("Config"))
                match = re.fullmatch(r"(?:blobs/sha256/)?([0-9a-f]{64})(?:\.json)?", config)
                if match and blob(config) == match[1]:
                    ids.add("sha256:"+match[1])
    except (tarfile.TarError, EOFError, ValueError, AttributeError) as error:
        raise ValueError(f"The Docker image archive is damaged: {error}") from None
    return ids


def archive_tags(path):
    """The image names a docker save archive asks docker load to tag: RepoTags of the
    classic layout and the name annotations of the OCI index."""
    names = []
    with tarfile.open(path, "r:*") as archive:
        for member in ("manifest.json", "index.json"):
            try:
                with archive.extractfile(member) as stream:
                    document = json.loads(bounded(stream))
            except (KeyError, AttributeError):
                continue
            for entry in document if isinstance(document, list) else document.get("manifests", []):
                names += entry.get("RepoTags") or []
                names += [v for k, v in (entry.get("annotations") or {}).items()
                          if k in ("io.containerd.image.name", "org.opencontainers.image.ref.name")]
    return names


def write_manifest(folder, record, files):
    record["files"] = dict(sorted(files.items()))
    atomic(folder/MANIFEST, record, 0o600)


def check_backup(folder, record):
    """Check a backup's structure against its manifest record from read_manifest():
    exactly the files of its kind, all regular files reached without links.
    Return the record. Contents are checked later, on private copies."""
    folder = folder.absolute()
    require(folder.is_dir() and not folder.is_symlink(), f"{folder} is not a backup folder.")
    required, optional = layout(record["format"])
    listed = set(record["files"])
    require(required <= listed <= required | optional and
            all(re.fullmatch("[0-9a-f]{64}", str(value)) for value in record["files"].values()),
            "The backup manifest does not list the expected files. Do not restore from this backup.")
    present = set()

    def refuse(error):
        raise error
    for root, dirs, names in os.walk(folder, onerror=refuse):
        for name in (*dirs, *names):
            path = Path(root)/name
            meta = os.lstat(path)
            require(stat.S_ISDIR(meta.st_mode) or stat.S_ISREG(meta.st_mode),
                    f"Unexpected link or special file {path} in the backup. Do not restore from this backup.")
            if stat.S_ISREG(meta.st_mode):
                present.add(path.relative_to(folder).as_posix())
    extra = sorted(present - listed - {MANIFEST})
    require(not extra, f"The backup holds files its manifest does not list: {', '.join(extra)}. "
            "Do not restore from this backup.")
    for name in sorted(listed - present):
        raise ValueError(DAMAGED.format(name))
    return record


def stage(source, record, staging):
    """Copy every file of a checked backup into a private folder and verify the copies."""
    print("Checking the backup. This copies and reads every file once.", flush=True)
    for name, expected in sorted(record["files"].items()):
        path = regular_file(source, name)
        require(path is not None, DAMAGED.format(name))
        if copy_file(path, staging/name) != expected:
            raise ValueError(DAMAGED.format(name))


def running(docker, name):
    return bool(sp.run([*docker, "ps", "-q", "--filter", "name=^/"+name+"$"], stdin=sp.DEVNULL,
                       stdout=sp.PIPE, text=True, check=True).stdout.strip())


def volume_info(docker, name):
    """The volume's inspect record, or None when the engine says it does not exist."""
    found = sp.run([*docker, "volume", "inspect", name], stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE,
                   text=True)
    if found.returncode:
        require("no such volume" in found.stderr.lower(),
                f"Docker could not inspect the volume {name}: {found.stderr.strip()[:200]}")
        return None
    volume, = json.loads(found.stdout)
    return volume


def owned_volume(volume, name, label, image):
    """True for this VM's volume: its name, driver and labels, besides the label a
    restore puts on the volume it creates. Never permission to remove anything."""
    expected = {label: str(os.getuid()), "org.orcaos.image": image}
    labels = dict(volume.get("Labels") or {})
    labels.pop(RESTORE_LABEL, None)
    if ".retry-" in name:
        expected[RETRY_LABEL] = name.partition(".retry-")[0]
    return (volume["Name"] == name and volume["Driver"] == "local" and not volume.get("Options")
            and labels == expected)


def image_platform(docker, image):
    found = sp.run([*docker, "image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", image],
                   stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True)
    return found.stdout.strip() if found.returncode == 0 else None


def backup_docker(docker, state, dest, keep_containers=False):
    saved = read(state/"guest.json")
    machine = str(uuid.UUID(saved["machine"]))
    name, image, platform = docker_name(saved), saved["image"], saved["platform"]
    disk = docker_volume(saved)
    label = f"org.orcaos.{slot(state)}.uid"
    require(not running(docker, name), "Shut the VM down first: run sudo poweroff in the guest.")
    present = vm_files(state, DOCKER_HOST, DOCKER_HOST_OPTIONAL)
    volume = volume_info(docker, disk)
    require(volume is not None, f"The Docker volume {disk} with this VM's disk is missing on this engine. "
            "Nothing to back up. Check your Docker context.")
    require(owned_volume(volume, disk, label, image),
            f"The Docker volume {disk} does not belong to this VM. Nothing was backed up.")
    require(image_platform(docker, image) == image+" "+platform,
            "This VM's Docker image is missing or changed. Start the VM once to reload it, then retry.")
    public = public_key((state/"identity.pub").read_text())
    identity(state)
    folder = new_folder(dest)
    try:
        files = {"host/"+n: copy_file(state/n, folder/"host"/n) for n in present}
        print("Saving the guest disk from the Docker volume.", flush=True)
        with (folder/"volume.tar").open("xb") as out:
            sp.run([*docker, "run", *helper(name, "backup", keep_containers), *SECURE,
                    "-v", disk+":/state:ro", "--entrypoint", "tar",
                    image, "-C", "/state", "--exclude=guest/qmp.sock", "-cSf", "-", *VOLUME_DIRS], stdin=sp.DEVNULL, stdout=out, check=True)
            out.flush()
            os.fsync(out.fileno())
        # docker run creates a missing volume. The same volume must still be there.
        after = volume_info(docker, disk)
        require(after is not None and after.get("CreatedAt") == volume.get("CreatedAt"),
                f"The Docker volume {disk} changed during the backup.")
        check_volume(folder/"volume.tar", machine, public)
        files["volume.tar"] = digest(folder/"volume.tar")
        print("Saving the Docker image. This can take a few minutes.", flush=True)
        sp.run([*docker, "save", "-o", str(folder/"image.tar"), image], stdin=sp.DEVNULL, check=True)
        require(image in image_ids(folder/"image.tar"), "The saved Docker image does not match this VM.")
        files["image.tar"] = digest(folder/"image.tar")
        write_manifest(folder, dict(orcaos_backup=FORMAT, format="docker", slot=slot(state), machine=machine,
                                    docker_name=name, image=image, platform=platform, created=int(time.time())), files)
    except BaseException:
        shutil.rmtree(folder)
        raise
    return folder


def empty_destination(state):
    require(vacant(state), f"{state} is not empty. Restore into a new VM folder: "
            "use --name NAME, or move the old folder aside first.")


def check_preset(slot_name, receipt):
    found = preset(receipt)
    require(slot_name not in ("developer", "minimal") or slot_name == found,
            f"This backup holds a {found} VM. Restore it with --profile {found} or with --name NAME.")


# The private folder a retry moves an interrupted attempt's leftovers into.
SET_ASIDE = re.compile("set-aside-[0-9a-f]{32}")
# Markers this process wrote, by path: (device, inode, bytes). retire() unlinks only these.
WRITTEN = {}


def vacant(state, *ignored):
    """True when a VM folder holds nothing but set-aside folders and the names in ignored."""
    return all(SET_ASIDE.fullmatch(name) or name in ignored for name in os.listdir(state))


def move_aside(path):
    """The command that moves path out of its VM folder, for a refusal message. The
    destination is new, and mv -n never replaces anything."""
    kept = Path.home().resolve()/f"orcaos-kept-{uuid.uuid4().hex[:12]}-{path.name.lstrip('.')}"
    return f"mv -n {shlex.quote(str(path))} {shlex.quote(str(kept))}"


def set_aside(state, names, what, *, destination=None):
    """Rename names, in this order, from the VM folder into a new private folder there and
    return it. Nothing is deleted, copied, overwritten or moved back. If a rename fails,
    stop at once and say where every entry is now."""
    while True:
        aside = destination or state/("set-aside-"+uuid.uuid4().hex)
        try:
            os.mkdir(aside, 0o700)
            break
        except FileExistsError:
            if destination:
                raise
            continue
        except OSError as error:
            raise ValueError(f"OrcaOS could not make {aside} to set aside what {what} left: {error.strerror}. "
                             "Nothing was changed.") from None
    for done, name in enumerate(names):
        where = [str(aside/n) for n in names[:done]] + [str(state/n) for n in names[done:]]
        try:
            os.rename(state/name, aside/name)
        except OSError as error:
            failed = state/name
            raise ValueError(f"OrcaOS could not set aside {failed}: {error.strerror}. It stopped there and "
                             "deleted nothing. What the earlier attempt left is now at: " + ", ".join(where) +
                             f". Move these out of {state} by hand with mv -n, then repeat the same command.") from None
        except BaseException:
            # Interrupted, for example by Ctrl+C: name where everything is, then stop.
            print("Stopped while setting aside. Nothing was deleted. What the earlier attempt left is now "
                  "at: " + ", ".join(where), file=sys.stderr, flush=True)
            raise
    fd = os.open(state, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    if destination:
        return aside
    print(f"{what[0].upper()+what[1:]} left files in {state}. They are now in {aside}, unchanged. "
          "Nothing was deleted. Delete that folder yourself once the VM works.", flush=True)
    return aside


def write_own(path, data, replace=False):
    """Write a small private file OrcaOS made, and remember it for retire(). Unless replace,
    the first write of a path in this process refuses to replace anything already there."""
    require(replace or str(path) in WRITTEN or not os.path.lexists(path),
            f"{path} already exists. Nothing was changed. Move it aside with {move_aside(path)}, "
            "then repeat the same command.")
    atomic(path, data, 0o600)
    meta = os.lstat(path)
    WRITTEN[str(path)] = (meta.st_dev, meta.st_ino, data.encode())


def retire(marker):
    """Unlink a marker only when this process wrote it and it is still that same,
    unchanged file. Return whether it did. A marker found on disk is never unlinked."""
    written = WRITTEN.pop(str(marker), None)
    if written is None:
        return False
    try:
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(stream.fileno())
        same = stat.S_ISREG(meta.st_mode) and (meta.st_dev, meta.st_ino) == written[:2] and \
            stream.read(len(written[2])+1) == written[2]
    if same:
        os.unlink(marker)
    return same


class Journal:
    """What an OrcaOS step creates or moves into a VM folder, recorded before it does so.

    A first start or restore that stops abruptly leaves its marker file, which
    holds this record. A retry never deletes, overwrites or moves back
    anything it left: check() confirms that every entry in the folder is one
    the record names, of the recorded kind, on the folder's own file system,
    and set_aside() then renames those entries and the marker into a new
    private folder. When check() finds anything else, nothing is changed and
    the message names the path and a command that moves it aside.
    """

    def __init__(self, state, marker, record=None):
        self.state, self.marker = state, state/marker
        self.record = dict(record) if record is not None else dict(attempt=uuid.uuid4().hex)
        self.record.setdefault("entries", {})

    def save(self):
        write_own(self.marker, json.dumps(self.record, sort_keys=True)+"\n")

    def plan(self, name, kind):
        """Record an entry before creating it or moving it in."""
        require(kind in ("dir", "file") and "/" not in name and name != self.marker.name
                and not SET_ASIDE.fullmatch(name), "Invalid journal entry.")
        self.record["entries"][name] = dict(kind=kind)
        self.save()

    def check(self, what):
        """Return the recorded entries to set aside. Refuse, changing nothing, at anything else."""
        entries = self.record.get("entries")
        require(isinstance(entries, dict), f"{self.marker} is not a record this OrcaOS can read. Nothing was "
                f"changed. Move the folder aside with {move_aside(self.state)}, then repeat the same command.")
        device = os.lstat(self.state).st_dev
        found = []
        for name in sorted(os.listdir(self.state)):
            if name == self.marker.name or SET_ASIDE.fullmatch(name):
                continue
            path = self.state/name
            entry = entries.get(name)
            meta = os.lstat(path)
            kind = "dir" if stat.S_ISDIR(meta.st_mode) else "file" if stat.S_ISREG(meta.st_mode) else None
            problem = (f"{path} was not made by {what}." if not isinstance(entry, dict) else
                       f"{path} is not the {entry.get('kind')} {what} made." if kind != entry.get("kind") else
                       f"{path} is on another file system, so OrcaOS cannot set it aside by renaming it."
                       if meta.st_dev != device else None)
            if problem:
                raise ValueError(f"{problem} Nothing was changed. Move it aside with {move_aside(path)}, "
                                 "then repeat the same command.")
            found.append(name)
        return found

    def set_aside(self, names, what):
        """Set aside names, then the marker, see set_aside()."""
        return set_aside(self.state, [*names, self.marker.name], what)


def resume_restore(state):
    """Set aside what a restore that stopped abruptly left in its VM folder, so the
    same command can run again. The caller holds the folder's lock and has
    checked for conflicting volumes.

    The restore recorded its staging folder and every VM file before it made
    or moved it, see Journal. Those and the marker are renamed, unchanged,
    into a new private set-aside folder. Nothing is deleted. Anything else
    stops the retry before anything changes.
    """
    marker = state/RESTORING
    if not os.path.lexists(marker):
        return
    journal = Journal(state, RESTORING, read(regular_file(state, RESTORING)))
    journal.set_aside(journal.check("the unfinished restore"), "the unfinished restore")
    print("Restoring again.", flush=True)


def restore_target(docker, state, name, image, label, record):
    """Only an unfinished restore can account for an existing volume. Keep every
    such volume untouched and pick a fresh name, even on repeated interruptions."""
    earlier = {}
    marker = regular_file(state, RESTORING)
    if marker:
        previous = read(marker)
        if (previous.get("image") == image and previous.get("label") == label
                and previous.get("backup") in (None, record["files"]["volume.tar"])
                and previous.get("volume", "").partition(".retry-")[0] == name):
            earlier.update(previous.get("earlier", {}))
            earlier[previous["volume"]] = previous.get("attempt")
    retries = sp.check_output([*docker, "volume", "ls", "-q", "--filter", f"label={RETRY_LABEL}={name}"],
                              text=True).splitlines()
    for disk in (name, *retries):
        volume = volume_info(docker, disk)
        if volume is None:
            continue
        attempt = earlier.get(disk)
        require(re.fullmatch("[0-9a-f]{32}", attempt or "") and owned_volume(volume, disk, label, image)
                and volume["Labels"].get(RESTORE_LABEL) == attempt, volume_conflict(disk))
        print(f"Leaving the unfinished restore's Docker volume {disk} untouched.", flush=True)
    disk = name if not earlier else f"{name}.retry-{len(earlier)}"
    if earlier:
        require(volume_info(docker, disk) is None, volume_conflict(disk))
        print(f"Restoring into a new Docker volume {disk}.", flush=True)
    return disk, earlier


def volume_conflict(name):
    return (
            f"The Docker volume {name} already exists on this engine. It holds this VM's disk: the original VM's, "
            "or what an interrupted restore of it left. Nothing was changed. See it with docker volume inspect "
            f"{name}. Never run two copies of one VM: if the original VM still uses it, start that VM with the "
            "usual command. A restore, also with --name, uses the VM's own volume name, so it cannot run beside "
            "the original on the same engine: restore on another engine, or only after the original VM is gone. "
            "To keep the volume, leave it and restore on another engine. To discard it, run docker volume rm "
            f"{name}, then repeat the same command.")


def commit(staging, state, names, journal):
    """Move staged host files and folders into the empty VM folder. guest.json goes
    last: without it the starter never uses a half-restored VM. Each is recorded
    in the journal before it moves. The marker is retired at once, before any
    guest can run. If a move fails, what moved stays and a retry sets it aside."""
    for name in sorted(names, key=lambda n: n == "guest.json"):
        source = staging/"host"/name
        require(not os.path.lexists(state/name), f"{state/name} appeared during the restore. Nothing was "
                "replaced. Repeat the same command to set aside what the restore left.")
        journal.plan(name, "dir" if source.is_dir() else "file")
        os.rename(source, state/name)
    retire(journal.marker)
    fd = os.open(state, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def new_staging(journal, record):
    """Record, then make, the private folder a restore copies the backup into."""
    name = ".restore-"+uuid.uuid4().hex
    journal.plan(name, "dir")
    (journal.state/name).mkdir(mode=0o700)
    return journal.state/name


def docker_names(record):
    """The tag and image ID a Docker backup's VM uses."""
    image = record.get("image")
    require(isinstance(image, str) and re.fullmatch("sha256:[0-9a-f]{64}", image), "Invalid backup manifest.")
    return docker_name(record), image


def tag_target(docker, tag):
    """The image ID a Docker tag names, or None when Docker says there is no such image."""
    found = sp.run([*docker, "image", "inspect", "--format", "{{.Id}}", tag], stdin=sp.DEVNULL, stdout=sp.PIPE,
                   stderr=sp.PIPE, text=True)
    if found.returncode:
        require("no such image" in found.stderr.lower(), f"Docker could not say which image the tag {tag} "
                f"names: {found.stderr.strip()[:200]} Nothing was changed. Check the Docker engine, then repeat "
                "the same command.")
        return None
    target = found.stdout.strip()
    require(re.fullmatch("sha256:[0-9a-f]{64}", target), f"Docker gave an unclear answer for the tag {tag}. "
            "Nothing was changed. Check the Docker engine, then repeat the same command.")
    return target


def check_tag(docker, tag, image, images=None):
    """True when tag names image (or one of images), False when there is no such tag.
    Refuse a tag that names another image."""
    target = tag_target(docker, tag)
    require(target is None or target == image or target in (images or ()),
            f"The Docker tag {tag} names another image than this VM's. Nothing was changed. To keep that image, "
            f"give it another name with docker image tag {tag} NEW-NAME, then free the tag with docker image rm "
            f"{tag}, then repeat the same command.")
    return target is not None


def claim_tag(docker, tag, image):
    """Point a new tag at image, or reuse one that already does. Never move a tag that names another image."""
    if not check_tag(docker, tag, image):
        sp.run([*docker, "image", "tag", image, tag], stdin=sp.DEVNULL, check=True)


def restore_docker(docker, platform, state, source, label, slot_name=None, record=None, keep_containers=False):
    record = check_backup(source, record or read_manifest(source))
    require(record["format"] == "docker", "This is a QCOW2 backup. Restore it on a Linux host without Docker.")
    require(record["platform"] == platform,
            f"This backup is for {record['platform']} Docker engines, but this engine is {platform}.")
    machine = str(uuid.UUID(record["machine"]))
    name, image = docker_names(record)
    check_tag(docker, name, image)
    disk, earlier = restore_target(docker, state, name, image, label, record)
    resume_restore(state)
    empty_destination(state)
    attempt = uuid.uuid4().hex
    journal = Journal(state, RESTORING, dict(attempt=attempt, volume=disk, label=label, image=image,
                                             earlier=earlier, backup=record["files"]["volume.tar"]))
    staging = new_staging(journal, record)
    committed = volume_step = False
    try:
        stage(source, record, staging)
        saved = read(staging/"host/guest.json")
        require(saved["machine"] == machine and saved["image"] == image and saved["platform"] == platform
                and docker_name(saved) == name,
                "Invalid backup manifest.")
        check_preset(slot_name or slot(state), saved)
        public = public_key((staging/"host/identity.pub").read_text())
        identity(staging/"host")
        check_volume(staging/"volume.tar", machine, public)
        require(image in image_ids(staging/"image.tar"), "The image in the backup does not match its manifest.")
        # A backup saves the image by ID, so loading it moves no tag. Never load one that names a tag.
        require(not archive_tags(staging/"image.tar"), "The image in the backup names a Docker tag, and loading "
                "it would move that tag. This is not a backup OrcaOS made. Nothing was loaded.")
        if image_platform(docker, image) is None:
            print("Loading the Docker image from the backup.", flush=True)
            sp.run([*docker, "load", "-i", str(staging/"image.tar")], stdin=sp.DEVNULL, stdout=sp.DEVNULL,
                   check=True)
        require(image_platform(docker, image) == image+" "+platform,
                "The image in the backup does not match its manifest.")
        claim_tag(docker, name, image)
        extra = ["--label", f"{RETRY_LABEL}={name}"] if disk != name else []
        volume_step = True
        sp.run([*docker, "volume", "create", "--label", f"{label}={os.getuid()}", "--label",
                "org.orcaos.image="+image, "--label", f"{RESTORE_LABEL}={attempt}", *extra, disk],
               stdin=sp.DEVNULL, stdout=sp.DEVNULL, check=True)
        volume = volume_info(docker, disk)
        # volume create returns an existing volume of the same name unchanged.
        require(volume is not None and owned_volume(volume, disk, label, image)
                and volume["Labels"].get(RESTORE_LABEL) == attempt,
                f"Another Docker volume named {disk} appeared during the restore. Nothing was replaced.")
        print("Restoring the guest disk into a new Docker volume.", flush=True)
        with (staging/"volume.tar").open("rb") as stream:
            sp.run([*docker, "run", *helper(disk, "restore", keep_containers), "-i", *SECURE,
                    "-v", disk+":/state", "--entrypoint", "tar",
                    image, "-C", "/state", "--no-same-owner", "-xpSf", "-"], stdin=stream, stdout=sp.DEVNULL,
                   check=True)
        if disk != name or "volume" in saved:
            saved["volume"] = disk
            atomic(staging/"host/guest.json", saved, 0o600)
        commit(staging, state, [n for n in (*DOCKER_HOST, *DOCKER_HOST_OPTIONAL) if (staging/"host"/n).exists()],
               journal)
        committed = True
    finally:
        # Keep the attempt ID for the retry once a Docker volume may exist.
        shutil.rmtree(staging, ignore_errors=True)
        if not committed and not earlier and not volume_step and vacant(state, RESTORING):
            retire(journal.marker)
        if not committed and volume_step:
            print(f"The restore stopped. OrcaOS removed no Docker volume: if {disk} exists, it stays as it "
                  f"is. See it with docker volume inspect {disk}.", file=sys.stderr, flush=True)
    keep(docker, name, image, disk)
    return machine


def qcow2_identity(folder, receipt):
    """Check a QCOW2 VM's files against each other. Return the base path its disk names."""
    record = receipt.get("download") or {}
    require(record.get("format") == "qcow2", "Invalid VM receipt.")
    guest = folder/"qemu/guest"
    base = digest(folder/"base.qcow2")
    lines = (guest/"base").read_text().splitlines()
    require(record.get("sha256") == base and len(lines) == 2 and lines[0] == base,
            "The VM's disk does not belong to its base image.")
    uuid.UUID((guest/"uuid").read_text().strip())
    identity(guest)
    # The hashes in a backup only prove a copy matches what was read: read the files themselves.
    check_path(guest/"disk.qcow2", "disk", lines[1])
    check_path(guest/"efi", "efi")
    return lines[1]


def backup_qcow2(state, dest):
    receipt = read(state/"guest.json")
    require((receipt.get("download") or {}).get("format") == "qcow2", "Invalid VM receipt.")
    qemu = state/"qemu"
    require(os.path.lexists(qemu) and stat.S_ISDIR(os.lstat(qemu).st_mode),
            f"The VM in {state} is incomplete: qemu/guest is missing.")
    # vm/launch.py holds this lock while QEMU runs, even if the starter has gone.
    lock = os.open(qemu, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("The VM is open. Shut it down with sudo poweroff in the guest, then retry.") from None
        present = vm_files(state, QCOW2_HOST, QCOW2_HOST_OPTIONAL)
        require(qcow2_identity(state, receipt) == str(state/"base.qcow2"),
                "The VM's disk does not belong to its base image.")
        folder = new_folder(dest)
        try:
            files = {"host/"+n: copy_file(state/n, folder/"host"/n) for n in present}
            require(files["host/base.qcow2"] == receipt["download"]["sha256"],
                    "The base image changed during the backup.")
            # Check the copies too: they are what the backup holds.
            check_path(folder/"host/qemu/guest/disk.qcow2", "disk", str(state/"base.qcow2"))
            check_path(folder/"host/qemu/guest/efi", "efi")
            write_manifest(folder, dict(orcaos_backup=FORMAT, format="qcow2", slot=slot(state), path=str(state),
                                        arch=receipt["download"].get("arch", "amd64"),
                                        created=int(time.time())), files)
        except BaseException:
            shutil.rmtree(folder)
            raise
    finally:
        os.close(lock)
    return folder


def restore_qcow2(state, source, slot_name=None, record=None):
    record = check_backup(source, record or read_manifest(source))
    require(record["format"] == "qcow2", "This is a Docker backup. Restore it with a Docker engine.")
    empty_destination(state)
    journal = Journal(state, RESTORING)
    staging = new_staging(journal, record)
    try:
        stage(source, record, staging)
        host = staging/"host"
        receipt = read(host/"guest.json")
        check_preset(slot_name or slot(state), receipt)
        old = qcow2_identity(host, receipt)
        guest = host/"qemu/guest"
        base = state/"base.qcow2"
        if old != str(base):
            # The overlay and its identity record name the base by absolute path.
            sp.run(["qemu-img", "rebase", "-u", "-f", "qcow2", "-F", "qcow2", "-b", str(base),
                    str(guest/"disk.qcow2")], stdin=sp.DEVNULL, check=True)
            atomic(guest/"base", receipt["download"]["sha256"]+"\n"+str(base)+"\n", 0o600)
        os.chmod(host/"base.qcow2", 0o400)
        commit(staging, state, ["qemu", "base.qcow2", "guest.json",
                                *(["memory.json"] if (host/"memory.json").exists() else [])], journal)
    finally:
        # This run's own copy of the backup.
        shutil.rmtree(staging, ignore_errors=True)
        if vacant(state, RESTORING):
            retire(journal.marker)
    return state
