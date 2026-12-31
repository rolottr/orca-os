"""Back up and restore Docker and QCOW2 VMs through bin/orcaos-start, and survive Docker prunes.

Each test runs the real starter (parser, main(), backup and restore code) on
a private terminal. Only docker, ssh, qemu-img and, for QCOW2, the host's
QEMU are replaced. Review findings 3, 4, 5 and 20.
"""
import base64
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid
from unittest.mock import patch

from vm import backup, downloads
from tests.support import Starter, docker_archive

REV12 = downloads.kit_revision()[:12]
DOCKER = f"orcaos-{REV12}-amd64-minimal.docker.tar.gz"
QCOW2 = f"orcaos-{REV12}-amd64-minimal.qcow2"


def tar_bytes(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for name, data in files:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif isinstance(data, tuple):
                info.type, info.linkname = data
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


def members(path):
    with tarfile.open(path) as archive:
        return [(m.name, None if m.isdir() else archive.extractfile(m).read()) for m in archive]


def cut_copies(data):
    """A disk or firmware file emptied or cut short, as a full disk or a killed copy leaves it."""
    return (("empty", b""), ("truncated", data[:len(data)//2]), ("last byte lost", data[:-1]))


DAMAGE = "is empty or damaged"
GUEST_FILES = (("guest/disk.qcow2", "disk.qcow2"), ("guest/efi", "efi"))


def rehash(folder):
    """Rewrite a backup's manifest so its hashes match its files, as anyone who can write it could."""
    manifest = json.loads((folder/"manifest.json").read_text())
    manifest["files"] = {name: backup.digest(folder/name) for name in manifest["files"] if (folder/name).exists()}
    (folder/"manifest.json").write_text(json.dumps(manifest))


class VMs(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        info = downloads.describe(Path(DOCKER))
        self.starter = Starter(self.root, archive_tag=info["tag"])
        self.docker = self.starter.docker
        archive, self.image, blob = docker_archive("minimal", info["tag"])
        self.docker.register(blob)
        release = self.root/"release"
        release.mkdir()
        sums = []
        for name, data in ((DOCKER, archive), (QCOW2, b"release bytes of "+QCOW2.encode())):
            (release/name).write_bytes(data)
            sums.append(hashlib.sha256((release/name).read_bytes()).hexdigest()+"  "+name+"\n")
        (release/"SHA256SUMS").write_text("".join(sums))
        self.release = release
        self.home = self.starter.home
        self.state = self.home/".orcaos-minimal"
        self.saved = self.root/"saved"

    def ok(self, *args, **kwargs):
        code, out = self.starter.run(*args, **kwargs)
        self.assertEqual(code, 0, out)
        return out

    def fails(self, message, *args, **kwargs):
        code, out = self.starter.run(*args, **kwargs)
        self.assertNotEqual(code, 0, out)
        self.assertIn(message, out)
        return out


class DockerVM(VMs):
    def setUp(self):
        super().setUp()
        self.ok("--download", str(self.release/DOCKER))
        self.machine = json.loads((self.state/"guest.json").read_text())["machine"]
        self.name = "orcaos-"+self.machine

    def lose_everything(self):
        self.docker.edit(lambda data: (data["images"].clear(), data["volumes"].clear(),
                                       data["contents"].clear(), data["containers"].clear()))

    def test_backup_then_restore_on_an_empty_engine(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.assertEqual(self.saved.stat().st_mode & 0o777, 0o700)
        manifest = json.loads((self.saved/"manifest.json").read_text())
        self.assertEqual((manifest["format"], manifest["slot"], manifest["image"]), ("docker", "minimal", self.image))
        self.assertEqual(sorted(manifest["files"]), ["host/guest.json", "host/identity", "host/identity.pub",
                                                     "host/known", "image.tar", "volume.tar"])
        self.assertIn("guest/disk.qcow2", [name for name, _ in members(self.saved/"volume.tar")])
        disk = self.docker.data()["contents"][self.name]

        self.lose_everything()
        out = self.ok("--restore", str(self.saved), "--name", "lab")
        self.assertIn("bin/orcaos-start --name lab", out)
        target = self.home/".orcaos-vm-lab"
        data = self.docker.data()
        self.assertEqual(data["contents"][self.name], disk)
        self.assertEqual(data["images"][self.name], self.image)
        labels = data["volumes"][self.name]["Labels"]
        self.assertEqual(labels["org.orcaos.vm-lab.uid"], str(os.getuid()))
        self.assertIn(backup.RESTORE_LABEL, labels)
        self.assertIn(self.name+"-keep", data["containers"])
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["guest.json", "identity", "identity.pub", "known"])
        for name in ("guest.json", "identity", "identity.pub", "known"):
            self.assertEqual((target/name).read_bytes(), (self.state/name).read_bytes())
            self.assertEqual((target/name).stat().st_mode & 0o777, 0o600)
        # The restored VM starts from its own receipts and volume.
        self.ok("--name", "lab")
        self.assertEqual(len(self.docker.data()["runs"]), 2)

    def test_backup_refuses_a_missing_or_foreign_volume(self):
        # Before: docker run created an empty volume and the backup succeeded with no disk.
        self.docker.edit(lambda data: (data["volumes"].clear(), data["contents"].clear()))
        self.fails("is missing on this engine", "--backup", str(self.saved), "--profile", "minimal")
        self.assertFalse(self.saved.exists())
        self.assertEqual(self.docker.data()["volumes"], {})
        self.docker.edit(lambda data: data["volumes"].__setitem__(self.name, {
            "Name": self.name, "Driver": "local", "Options": None, "Labels": {"other": "1"}, "CreatedAt": "1"}))
        self.fails("does not belong to this VM", "--backup", str(self.saved), "--profile", "minimal")
        self.assertFalse(self.saved.exists())

    def test_backup_refuses_an_open_vm_or_an_incomplete_guest(self):
        self.docker.edit(lambda data: data.__setitem__("running", [self.name]))
        self.fails("Shut the VM down", "--backup", str(self.saved), "--profile", "minimal")
        self.docker.edit(lambda data: data.__setitem__("running", []))
        contents = self.docker.data()["contents"][self.name]
        partial = base64.b64encode(tar_bytes([("guest", None), ("guest/uuid", self.machine.encode())])).decode()
        self.docker.edit(lambda data: data["contents"].__setitem__(self.name, partial))
        self.fails("guest volume is incomplete", "--backup", str(self.saved), "--profile", "minimal")
        self.assertFalse(self.saved.exists())
        self.docker.edit(lambda data: data["contents"].__setitem__(self.name, contents))
        (self.state/"identity").unlink()
        self.fails("identity is missing", "--backup", str(self.saved), "--profile", "minimal")
        self.assertFalse(self.saved.exists())

    def restore_refused(self, folder, message):
        self.lose_everything()
        self.fails(message, "--restore", str(folder), "--name", "copy")
        self.assertFalse((self.home/".orcaos-vm-copy").exists())
        self.assertEqual(self.docker.data()["volumes"], {})

    def variant(self, change):
        folder = self.root/("variant-"+change.__name__)
        shutil.copytree(self.saved, folder)
        change(folder)
        return folder

    def test_restore_uses_only_what_the_manifest_describes(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")

        def extra(folder):
            (folder/"host/unlisted").write_text("extra")

        def link(folder):
            (folder/"host/known").unlink()
            (folder/"host/known").symlink_to(self.state/"known")

        def omitted(folder):
            (folder/"image.tar").unlink()
            rehash(folder)

        def damaged(folder):
            with (folder/"volume.tar").open("r+b") as stream:
                stream.seek(700)
                stream.write(b"X")

        def foreign_member(folder):
            files = members(folder/"volume.tar")
            (folder/"volume.tar").write_bytes(tar_bytes(files+[("guest/evil", (tarfile.SYMTYPE, "/etc"))]))
            rehash(folder)

        def other_vm(folder):
            files = [(n, b"00000000-0000-4000-8000-000000000000" if n == "guest/uuid" else d)
                     for n, d in members(folder/"volume.tar")]
            (folder/"volume.tar").write_bytes(tar_bytes(files))
            rehash(folder)
        def named(folder):
            files = members(folder/"image.tar")
            index = json.loads(dict(files)["index.json"])
            index["manifests"][0]["annotations"] = {"io.containerd.image.name": "docker.io/library/python:latest"}
            (folder/"image.tar").write_bytes(tar_bytes([(n, json.dumps(index).encode() if n == "index.json" else d)
                                                       for n, d in files]))
            rehash(folder)
        for change, message in ((extra, "manifest does not list: host/unlisted"),
                                (named, "names a Docker tag, and loading it would move that tag"),
                                (link, "Unexpected link or special file"),
                                (omitted, "does not list the expected files"),
                                (damaged, "volume.tar is missing or damaged"),
                                (foreign_member, "Unexpected entry 'guest/evil'"),
                                (other_vm, "belongs to another VM")):
            with self.subTest(change.__name__):
                self.restore_refused(self.variant(change), message)

    def test_an_empty_or_cut_disk_or_efi_file_fails_backup_and_restore(self):
        # Every other record matches: the same UUID, base, key and names. Only the file is cut.
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        engine = self.docker.state.read_text()
        files = members(self.saved/"volume.tar")
        for member, _ in GUEST_FILES:
            original = dict(files)[member]
            for how, data in cut_copies(original):
                with self.subTest(member, damage=how):
                    self.docker.state.write_text(engine)
                    changed = [(n, data if n == member else d) for n, d in files]
                    damaged = base64.b64encode(tar_bytes(changed)).decode()
                    self.docker.edit(lambda d: d["contents"].__setitem__(self.name, damaged))
                    folder = self.root/"refused"
                    self.fails(DAMAGE, "--backup", str(folder), "--profile", "minimal")
                    self.assertFalse(folder.exists())

                    def cut(folder):
                        (folder/"volume.tar").write_bytes(tar_bytes(changed))
                        rehash(folder)
                    cut.__name__ = f"{member.split('/')[1]}-{how.replace(' ', '-')}"
                    variant = self.variant(cut)
                    self.restore_refused(variant, DAMAGE)
                    self.assertEqual(self.docker.data()["images"], {})
                    shutil.rmtree(variant)

    def test_a_source_built_developer_vm_restores_into_a_named_slot_that_starts(self):
        # The receipt an earlier OrcaOS wrote for a Developer VM built from source: no download record.
        state = self.home/".orcaos-developer"
        self.state.rename(state)
        receipt = json.loads((state/"guest.json").read_text())
        del receipt["download"]
        (state/"guest.json").write_text(json.dumps(receipt))

        def relabel(data):
            labels = data["volumes"][self.name]["Labels"]
            labels["org.orcaos.developer.uid"] = labels.pop("org.orcaos.minimal.uid")
        self.docker.edit(relabel)
        self.ok("--backup", str(self.saved))
        self.lose_everything()
        self.fails("holds a developer VM", "--restore", str(self.saved), "--profile", "minimal")
        self.ok("--restore", str(self.saved), "--name", "restored")
        out = self.ok("--name", "restored")
        self.assertIn("Resuming the original source-built Developer guest", out)

    def test_the_manifest_is_read_once_as_a_small_regular_file(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.lose_everything()
        manifest = self.saved/"manifest.json"
        original = manifest.read_bytes()
        for case in ("fifo", "link", "large"):
            with self.subTest(case):
                manifest.unlink()
                if case == "fifo":
                    os.mkfifo(manifest)
                elif case == "link":
                    (self.root/"elsewhere.json").write_bytes(original)
                    manifest.symlink_to(self.root/"elsewhere.json")
                else:
                    manifest.write_bytes(original[:-1] + b" " * backup.MANIFEST_LIMIT + b"}")
                # A FIFO would block a reader. The restore must fail at once, for any slot.
                for slot in ((), ("--name", "copy"), ("--profile", "minimal")):
                    self.fails("Not an OrcaOS backup", "--restore", str(self.saved), *slot, timeout=20)
                self.assertFalse((self.home/".orcaos-vm-copy").exists())
                manifest.unlink()
                manifest.write_bytes(original)
        # A change to the file after it was read cannot steer the restore: the snapshot is used.
        out = self.ok("--restore", str(self.saved), "--name", "copy", prelude=f"""
            from vm import backup
            real = backup.read_manifest
            def read_manifest(folder):
                record = real(folder)
                (folder/"manifest.json").write_text('{{"orcaos_backup": 1, "format": "qcow2", "slot": "minimal", "files": {{}}}}')
                return record
            backup.read_manifest = read_manifest
            """)
        self.assertIn("--name copy", out)
        self.assertIn(self.name, self.docker.data()["volumes"])

    def test_restore_checks_the_profile_and_never_replaces_a_vm(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.fails("already holds a VM", "--restore", str(self.saved))
        out = self.fails("already exists on this engine", "--restore", str(self.saved), "--name", "copy")
        self.assertIn("also with --name, uses the VM's own volume name, so it cannot run beside the "
                      "original on the same engine", " ".join(out.split()))
        # The volume is lost, for example to docker volume prune -a. The image is kept.
        self.docker.edit(lambda data: (data["volumes"].clear(), data["contents"].clear()))
        self.fails("holds a minimal VM. Restore it with --profile minimal", "--restore", str(self.saved),
                   "--profile", "developer")
        self.assertFalse((self.home/".orcaos-developer").exists())
        self.assertEqual(self.docker.data()["volumes"], {})
        # The documented recovery: move the old folder aside, then restore.
        self.fails("Move "+str(self.state)+" aside", "--profile", "minimal")
        self.state.rename(self.home/"old-minimal")
        self.ok("--restore", str(self.saved))
        self.ok("--profile", "minimal")

    def test_a_failed_import_keeps_its_volume_and_retries_with_a_fresh_one(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.lose_everything()
        self.docker.edit(lambda data: data.__setitem__("fail_import", True))
        out = " ".join(self.fails("could not start", "--restore", str(self.saved), "--name", "copy").split())
        self.assertIn(f"OrcaOS removed no Docker volume: if {self.name} exists, it stays as it is.", out)
        self.assertTrue((self.home/".orcaos-vm-copy/restoring.json").is_file())
        held = self.docker.data()["contents"][self.name]
        self.docker.edit(lambda data: data.__setitem__("fail_import", False))
        out = self.ok("--restore", str(self.saved), "--name", "copy")
        self.assertIn(f"volume {self.name} untouched", out)
        self.assertIn(self.name+".retry-1", self.docker.data()["volumes"])
        self.assertEqual(self.docker.data()["contents"][self.name], held)
        self.ok("--name", "copy")
        self.ok("--backup", str(self.root/"another"), "--name", "copy")

    def test_another_volume_appearing_during_restore_is_untouched(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.lose_everything()
        # Another volume with the same name appears between the check and volume create.
        self.fails("appeared during the restore", "--restore", str(self.saved), "--name", "copy", prelude="""
            import subprocess
            real = subprocess.run
            def run(args, *a, **k):
                if "volume" in args and args[args.index("volume")+1] == "create":
                    real([*args[:args.index("volume")], "volume", "create", "--label", "other=1", args[-1]],
                         stdout=subprocess.DEVNULL)
                return real(args, *a, **k)
            subprocess.run = run
            """)
        self.assertEqual(self.docker.data()["volumes"][self.name]["Labels"], {"other": "1"})
        self.fails("already exists on this engine", "--restore", str(self.saved), "--name", "copy")

    def test_holder_with_another_image_or_mount_is_refused(self):
        holder = self.name+"-keep"
        self.docker.edit(lambda data: data["containers"][holder].__setitem__("Image", "sha256:"+"b"*64))
        self.fails("is not this VM's holder", "--profile", "minimal")
        self.docker.edit(lambda data: data["containers"][holder].update(
            Image=self.image, Mounts=[{"Type": "volume", "Name": "other", "Destination": "/state", "RW": False}]))
        self.fails("is not this VM's holder", "--profile", "minimal")


def set_aside(folder):
    """The one folder a retry set aside in a VM folder."""
    aside, = folder.glob("set-aside-*")
    return aside


# Change a leftover between the interruption and the retry, as a person
# recovering by hand might: replace a file at a recorded name with another
# file, edit one in place, or add a file below a recorded folder.
def replace(path, data, outside):
    """Move the file out of the VM folder, keeping it, and put another at its name."""
    path.rename(Path(tempfile.mkdtemp(dir=outside))/path.name)
    path.write_bytes(data)
    return path


def edit(path, data):
    path.write_bytes(data)
    return path


def add(path, data):
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return path


class InterruptedFirstStart(VMs):
    """A first --download that stops abruptly is retried with the same command."""

    # Stop the starter process at once, as a crash or a closed terminal would,
    # right after the image copy is verified, after the VM's SSH key is made,
    # or after the first key file is moved into the VM folder.
    STOPS = {"verified staging": """
        import os
        from vm import downloads
        original = downloads.verify
        def stop(*args, **kwargs):
            original(*args, **kwargs)
            os._exit(91)
        downloads.verify = stop
        """, "memory probe": """
        import os, subprocess
        real = subprocess.run
        def run(args, *a, **k):
            if "--entrypoint=/usr/bin/grep" in args:
                os._exit(91)
            return real(args, *a, **k)
        subprocess.run = run
        """, "new SSH key": """
        import os, subprocess
        real = subprocess.run
        def run(args, *a, **k):
            if "keygen" in str(args[0]) and "-f" in args:
                real(args, *a, **k)
                os._exit(91)
            return real(args, *a, **k)
        subprocess.run = run
        """, "key checked": """
        import os
        from vm import keys
        real = keys.identity
        def identity(*args, **kwargs):
            real(*args, **kwargs)
            os._exit(91)
        keys.identity = identity
        """}

    def stop_after(self, step):
        return self.STOPS[step]

    def start_over(self):
        shutil.rmtree(self.state, ignore_errors=True)
        self.docker.edit(lambda d: (d["volumes"].clear(), d["contents"].clear(), d["containers"].clear(),
                                    d["runs"].clear(), [d["images"].pop(t) for t in list(d["images"])
                                                        if t.startswith("orcaos-")]))

    def test_the_same_command_finishes_after_an_abrupt_stop(self):
        args = ("--download", str(self.release/DOCKER))
        for step in self.STOPS:
            with self.subTest(step):
                try:
                    code, out = self.starter.run(*args, prelude=self.stop_after(step))
                    self.assertEqual(code, 91, out)
                    self.assertFalse((self.state/"guest.json").exists())
                    left = sorted(p.name for p in self.state.iterdir())
                    out = self.ok(*args)
                    aside = set_aside(self.state)
                    self.assertIn(f"They are now in {aside}, unchanged. Nothing was deleted.", " ".join(out.split()))
                    # Everything the interrupted start left, and only that, was set aside.
                    self.assertEqual(sorted(p.name for p in aside.iterdir()), left)
                    self.assertEqual(aside.stat().st_mode & 0o777, 0o700)
                    self.assertEqual(sorted(p.name for p in self.state.iterdir()),
                                     sorted(["guest.json", "identity", "identity.pub", "known", aside.name]))
                    machine = json.loads((self.state/"guest.json").read_text())["machine"]
                    # One tag: a tag the interrupted start made for the same image is reused.
                    tags = sorted(t for t in self.docker.data()["images"] if t.startswith("orcaos-"))
                    self.assertEqual(tags, ["orcaos-"+machine])
                    self.assertEqual(len(self.docker.data()["runs"]), 1)
                finally:
                    # The next step starts from an empty folder, also after a failed one.
                    self.start_over()

    def test_a_start_that_fails_cleanly_leaves_nothing_to_set_aside(self):
        damaged = self.root/"damaged"
        damaged.mkdir()
        shutil.copy(self.release/"SHA256SUMS", damaged)
        (damaged/DOCKER).write_bytes((self.release/DOCKER).read_bytes()[:-1])
        self.fails("does not match SHA256SUMS", "--download", str(damaged/DOCKER))
        self.assertFalse(self.state.exists())
        self.ok("--download", str(self.release/DOCKER))
        self.assertEqual(list(self.state.glob("set-aside-*")), [])

    def test_what_orcaos_did_not_create_is_kept_and_named(self):
        args = ("--download", str(self.release/DOCKER))
        code, out = self.starter.run(*args, prelude=self.stop_after("verified staging"))
        self.assertEqual(code, 91, out)
        staging, = self.state.glob(".load-*")
        for path, data in ((self.state/"notes.txt", b"mine"), (self.state/".load-personal", None)):
            with self.subTest(path.name):
                path.write_bytes(data) if data else path.mkdir()
                out = " ".join(self.fails("was not made by the interrupted first start. Nothing was changed.",
                                          *args).split())
                self.assertRegex(out, re.escape(f"Move it aside with mv -n {path} {self.home}/orcaos-kept-") +
                                 "[0-9a-f]{12}-" + re.escape(path.name.lstrip(".")))
                self.assertTrue(path.exists())
                self.assertEqual(list(self.state.glob("set-aside-*")), [])
                self.assertTrue(staging.is_dir())
                path.unlink() if data else path.rmdir()
        # A file where the start recorded a folder is not set aside either.
        shutil.rmtree(staging)
        staging.write_bytes(b"mine")
        self.fails("is not the dir the interrupted first start made. Nothing was changed.", *args)
        self.assertEqual(staging.read_bytes(), b"mine")
        staging.unlink()
        self.ok(*args)

    def test_changed_or_added_files_survive_the_retry(self):
        """The reviewer's collision and optional cases: whatever is found at or below a
        recorded name, the retry neither deletes nor overwrites it."""
        args = ("--download", str(self.release/DOCKER))
        cases = (
            ("verified staging", "the verified archive copy replaced", lambda s: replace(next(s.glob(".load-*"))/DOCKER, b"case 1", self.root)),
            ("verified staging", "a file added in the staging folder", lambda s: add(next(s.glob(".load-*"))/"deeper/size.json", b"case 2")),
            ("verified staging", "the staging folder replaced", None),
            ("new SSH key", "the new public key replaced", lambda s: replace(s/"identity.pub", b"case 4", self.root)),
            ("key checked", "the new private key edited in place", lambda s: edit(s/"identity", b"case 5")),
        )
        for step, label, change in cases:
            with self.subTest(label):
                code, out = self.starter.run(*args, prelude=self.stop_after(step))
                self.assertEqual(code, 91, out)
                if label == "the staging folder replaced":
                    staging, = self.state.glob(".load-*")
                    staging.rename(self.root/"old-staging")
                    staging.mkdir(mode=0o700)
                    path = add(staging/"mine", b"case 3")
                else:
                    path = change(self.state)
                relative = path.relative_to(self.state)
                data = path.read_bytes()
                self.ok(*args)
                self.assertEqual((set_aside(self.state)/relative).read_bytes(), data)
                self.start_over()
                shutil.rmtree(self.root/"old-staging", ignore_errors=True)

    def test_a_marker_found_beside_the_receipt_is_set_aside_not_deleted(self):
        args = ("--download", str(self.release/DOCKER))
        code, out = self.starter.run(*args, prelude="""
            import os
            real = os.replace
            def replace(source, target, *a, **k):
                real(source, target, *a, **k)
                if str(target).endswith("/initializing.json"):
                    os._exit(91)
            os.replace = replace
            """)
        self.assertEqual(code, 91, out)
        marker = self.state/"creating.json"
        self.assertTrue(marker.is_file())
        # Replaced by another private JSON file that looks like a record.
        replace(marker, json.dumps({"entries": {}, "personal": "new data"}).encode(), self.root)
        data = marker.read_bytes()
        self.ok(*args)
        self.assertFalse(marker.exists())
        self.assertEqual((set_aside(self.state)/"creating.json").read_bytes(), data)

    def test_the_archive_tag_is_never_moved(self):
        args = ("--download", str(self.release/DOCKER))
        tag = self.docker.data()["archive_tag"]
        loads = lambda: [c for c in self.docker.data()["calls"] if c[0] == "load"]
        # A tag of the release name that names another image stops every first start before docker load.
        other = "sha256:"+"3"*64
        self.docker.edit(lambda d: d["images"].__setitem__(tag, other))
        self.fails(f"The Docker tag {tag} names another image than this VM's. Nothing was changed.", *args)
        self.assertEqual(self.docker.data()["images"][tag], other)
        self.assertEqual(loads(), [])
        self.assertFalse(self.state.exists())
        # A tag that already names the archive's image is reused without loading.
        self.docker.edit(lambda d: d["images"].__setitem__(tag, self.image))
        out = self.ok(*args)
        self.assertIn(f"Docker already has the image in {DOCKER} as {tag}. Using it.", out)
        self.assertEqual(loads(), [])

    def test_a_tag_that_names_another_image_is_kept(self):
        args = ("--download", str(self.release/DOCKER))
        code, out = self.starter.run(*args, prelude=self.stop_after("new SSH key"))
        self.assertEqual(code, 91, out)
        left = sorted(p.name for p in self.state.iterdir())
        self.assertIn("identity", left)
        self.assertIn("identity.pub", left)
        public = (self.state/"identity.pub").read_bytes()
        tag = json.loads((self.state/"creating.json").read_text())["tag"]
        self.docker.edit(lambda d: d["images"].__setitem__(tag, "sha256:"+"1"*64))
        self.fails(f"The Docker tag {tag} names another image than this VM's. Nothing was changed.", *args)
        self.assertEqual(self.docker.data()["images"][tag], "sha256:"+"1"*64)
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), left)
        self.assertEqual((self.state/"identity.pub").read_bytes(), public)
        # An answer from Docker that is neither an image nor "no such image" also changes nothing.
        unclear = """
            import subprocess
            real = subprocess.run
            def run(args, *a, **k):
                if "inspect" in args and "--format" in args:
                    return subprocess.CompletedProcess(args, 1, "", "Cannot connect to the Docker daemon")
                return real(args, *a, **k)
            subprocess.run = run
            """
        self.docker.edit(lambda d: d["images"].pop(tag))
        self.fails(f"Docker could not say which image the tag {tag} names", *args, prelude=unclear)
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), left)
        self.ok(*args)
        self.assertEqual((set_aside(self.state)/"identity.pub").read_bytes(), public)


# Stop the starter at once in the middle of a restore: after the guest disk is
# imported and before any VM file is moved in, after the first one is, or
# after guest.json, the last one, is.
RESTORE_STOPS = {"before the move": """
    import os
    from vm import backup
    def commit(*args, **kwargs):
        os._exit(91)
    backup.commit = commit
    """, "during the move": """
    import os
    real = os.rename
    def rename(source, target, *a, **k):
        real(source, target, *a, **k)
        if "/.restore-" in str(source):
            os._exit(91)
    os.rename = rename
    """}
LAST_MOVE = RESTORE_STOPS["during the move"].replace('"/.restore-" in str(source)', 'str(target).endswith("/guest.json")')


class InterruptedRestore(VMs):
    """A restore that stops abruptly is repeated with the same command."""
    lose_everything = DockerVM.lose_everything

    def setUp(self):
        VMs.setUp(self)
        self.ok("--download", str(self.release/DOCKER))
        self.name = "orcaos-"+json.loads((self.state/"guest.json").read_text())["machine"]
        self.target = self.home/".orcaos-vm-copy"
        self.restore = ("--restore", str(self.saved), "--name", "copy")

    def interrupted(self, prelude):
        self.lose_everything()
        shutil.rmtree(self.target, ignore_errors=True)
        code, out = self.starter.run(*self.restore, prelude=prelude)
        self.assertEqual(code, 91, out)

    def volume_refused(self):
        """The retry refuses the volume the interrupted restore left and changes nothing.
        Then the person discards it by hand, as the message says."""
        left = sorted(p.name for p in self.target.iterdir())
        held = self.docker.data()["contents"][self.name]
        out = " ".join(self.fails(f"The Docker volume {self.name} already exists on this engine. It holds this "
                                  "VM's disk", *self.restore).split())
        self.assertIn(f"To discard it, run docker volume rm {self.name}, then repeat the same command.", out)
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), left)
        self.assertEqual(self.docker.data()["contents"][self.name], held)
        self.docker.edit(lambda d: (d["volumes"].pop(self.name), d["contents"].pop(self.name)))

    def test_the_same_restore_finishes_after_an_abrupt_stop(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        for step, prelude in RESTORE_STOPS.items():
            with self.subTest(step):
                self.interrupted(prelude)
                self.assertIn(self.name, self.docker.data()["volumes"])  # the import had finished
                self.assertFalse((self.target/"guest.json").exists())
                left = sorted(p.name for p in self.target.iterdir())
                self.docker.edit(lambda d: d["contents"].update({self.name: "later work"}))
                out = self.ok(*self.restore)
                aside = set_aside(self.target)
                self.assertEqual(self.docker.data()["contents"][self.name], "later work")
                self.assertEqual(json.loads((aside/"restoring.json").read_text())["volume"], self.name)
                self.assertEqual(json.loads((self.target/"guest.json").read_text())["volume"], self.name+".retry-1")
                self.assertIn(f"They are now in {aside}, unchanged. Nothing was deleted.", " ".join(out.split()))
                self.assertEqual(sorted(p.name for p in aside.iterdir()), left)
                self.assertEqual(sorted(p.name for p in self.target.iterdir()),
                                 sorted(["guest.json", "identity", "identity.pub", "known", aside.name]))
                self.ok("--name", "copy")

    def test_a_volume_changed_after_the_interruption_is_never_removed(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.interrupted(RESTORE_STOPS["before the move"])
        # Changed contents, a missing restore label and a marker without an attempt ID change nothing.
        marker = self.target/"restoring.json"
        record = json.loads(marker.read_text())
        record["attempt"] = None
        marker.write_text(json.dumps(record))
        self.docker.edit(lambda d: (d["contents"].__setitem__(self.name, "later work"),
                                    d["volumes"][self.name]["Labels"].pop(backup.RESTORE_LABEL)))
        self.volume_refused()

    def test_a_restore_stopped_after_its_last_move_says_to_start_it(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.interrupted(LAST_MOVE)
        out = self.fails("already finished before it was interrupted. Start it with: bin/orcaos-start --name copy",
                         *self.restore)
        self.assertNotIn("Use --name NAME", out)
        # The start sets the finished restore's marker aside before the guest runs.
        out = self.ok("--name", "copy")
        self.assertFalse((self.target/"restoring.json").exists())
        self.assertTrue((set_aside(self.target)/"restoring.json").is_file())
        # Later work, a pruned holder and a lost receipt: a restore never touches the volume.
        self.docker.edit(lambda d: (d["contents"].__setitem__(self.name, "later work"), d["containers"].clear()))
        (self.target/"guest.json").rename(self.root/"lost-receipt")
        self.fails(f"The Docker volume {self.name} already exists on this engine", *self.restore)
        self.assertEqual(self.docker.data()["contents"][self.name], "later work")

    def test_what_orcaos_did_not_put_there_is_kept_and_named(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.interrupted(RESTORE_STOPS["before the move"])
        left = sorted(p.name for p in self.target.iterdir())
        for path in (self.target/"notes.txt", self.target/"qemu"):
            with self.subTest(path.name):
                add(path/"unrelated" if path.name == "qemu" else path, b"mine")
                self.fails(f"{path} was not made by the unfinished restore. Nothing was changed. Move it aside with "
                           "mv -n", *self.restore)
                self.assertEqual(sorted(p.name for p in self.target.iterdir()), sorted([*left, path.name]))
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), left)

    def test_changed_or_added_files_survive_the_retry(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        cases = (
            ("before the move", "the staged host/known replaced", lambda s: replace(next(s.glob(".restore-*"))/"host/known", b"case 1", self.root)),
            ("before the move", "a file added in the staged host folder", lambda s: add(next(s.glob(".restore-*"))/"host/deeper/size.json", b"case 2")),
            ("during the move", "the moved private key edited in place", lambda s: edit(s/"identity", b"case 3")),
        )
        for step, label, change in cases:
            with self.subTest(label):
                self.interrupted(RESTORE_STOPS[step])
                path = change(self.target)
                relative, data = path.relative_to(self.target), path.read_bytes()
                self.ok(*self.restore)
                self.assertEqual((set_aside(self.target)/relative).read_bytes(), data)
                self.ok("--name", "copy")

    def test_a_tag_that_names_another_image_stops_the_retry(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal")
        self.interrupted(RESTORE_STOPS["before the move"])
        left = sorted(p.name for p in self.target.iterdir())
        other = "sha256:"+"2"*64
        self.docker.edit(lambda d: d["images"].__setitem__(self.name, other))
        self.fails(f"The Docker tag {self.name} names another image than this VM's. Nothing was changed.",
                   *self.restore)
        self.assertEqual(self.docker.data()["images"][self.name], other)
        self.assertIn(self.name, self.docker.data()["volumes"])
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), left)
        # The same holds for a first restore, before anything is imported.
        self.fails(f"The Docker tag {self.name} names another image", "--restore", str(self.saved), "--name", "other")
        self.assertFalse((self.home/".orcaos-vm-other").exists())
        self.assertEqual(self.docker.data()["images"][self.name], other)
        # Once the person has freed the tag, the same command finishes.
        self.docker.edit(lambda d: d["images"].pop(self.name))
        self.ok(*self.restore)
        self.ok("--name", "copy")


FULL = """
import errno, os
real = os.pwrite
def pwrite(fd, data, offset):
    {body}
os.pwrite = pwrite
"""


class Qcow2VM(VMs):
    def setUp(self):
        super().setUp()
        self.ok("--download", str(self.release/QCOW2), qcow2=True)

    def test_backup_and_restore_to_another_folder_rebases_the_disk(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal", qcow2=True)
        files = json.loads((self.saved/"manifest.json").read_text())["files"]
        self.assertEqual(sorted(files), sorted("host/"+n for n in (*backup.QCOW2_HOST, "qemu/guest/known")))
        self.ok("--restore", str(self.saved), "--name", "lab", qcow2=True)
        target = self.home/".orcaos-vm-lab"
        rebase = json.loads((self.root/"qemu-img.log").read_text())
        self.assertEqual(rebase[:8], ["rebase", "-u", "-f", "qcow2", "-F", "qcow2", "-b", str(target/"base.qcow2")])
        self.assertTrue(rebase[8].startswith(str(target/".restore-")) and
                        rebase[8].endswith("/host/qemu/guest/disk.qcow2"), rebase)
        digest = json.loads((self.state/"guest.json").read_text())["download"]["sha256"]
        self.assertEqual((target/"qemu/guest/base").read_text(), digest+"\n"+str(target/"base.qcow2")+"\n")
        self.assertEqual((target/"base.qcow2").stat().st_mode & 0o777, 0o400)
        self.assertEqual((target/"qemu/guest/identity").stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["base.qcow2", "guest.json", "qemu"])
        self.ok("--name", "lab", qcow2=True)

    def test_backup_refuses_an_open_or_incomplete_guest(self):
        # vm/launch.py holds the qemu folder lock while QEMU runs, even after the starter has gone.
        lock = os.open(self.state/"qemu", os.O_DIRECTORY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.fails("The VM is open", "--backup", str(self.saved), "--profile", "minimal", qcow2=True)
        finally:
            os.close(lock)
        self.assertFalse(self.saved.exists())
        (self.state/"qemu/guest/disk.qcow2").unlink()
        self.fails("qemu/guest/disk.qcow2 is missing", "--backup", str(self.saved), "--profile", "minimal",
                   qcow2=True)
        self.assertFalse(self.saved.exists())

    def test_an_empty_or_cut_disk_or_efi_file_fails_backup_and_restore(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal", qcow2=True)
        for _, name in GUEST_FILES:
            path = self.state/"qemu/guest"/name
            original = path.read_bytes()
            for how, data in cut_copies(original):
                with self.subTest(name, damage=how):
                    path.write_bytes(data)
                    folder = self.root/"refused"
                    self.fails(DAMAGE, "--backup", str(folder), "--profile", "minimal", qcow2=True)
                    self.assertFalse(folder.exists())
                    path.write_bytes(original)
                    variant = self.root/"variant"
                    shutil.copytree(self.saved, variant)
                    (variant/"host/qemu/guest"/name).write_bytes(data)
                    rehash(variant)
                    self.fails(DAMAGE, "--restore", str(variant), "--name", "lab", qcow2=True)
                    self.assertFalse((self.home/".orcaos-vm-lab").exists())
                    shutil.rmtree(variant)
        # The undamaged backup still restores and starts.
        self.ok("--restore", str(self.saved), "--name", "lab", qcow2=True)
        self.ok("--name", "lab", qcow2=True)

    def test_the_same_restore_finishes_after_an_abrupt_stop(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal", qcow2=True)
        target = self.home/".orcaos-vm-lab"
        for step, prelude in RESTORE_STOPS.items():
            with self.subTest(step):
                shutil.rmtree(target, ignore_errors=True)
                code, out = self.starter.run("--restore", str(self.saved), "--name", "lab", qcow2=True,
                                             prelude=prelude)
                self.assertEqual(code, 91, out)
                self.assertFalse((target/"guest.json").exists())
                left = sorted(p.name for p in target.iterdir())
                self.ok("--restore", str(self.saved), "--name", "lab", qcow2=True)
                aside = set_aside(target)
                self.assertEqual(sorted(p.name for p in aside.iterdir()), left)
                self.assertEqual(sorted(p.name for p in target.iterdir()),
                                 ["base.qcow2", "guest.json", "qemu", aside.name])
                self.ok("--name", "lab", qcow2=True)

    def test_changed_or_added_files_survive_a_restore_retry(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal", qcow2=True)
        target = self.home/".orcaos-vm-lab"
        cases = (
            ("during the move", "the moved overlay replaced", lambda s: replace(s/"qemu/guest/disk.qcow2", b"case 1", self.root)),
            ("during the move", "size.json added below the moved qemu folder", lambda s: add(s/"qemu/guest/size.json", b"case 2")),
            ("before the move", "the staged base image replaced", lambda s: replace(next(s.glob(".restore-*"))/"host/base.qcow2", b"case 3", self.root)),
        )
        for step, label, change in cases:
            with self.subTest(label):
                shutil.rmtree(target, ignore_errors=True)
                code, out = self.starter.run("--restore", str(self.saved), "--name", "lab", qcow2=True,
                                             prelude=RESTORE_STOPS[step])
                self.assertEqual(code, 91, out)
                path = change(target)
                relative, data = path.relative_to(target), path.read_bytes()
                self.ok("--restore", str(self.saved), "--name", "lab", qcow2=True)
                self.assertEqual((set_aside(target)/relative).read_bytes(), data)
                self.ok("--name", "lab", qcow2=True)

    def test_restore_refuses_an_unlisted_file_and_leaves_nothing(self):
        self.ok("--backup", str(self.saved), "--profile", "minimal", qcow2=True)
        (self.saved/"host/unlisted").write_text("extra")
        self.fails("manifest does not list: host/unlisted", "--restore", str(self.saved), "--name", "lab",
                   qcow2=True)
        self.assertFalse((self.home/".orcaos-vm-lab").exists())

    def test_short_writes_are_completed_and_full_disks_fail_cleanly(self):
        short = FULL.format(body="return real(fd, bytes(data)[:3], offset)")
        self.ok("--backup", str(self.saved), "--profile", "minimal", qcow2=True, prelude=short)
        for name in backup.QCOW2_HOST:
            self.assertEqual((self.saved/"host"/name).read_bytes(), (self.state/name).read_bytes(), name)
        self.ok("--restore", str(self.saved), "--name", "lab", qcow2=True, prelude=short)
        self.assertEqual((self.home/".orcaos-vm-lab/base.qcow2").read_bytes(),
                         (self.state/"base.qcow2").read_bytes())
        for body in ("raise OSError(errno.ENOSPC, 'No space left on device')", "return 0"):
            with self.subTest(body):
                full = FULL.format(body=body)
                self.fails("No space left", "--backup", str(self.root/"full"), "--profile", "minimal",
                           qcow2=True, prelude=full)
                self.assertFalse((self.root/"full").exists())
                self.fails("No space left", "--restore", str(self.saved), "--name", "other", qcow2=True,
                           prelude=full)
                self.assertFalse((self.home/".orcaos-vm-other").exists())


class InterruptedQcow2FirstStart(VMs):
    """A first QCOW2 --download that stops abruptly is retried with the same command."""

    STOPS = {"verified copy": InterruptedFirstStart.STOPS["verified staging"], "base moved in": """
        import os
        real = os.rename
        def rename(source, target, *a, **k):
            real(source, target, *a, **k)
            if str(target).endswith("/base.qcow2"):
                os._exit(91)
        os.rename = rename
        """}

    def test_the_same_command_finishes_and_keeps_what_changed(self):
        args = ("--download", str(self.release/QCOW2))
        cases = (
            ("verified copy", "nothing changed", None),
            ("base moved in", "nothing changed", None),
            ("verified copy", "the verified copy replaced", lambda s: replace(s/".base.qcow2.part", b"case 1", self.root)),
            ("base moved in", "the base image edited in place", lambda s: (os.chmod(s/"base.qcow2", 0o600), edit(s/"base.qcow2", b"case 2"))[1]),
            ("base moved in", "a file added", None),
        )
        for step, label, change in cases:
            with self.subTest(step, case=label):
                shutil.rmtree(self.state, ignore_errors=True)
                code, out = self.starter.run(*args, qcow2=True, prelude=self.STOPS[step])
                self.assertEqual(code, 91, out)
                self.assertFalse((self.state/"guest.json").exists())
                if label == "a file added":
                    add(self.state/"notes.txt", b"mine")
                    self.fails("notes.txt was not made by the interrupted first start. Nothing was changed.",
                               *args, qcow2=True)
                    self.assertEqual((self.state/"notes.txt").read_bytes(), b"mine")
                    continue
                left = sorted(p.name for p in self.state.iterdir())
                path = change(self.state) if change else None
                data = path and path.read_bytes()
                self.ok(*args, qcow2=True)
                aside = set_aside(self.state)
                self.assertEqual(sorted(p.name for p in aside.iterdir()), left)
                if path:
                    self.assertEqual((aside/path.name).read_bytes(), data)
                self.assertEqual(sorted(p.name for p in self.state.iterdir()),
                                 sorted(["base.qcow2", "guest.json", "qemu", aside.name]))

    def test_a_folder_with_files_but_no_record_is_named_not_guessed(self):
        # A start stopped before its marker was saved leaves only a temporary file.
        self.state.mkdir(mode=0o700)
        (self.state/"tmpabcdefgh").write_bytes(b"")
        out = " ".join(self.fails("holds files but no VM", "--download", str(self.release/DOCKER)).split())
        self.assertRegex(out, re.escape(f"Nothing was changed. Move the folder aside with mv -n {self.state} "
                                        f"{self.home}/orcaos-kept-") + "[0-9a-f]{12}-orcaos-minimal")
        self.assertNotIn("guest.json", out)
        self.assertTrue((self.state/"tmpabcdefgh").exists())


class SetAside(unittest.TestCase):
    """backup.set_aside() and the commands a refusal prints."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name).resolve()
        self.state = self.home/"slot"
        self.state.mkdir()
        self.journal = backup.Journal(self.state, "creating.json")
        for name in ("a", "b", "c"):
            self.journal.plan(name, "file")
            (self.state/name).write_text(name)

    def test_a_failed_rename_stops_and_says_where_everything_is(self):
        real = os.rename

        def rename(source, target):
            if Path(source) == self.state/"b":
                raise OSError(errno.ENOSPC, "No space left on device")
            real(source, target)
        names = self.journal.check("retry")
        with patch.object(os, "rename", rename), self.assertRaises(ValueError) as caught:
            self.journal.set_aside(names, "the retry")
        message = str(caught.exception)
        aside = set_aside(self.state)
        self.assertIn(f"could not set aside {self.state/'b'}: No space left on device", message)
        for where in (aside/"a", self.state/"b", self.state/"c", self.state/"creating.json"):
            self.assertIn(str(where), message)
            self.assertTrue(where.is_file(), where)
        # Nothing was moved back. A second attempt uses a new folder and finishes.
        self.journal.set_aside(self.journal.check("retry"), "the retry")
        folders = sorted(self.state.glob("set-aside-*"))
        self.assertEqual(len(folders), 2)
        self.assertEqual(sorted(p.read_text() for f in folders for p in f.iterdir() if p.name in "abc"),
                         ["a", "b", "c"])

    def test_an_existing_folder_name_is_never_reused(self):
        taken = self.state/("set-aside-"+"1"*32)
        taken.mkdir()
        (taken/"mine").write_text("mine")
        ids = iter([uuid.UUID("1"*32), uuid.UUID("2"*32)])
        with patch.object(backup.uuid, "uuid4", lambda: next(ids)):
            aside = self.journal.set_aside(self.journal.check("retry"), "the retry")
        self.assertEqual(aside.name, "set-aside-"+"2"*32)
        self.assertEqual(sorted(p.name for p in taken.iterdir()), ["mine"])

    def test_the_printed_move_never_replaces_a_file(self):
        (self.state/"notes.txt").write_text("new")
        for earlier in ("orcaos-kept-notes.txt", "orcaos-kept-0123456789ab-notes.txt"):
            (self.home/earlier).write_text("old")
        with patch.object(Path, "home", return_value=self.home), self.assertRaises(ValueError) as caught:
            self.journal.check("retry")
        command = shlex.split(str(caught.exception).split("Move it aside with ")[1].split(", then repeat")[0])
        self.assertEqual(command[:3], ["mv", "-n", str(self.state/"notes.txt")])
        self.assertFalse(os.path.lexists(command[3]))
        self.assertEqual(subprocess.run(command).returncode, 0)
        self.assertEqual(Path(command[3]).read_text(), "new")
        for earlier in ("orcaos-kept-notes.txt", "orcaos-kept-0123456789ab-notes.txt"):
            self.assertEqual((self.home/earlier).read_text(), "old")

    def test_only_this_process_retires_its_own_unchanged_marker(self):
        marker = self.journal.marker
        self.assertTrue(backup.retire(marker))
        self.assertFalse(marker.exists())
        # A marker this process did not write, or one changed after it wrote it, stays.
        self.journal.save()
        marker.write_text(marker.read_text().replace("{", "{ ", 1))
        self.assertFalse(backup.retire(marker))
        self.assertTrue(marker.exists())
        other = backup.Journal(self.state, "restoring.json", {"entries": {}})
        other.marker.write_text("{}")
        self.assertFalse(backup.retire(other.marker))
        self.assertTrue(other.marker.exists())

    def test_an_interrupted_set_aside_says_where_everything_is(self):
        real = os.rename

        def rename(source, target):
            if Path(source) == self.state/"b":
                raise KeyboardInterrupt
            real(source, target)
        names = self.journal.check("retry")
        with patch.object(os, "rename", rename), patch("sys.stderr", new_callable=io.StringIO) as err, \
                self.assertRaises(KeyboardInterrupt):
            self.journal.set_aside(names, "the retry")
        aside = set_aside(self.state)
        for where in (aside/"a", self.state/"b", self.state/"c", self.state/"creating.json"):
            self.assertIn(str(where), err.getvalue())
            self.assertTrue(where.is_file(), where)

    def test_a_new_record_never_replaces_a_marker_on_disk(self):
        data = self.journal.marker.read_bytes()
        # As another, earlier process left it.
        backup.WRITTEN.pop(str(self.journal.marker))
        other = backup.Journal(self.state, "creating.json")
        with self.assertRaises(ValueError) as caught:
            other.save()
        self.assertIn("already exists. Nothing was changed.", str(caught.exception))
        self.assertEqual(self.journal.marker.read_bytes(), data)

    def test_a_port_file_is_removed_only_while_it_is_the_one_written(self):
        session = self.state/"session.json"
        session.write_text("left by a killed run")
        backup.write_own(session, '{"port": 2222}\n', replace=True)
        session.write_text('{"port": 2223}\n')
        self.assertFalse(backup.retire(session))
        self.assertTrue(session.exists())
        backup.write_own(session, '{"port": 2224}\n', replace=True)
        self.assertTrue(backup.retire(session))
        self.assertFalse(session.exists())


class SparseCopy(unittest.TestCase):
    """Disk images keep their holes without GNU cp (BusyBox has no --sparse)."""

    def test_holes_and_zero_blocks_stay_sparse_and_bytes_match(self):
        with tempfile.TemporaryDirectory() as work:
            source, dest = Path(work)/"disk", Path(work)/"copy"
            with source.open("wb") as out:
                out.truncate(64 << 20)
                out.seek(8 << 20)
                out.write(b"orcaos" * 1000)
                out.seek(32 << 20)
                out.write(bytes(4 << 20))  # explicit zeros
                out.write(b"tail")
            self.assertEqual(backup.sparse_copy(source, dest), backup.digest(source))
            self.assertEqual(dest.stat().st_size, source.stat().st_size)
            self.assertLessEqual(dest.stat().st_blocks, source.stat().st_blocks)
            if sys.platform.startswith("linux"):
                # APFS fills gaps itself, so only Linux shows the holes kept.
                self.assertLess(dest.stat().st_blocks * 512, 2 << 20)

    def test_without_hole_reporting_it_still_copies(self):
        with tempfile.TemporaryDirectory() as work:
            source, dest = Path(work)/"disk", Path(work)/"copy"
            source.write_bytes(b"x" * 100000 + bytes(200000) + b"y")
            with patch.object(backup, "data_ranges", side_effect=OSError("unsupported")):
                backup.sparse_copy(source, dest)
            self.assertEqual(dest.read_bytes(), source.read_bytes())

    def test_a_copy_that_differs_is_refused(self):
        with tempfile.TemporaryDirectory() as work:
            source, dest = Path(work)/"disk", Path(work)/"copy"
            source.write_bytes(b"abc" * 50000)
            real = os.pwrite
            with patch.object(os, "pwrite", lambda fd, data, offset: real(fd, b"Z"*len(data), offset)), \
                    self.assertRaisesRegex(OSError, "does not match"):
                backup.sparse_copy(source, dest)

    def test_no_progress_is_a_full_disk(self):
        with tempfile.TemporaryDirectory() as work:
            source, dest = Path(work)/"disk", Path(work)/"copy"
            source.write_bytes(b"abc")
            with patch.object(os, "pwrite", lambda *a: 0), self.assertRaises(OSError) as raised:
                backup.sparse_copy(source, dest)
            self.assertEqual(raised.exception.errno, errno.ENOSPC)


class ImageArchive(unittest.TestCase):
    def test_ids_come_from_content_for_both_docker_image_stores(self):
        index = b'{"manifests":[]}'
        config = b'{"architecture":"amd64"}'
        top, conf = hashlib.sha256(index).hexdigest(), hashlib.sha256(config).hexdigest()
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)/"image.tar"
            path.write_bytes(tar_bytes([
                ("index.json", json.dumps({"manifests": [{"digest": "sha256:"+top}]}).encode()),
                ("manifest.json", json.dumps([{"Config": "blobs/sha256/"+conf}]).encode()),
                ("blobs/sha256/"+top, index), ("blobs/sha256/"+conf, config)]))
            self.assertEqual(backup.image_ids(path), {"sha256:"+top, "sha256:"+conf})
            path.write_bytes(tar_bytes([
                ("index.json", json.dumps({"manifests": [{"digest": "sha256:"+top}]}).encode()),
                ("blobs/sha256/"+top, b"changed")]))
            self.assertEqual(backup.image_ids(path), set())

    def test_names_a_load_would_tag_are_found_in_both_layouts(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)/"image.tar"
            path.write_bytes(tar_bytes([
                ("index.json", json.dumps({"manifests": [{"digest": "sha256:"+"1"*64, "annotations": {
                    "io.containerd.image.name": "docker.io/library/a:1",
                    "org.opencontainers.image.ref.name": "1",
                    "containerd.io/distribution.source.docker.io": "library/a"}}]}).encode()),
                ("manifest.json", json.dumps([{"Config": "c", "RepoTags": ["b:2"]}]).encode())]))
            self.assertEqual(sorted(backup.archive_tags(path)), ["1", "b:2", "docker.io/library/a:1"])
            # What docker save writes for an image ID: no names at all.
            path.write_bytes(tar_bytes([
                ("index.json", json.dumps({"manifests": [{"digest": "sha256:"+"1"*64, "annotations": {
                    "containerd.io/distribution.source.docker.io": "library/a"}}]}).encode()),
                ("manifest.json", json.dumps([{"Config": "c", "RepoTags": None}]).encode())]))
            self.assertEqual(backup.archive_tags(path), [])


if __name__ == "__main__":
    unittest.main()
