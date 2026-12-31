"""Run the real starter with fake SSH guests, QEMU and Docker, including an interrupted cutover."""
import hashlib
import io
import json
import tarfile
import textwrap
from pathlib import Path
import tempfile
import unittest

from orcaos import release
from tests.support import ROOT, Starter, docker_archive
from vm import downloads, upgrade

GUEST = """
import json, os, sys
from pathlib import Path
root = Path(os.environ["HOME"])
arg = sys.argv[-1]
with (root/"events").open("a") as log:
    def event(value):
        print(value, file=log)
    if "python3 -I" in arg:
        script = sys.stdin.buffer.read()
        if b'print(json.dumps(dict(stamp()' in script:
            event("probe")
            print(json.dumps(dict(version="0.0.1a", revision="a"*40, arch="amd64")))
        else:
            event("export")
            sys.stdout.buffer.write(b"operator data")
    elif "import -" in arg:
        assert sys.stdin.buffer.read() == b"operator data"
        event("import")
        if (root/"interrupt").exists():
            sys.exit(1)
    elif "update release" in arg:
        data = sys.stdin.buffer.read()
        import hashlib
        assert hashlib.sha256(data).hexdigest() == arg.split()[-1]
        event("update")
    elif "poweroff" in arg:
        event("stop")
"""


class Upgrade(unittest.TestCase):
    def fixture(self, qcow2=False, pin_only=False, arch="amd64"):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name).resolve()
        kind = "qcow2" if qcow2 else "docker.tar.gz"
        file = root/f"orcaos-{downloads.kit_revision()[:12]}-{arch}-minimal.{kind}"
        tag = downloads.describe(file).get("tag", "")
        starter = Starter(root, archive_tag=tag)
        if qcow2:
            file.write_bytes(b"disk")
        else:
            archive_bytes, _, blob = docker_archive("minimal", tag)
            starter.docker.register(blob)
            file.write_bytes(archive_bytes)
        kit = root/downloads.release_names(downloads.kit_revision(), "minimal")[1]
        with tarfile.open(kit, "w:gz") as archive:
            for path in ["REVISION", "release/VERSION", "release/upgrade.json", "orcaos/migration.py",
                         *release.FIXED, *(f"locks/{arch}/"+name for name in release.FILES)]:
                if path == "REVISION":
                    data = downloads.kit_revision().encode()
                elif path == "release/upgrade.json" and pin_only:
                    data = json.dumps({"compatibility": "in-place", "from": ["a"*40]}).encode()
                else:
                    data = (ROOT/path).read_bytes()
                entry = tarfile.TarInfo(path)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        assets = []
        with (root/"SHA256SUMS").open("w") as sums:
            for item in (file, kit):
                digest = hashlib.sha256(item.read_bytes()).hexdigest()
                print(digest+"  "+item.name, file=sums)
                assets.append(dict(name=item.name, digest="sha256:"+digest, state="uploaded"))
        self.prelude = ("from vm import upgrade\nupgrade.status = lambda version: "
                        f"dict(tag_name=version, draft=False, published_at='today', assets={assets!r})\n")

        code, out = starter.run("--download", str(file), "--name", "lab", qcow2=qcow2)
        self.assertEqual(code, 0, out)
        with (starter.bin/"ssh").open("a") as f:
            f.write(GUEST.replace('arch="amd64"', f'arch="{arch}"'))
        self.starter = starter
        self.home = starter.home
        self.state = self.home/".orcaos-vm-lab"
        self.original = (self.state/"guest.json").read_bytes()
        self.args = ("--name", "lab", "--upgrade", str(file))
        self.events = self.home/"events"

    def invoke(self, *args, prelude="", **kw):
        return self.starter.run(*args, prelude=self.prelude+textwrap.dedent(prelude), **kw)

    def test_draft_withdrawn_or_missing_release_is_refused(self):
        for changes in (dict(draft=True), dict(withdrawn=True), dict(published_at=None),
                        dict(body="**Withdrawn**"), dict(tag_name="another")):
            item = dict(tag_name="tag", draft=False, published_at="today")
            item.update(changes)
            with self.assertRaisesRegex(ValueError, "withdrawn"):
                upgrade.published(item, "tag", {})

    def test_interrupted_import_keeps_original_disk_and_reuses_new_volume(self):
        self.fixture()
        old = "orcaos-vm-lab"
        before = self.starter.docker.data()["contents"][old]
        (self.home/"interrupt").touch()
        code, out = self.invoke(*self.args)
        self.assertNotEqual(code, 0, out)
        pending = upgrade.workspace(self.state)
        self.assertEqual((pending/"fallback"/self.state.name/"guest.json").read_bytes(), self.original)
        new = (self.state/"guest.json").read_bytes()
        self.assertNotEqual(new, self.original)
        self.assertEqual((pending/"state.tar").stat().st_mode & 0o777, 0o600)
        code, out = self.starter.run("--name", "lab")
        self.assertNotEqual(code, 0)
        self.assertIn("Repeat the same --upgrade", out)
        self.assertIn(Path(self.args[-1]).name, out)
        self.assertIn(old, out)
        replacement = old+".upgrade-"+downloads.kit_revision()[:12]
        self.assertEqual(json.loads(new)["docker_name"], replacement)
        self.assertIn(replacement, out)
        (self.home/"interrupt").unlink()
        code, out = self.invoke(*self.args)
        self.assertEqual(code, 0, out)
        self.assertFalse(pending.exists())
        self.assertEqual((self.state/"guest.json").read_bytes(), new)
        self.assertEqual(self.events.read_text().split(), ["probe", "export", "stop", "import", "stop", "import", "stop"])
        docker = self.starter.docker.data()
        self.assertEqual(len(docker["volumes"]), 2)
        self.assertEqual(docker["contents"][old], before)
        self.assertFalse(any(call[:2] == ["volume", "rm"] for call in docker["calls"]))

    def test_keep_containers_applies_to_both_upgrade_boots(self):
        self.fixture()
        offset = len(self.starter.docker.data()["calls"])
        code, out = self.invoke(*self.args, "--keep-containers")
        self.assertEqual(code, 0, out)
        runs = [c for c in self.starter.docker.data()["calls"][offset:] if c[0] == "run"]
        self.assertFalse(any("--rm" in c for c in runs))
        names = {c[c.index("--name")+1] for c in runs}
        self.assertIn("orcaos-vm-lab", names)
        self.assertIn("orcaos-vm-lab.upgrade-"+downloads.kit_revision()[:12], names)

    def test_upgrade_preserves_both_restore_attempts(self):
        self.fixture()
        folder = self.home/"backup"
        code, out = self.invoke("--name", "lab", "--backup", str(folder))
        self.assertEqual(code, 0, out)
        self.state.rename(self.home/"old")
        docker = self.starter.docker
        docker.edit(lambda d: d.update(volumes={}, contents={}, containers={}, fail_import=True))
        restore = ("--name", "lab", "--restore", str(folder))
        code, out = self.invoke(*restore)
        self.assertNotEqual(code, 0, out)
        docker.edit(lambda d: d.update(fail_import=False))
        code, out = self.invoke(*restore)
        self.assertEqual(code, 0, out)
        before = docker.data()["contents"]
        self.assertEqual(set(before), {"orcaos-vm-lab", "orcaos-vm-lab.retry-1"})
        code, out = self.invoke(*self.args)
        self.assertEqual(code, 0, out)
        self.assertIn("Docker volume orcaos-vm-lab.retry-1", out)
        after = docker.data()["contents"]
        self.assertEqual({name: after[name] for name in before}, before)

    def test_qcow2_retry_after_old_folder_moves(self):
        self.fixture(qcow2=True)
        disk = self.state/"qemu/guest/disk.qcow2"
        before = disk.read_bytes()
        code, out = self.invoke(*self.args, qcow2=True, prelude="""
            from vm import backup
            move = backup.set_aside
            def interrupted(*args, **kw):
                move(*args, **kw)
                raise SystemExit("lost power")
            backup.set_aside = interrupted
        """)
        self.assertIn("lost power", out)
        code, out = self.invoke(*self.args, qcow2=True)
        self.assertEqual(code, 0, out)
        kept, = self.home.glob(".orcaos-vm-lab.previous-*/fallback/.orcaos-vm-lab")
        self.assertEqual((kept/"qemu/guest/disk.qcow2").read_bytes(), before)
        self.assertNotEqual((kept/"qemu/guest/identity").read_bytes(), (self.state/"qemu/guest/identity").read_bytes())
        self.assertEqual(self.events.read_text().split(), ["probe", "export", "stop", "import", "stop"])

    def test_arm64_upgrade_uses_the_matching_kit_pins_and_launcher(self):
        self.fixture(qcow2=True, arch="arm64")
        code, out = self.invoke(*self.args, qcow2=True, prelude="""
            def check_arch(arch):
                assert arch == "arm64"
            downloads.host_ready = check_arch
        """)
        self.assertEqual(code, 0, out)
        self.assertIn("--arch arm64", (self.state/"qemu/launches").read_text())

    def test_pin_only_upgrade_keeps_the_vm(self):
        self.fixture(pin_only=True)
        code, out = self.invoke(*self.args)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.events.read_text().split(), ["probe", "update", "stop"])
        self.assertEqual((self.state/"guest.json").read_bytes(), self.original)
        self.assertEqual(len(self.starter.docker.data()["volumes"]), 1)
