"""Upgrade a starter-managed VM while keeping its old storage and SSH receipts together."""
from contextlib import ExitStack
import fcntl
import hashlib
import io
import json
import os
import subprocess as sp
import tarfile
import time
import urllib.error
import urllib.request
import uuid

from orcaos import migration, release
from orcaos.common import ROOT, atomic, copy_stream, read, require, sha, unique
from . import backup, downloads
from .launch import STOP_TIMEOUT
from .release import available
from .prebuilt import engine, private, regular


def workspace(state):
    return state.with_name(state.name+".upgrading")


def status(version):
    migration.number(version)
    url = "https://api.github.com/repos/rolottr/orca-os/releases/tags/"+version
    try:
        with urllib.request.urlopen(url, timeout=30) as reply:
            return json.loads(reply.read(2 << 20), object_pairs_hook=unique)
    except urllib.error.HTTPError as error:
        if error.code in (403, 429):
            raise ValueError("GitHub's API rate limit for this address is reached, so the publication of "
                             f"OrcaOS {version} cannot be confirmed. Retry in an hour.") from None
        raise ValueError(f"Cannot confirm publication of OrcaOS {version}. Check for withdrawal and retry.") from None
    except (OSError, ValueError):
        raise ValueError(f"Cannot confirm publication of OrcaOS {version}. Check for withdrawal and retry.") from None


def published(record, version, files):
    reason = f"OrcaOS {version} is unpublished, withdrawn or its release files changed."
    require(record.get("tag_name") == version and record.get("published_at")
            and available(record), reason)
    for name, digest in files.items():
        found = [item for item in record["assets"] if item["name"] == name]
        require(len(found) == 1 and found[0]["state"] == "uploaded"
                and found[0]["digest"] == "sha256:"+digest, reason)


def target(download, kit, digest):
    """Read policy and pins from one verified snapshot of the new kit, never the saved VM."""
    info = download["info"]
    arch = info["arch"]
    name = downloads.release_names(kit[:12], info["preset"], "linux/"+arch, arch)[1]
    archive = download["path"].with_name(name)
    downloads.check_file(archive)
    expected = downloads.expected_digest(archive, download["sums"])
    with archive.open("rb") as stream:
        data = stream.read((32 << 20)+1)
    require(len(data) <= 32 << 20 and hashlib.sha256(data).hexdigest() == expected,
            "The new installer kit failed verification.")
    version = (ROOT/"release/VERSION").read_text().strip()
    published(status(version), version, {info["file"]: digest, name: expected})
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as source:
            def content(path):
                item = source.getmember(path)
                require(item.isfile() and item.size <= 4 << 20, "Invalid installer kit entry.")
                return source.extractfile(item).read()

            require(content("REVISION").decode().strip() == kit and
                    content("release/VERSION").decode().strip() == version, "Installer kit revision mismatch.")
            return release.bundle(kit, arch, content), content("orcaos/migration.py")
    except tarfile.TarError:
        raise ValueError("Invalid installer kit archive.") from None


def describe(state, work, plan):
    print(f"Interrupted upgrade to {plan['file']} ({plan['kit'][:12]}). Upgrade files in {work}.", flush=True)
    if os.path.lexists(work/"state.tar"):
        print(f"Private {'completed' if plan.get('archive') else 'partial'} export at {work/'state.tar'}.",
              flush=True)
    for label, record in (("Original", plan["original"]), ("Replacement", None)):
        if record is None:
            for name in ("guest.json", "initializing.json"):
                if (state/name).exists():
                    record = read(regular(state/name))
                    break
            if not record or record == plan["original"]:
                continue
        folder = work/"fallback"/state.name if label == "Original" else state
        folder = folder if folder.exists() else state
        storage = "Docker volume "+volume(record) if volume(record) else "QCOW2 disk"
        print(f"{label} {storage}, files in {folder}.", flush=True)


def check_pending(state):
    work = workspace(state)
    if os.path.lexists(work):
        private(work)
        mutex = os.open(work, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(mutex, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("An upgrade is running. Wait for it to finish.") from None
        finally:
            os.close(mutex)
        plan = work/"plan.json"
        if os.path.lexists(plan):
            record = read(regular(plan))
            describe(state, work, record)
            require(not record.get("archive"),
                    "Upgrade unfinished. Repeat the same --upgrade command.")


def attach(docker, name, shell, state, action):
    """The starter died, but the verified VM container is still running."""
    shell(docker, name, state, action)
    deadline = time.monotonic()+STOP_TIMEOUT
    while backup.running(docker, name):
        require(time.monotonic() < deadline, "Waiting for Docker shutdown. Repeat --upgrade when stopped.")
        time.sleep(2)


def boot(action, launch):
    """Wait for the starter to confirm shutdown even when the SSH operation failed."""
    errors = []
    opened = False

    def session(options):
        nonlocal opened
        ssh = [*options, "-T", "orca@127.0.0.1"]
        try:
            require(not opened, "Unexpected guest reboot during upgrade.")
            opened = True
            action(ssh)
        except Exception as error:
            errors.append(error)
        finally:
            sp.run([*ssh, "sudo -n systemctl --no-block poweroff"], stdin=sp.DEVNULL, check=True)

    launch(session)
    require(opened, "Upgrade stopped before SSH was ready.")
    if errors:
        raise errors[0]


def transfer(ssh, work, plan, pins, exporter):
    # The first two releases have no export command. Run the new kit's exporter
    # directly from stdin, with the old guest's guard and service helpers.
    script = exporter
    python = [*ssh, "sudo -n /usr/bin/python3 -I -B -"]
    probe = script + b'\nguard()\nprint(json.dumps(dict(stamp(), arch=ARCH)))\n'
    old = json.loads(sp.check_output(python, input=probe))
    target_info = json.loads(pins)
    version = target_info["version"]
    require(migration.number(old["version"]) <= migration.number(version),
            f"Cannot upgrade OrcaOS {old['version']} to an older version ({version}).")
    require(old["arch"] == target_info["arch"], "Wrong guest architecture for this download.")
    if old["revision"] == plan["kit"] and not plan.get("in_place"):
        print("Already running this OrcaOS release.", flush=True)
        return
    if plan.get("in_place") or release.compatible(target_info["compatibility"], old["revision"]):
        plan["in_place"] = True
        atomic(work/"plan.json", plan, 0o600)
        digest = hashlib.sha256(pins).hexdigest()
        print("Updating the existing VM's tool and Ubuntu pins.", flush=True)
        sp.run([*ssh, "sudo -n /usr/local/bin/orcaos update release --sha256 "+digest], input=pins, check=True)
        return
    print("Exporting user state. "+migration.NOTICE, flush=True)
    file = work/"state.tar"
    if os.path.lexists(file):
        backup.set_aside(work, [file.name], "an interrupted export")
    with file.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        command = script+b"\nexport(sys.stdout.buffer, shutdown=True)\n"
        # The guest reads the whole script before it writes anything, so it can be sent first.
        proc = sp.Popen(python, stdin=sp.PIPE, stdout=sp.PIPE)
        proc.stdin.write(command)
        proc.stdin.close()
        copy_stream(proc.stdout, out, "Exported")
        proc.stdout.close()
        if proc.wait():
            raise sp.CalledProcessError(proc.returncode, python)
        os.fsync(out.fileno())
        require(out.tell() > 0, "Empty guest export.")
    plan["archive"] = sha(file)


def import_guest(ssh, archive):
    command = [*ssh, "sudo -n /usr/local/bin/orcaos import -"]
    with archive.open("rb") as source:
        proc = sp.Popen(command, stdin=sp.PIPE)
        try:
            copy_stream(source, proc.stdin, "Imported")
        finally:
            proc.stdin.close()
        if proc.wait():
            raise sp.CalledProcessError(proc.returncode, command)


def volume(record):
    if "machine" in record:
        return backup.docker_volume(record)


def fallback_volumes(docker, state, saved, original):
    """Only recorded former VMs may share the slot's Docker ownership label."""
    names = set()

    def include(folder, record):
        disk = volume(record)
        if not disk:
            return
        names.add(disk)
        if ".retry-" not in disk:
            return
        # A successful retry leaves earlier restore attempts beside the disk.
        label = f"org.orcaos.{backup.slot(state)}.uid"
        for marker in folder.glob("set-aside-*/"+backup.RESTORING):
            if not backup.SET_ASIDE.fullmatch(marker.parent.name):
                continue
            private(marker.parent)
            attempt = read(regular(marker))
            previous = attempt.get("volume", "")
            if (previous.partition(".retry-")[0] != backup.docker_name(record)
                    or attempt.get("image") != record["image"] or attempt.get("label") != label):
                continue
            info = backup.volume_info(docker, previous)
            if info and backup.owned_volume(info, previous, label, record["image"]) and (
                    info["Labels"].get(backup.RESTORE_LABEL) == attempt["attempt"]):
                names.add(previous)

    include(saved, original)
    for kept in state.parent.glob(state.name+".previous-*"):
        receipt = kept/"fallback"/state.name/"guest.json"
        if receipt.exists():
            private(kept)
            include(receipt.parent, read(regular(receipt)))
    return names


def run(state, lock, download, start, direct, resume_creation, set_aside_markers, *, keep=False):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError("Close other sessions and shut the VM down with sudo poweroff before upgrading.") from None
    work = workspace(state)
    info = download["info"]
    kit = downloads.kit_revision()
    downloads.same_release(info, kit)
    slot = backup.slot(state)
    marker = work/"plan.json"
    if info["format"] == "docker":
        require(engine()[1] == info["platform"], "Use the download matching this Docker engine.")
    else:
        downloads.host_ready(info["arch"])
    if not os.path.lexists(work):
        require((state/"guest.json").exists(), f"No saved VM to upgrade in {state}.")
        backup.new_folder(work)
    private(work)
    with ExitStack() as stack:
        mutex = os.open(work, os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, mutex)
        fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(marker):
            plan = read(regular(marker))
            describe(state, work, plan)
            require(plan["kit"] == kit and plan["file"] == info["file"],
                    "Resume the unfinished upgrade with its original kit and download.")
        else:
            require(not any(work.iterdir()) and not (state/"initializing.json").exists(),
                    "Incomplete VM or unrecognized upgrade folder. Keep the original files together.")
            saved = read(regular(state/"guest.json"))
            require(backup.preset(saved) == info["preset"], "Use the same profile as the saved VM.")
            source = saved.get("download") or saved.get("prebuilt", {}).get("build", {})
            require(source.get("arch", "amd64") == info["arch"], "Use the same architecture as the saved VM.")
            digest = downloads.verify(download["path"], download["sums"])
            plan = dict(kit=kit, file=info["file"], digest=digest, original=saved)
        pins, exporter = target(download, kit, plan["digest"])
        if not os.path.lexists(marker):
            atomic(marker, plan, 0o600)
        original = plan["original"]
        saved = work/"fallback"/state.name
        if not plan.get("archive"):
            require(read(regular(state/"guest.json")) == original, "The original VM changed during upgrade.")
            print("Starting the existing VM to check compatibility.", flush=True)
            def old(action):
                if original.get("download", {}).get("format") == "qcow2":
                    return direct(state, None, lock, action)
                docker, platform = engine()
                set_aside_markers(state)
                start(docker, platform, state, slot, None, None, None, False, lock, keep=keep, action=action)
            boot(lambda ssh: transfer(ssh, work, plan, pins, exporter), old)
            if not plan.get("archive"):
                finish(work, state)
                return
            atomic(marker, plan, 0o600)

        archive = regular(work/"state.tar")
        require(sha(archive) == plan["archive"], "The private migration archive changed. Keep the original VM.")
        if not os.path.lexists(saved):
            require(read(regular(state/"guest.json")) == original, "The original receipt changed.")
            if os.path.lexists(saved.parent):
                require(not any(saved.parent.iterdir()), "Unexpected files in fallback folder.")
                backup.set_aside(work, ["fallback"], "an interrupted upgrade")
            backup.set_aside(state.parent, [state.name], "the previous VM", destination=saved.parent)
            state.mkdir(mode=0o700)
        require(read(regular(saved/"guest.json")) == original, "Original VM receipt mismatch.")
        print(f"Fallback kept at {saved}. "+(f"Docker volume {volume(original)}." if volume(original) else ""),
              flush=True)
        new_lock = (os.dup(lock) if os.path.samestat(state.stat(), os.fstat(lock)) else
                    os.open(state, os.O_DIRECTORY | os.O_NOFOLLOW))
        try:
            fcntl.flock(new_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            def new(action):
                retried = resume_creation(state, new_lock, lambda: engine()[0])
                fresh = backup.vacant(state)
                if not fresh:
                    path = state/("guest.json" if (state/"guest.json").exists() else "initializing.json")
                    receipt = read(regular(path))
                    require(receipt.get("download") == dict(info, sha256=plan["digest"]) and
                            (not volume(original) or volume(receipt) != volume(original)),
                            "Unexpected VM in the destination. Nothing was imported.")
                # Bind the actual private copy to the published digest already checked.
                download["verified"] = dict(file=plan["file"], sha256=plan["digest"])
                if info["format"] == "qcow2":
                    return direct(state, download, new_lock, action)
                docker, platform = engine()
                set_aside_markers(state)
                start(docker, platform, state, slot, None, None, None, fresh, new_lock, download, retried,
                      keep=keep, action=action, fallbacks=fallback_volumes(docker, state, saved, original))
            boot(lambda ssh: import_guest(ssh, archive), new)
            # Keep the guest RAM chosen with --memory for the upgraded VM.
            memory = saved/downloads.MEMORY_FILE
            if os.path.lexists(memory) and not os.path.lexists(state/downloads.MEMORY_FILE):
                atomic(state/downloads.MEMORY_FILE, read(regular(memory)), 0o600)
            finish(work, state)
        finally:
            os.close(new_lock)


def finish(work, state):
    kept = state.with_name(state.name+".previous-"+uuid.uuid4().hex)
    work.rename(kept)
    if (kept/"fallback").exists():
        print(f"Old VM and private archive kept in {kept}. Keep the old VM stopped.", flush=True)
    print("Upgrade complete. Start the VM with its usual name, without --upgrade or --download.", flush=True)
