"""Private guest archives, staged restores and release pin changes without a live VM."""
from contextlib import nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

from orcaos import migration, release
from orcaos.common import ARCH, ROOT, atomic, read


class State(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.home = self.root/"operator"
        self.home.mkdir(mode=0o700)
        self.user = pwd.getpwuid(os.getuid())
        self.profile = read(ROOT/"profiles/minimal.json")
        self.profile["modules"] = ["tailscale", "browser"]
        self.info = dict(version="0.0.1b", revision="a"*40, schema=1, arch=ARCH, profile=self.profile,
                         operator=[self.user.pw_name, self.user.pw_uid, self.user.pw_gid])
        self.origin = self.root/"old"
        self.origin.mkdir()
        (self.origin/".bash_history").write_bytes(b"history")
        (self.origin/".bash_history").chmod(0o600)
        (self.origin/".cache").mkdir()
        (self.origin/".cache/temp").touch()
        (self.origin/"project").mkdir()
        (self.origin/"project/link").symlink_to("../.bash_history")
        server = self.origin/".local/share/orcaos/orca"
        server.mkdir(parents=True, mode=0o700)
        (server/"pairing").write_bytes(b"fixture")
        self.tar = self.root/"state.tar"

    def archive(self, **roots):
        with self.tar.open("wb") as stream:
            migration.pack(stream, dict(home=self.origin, **roots), self.info)

    def test_round_trip(self):
        tail = self.root/"tail"
        tail.mkdir()
        (tail/"state").write_bytes(b"fixture")
        self.archive(tailscale=tail)
        with self.tar.open("rb") as stream:
            manifest = migration.unpack(stream, {"home": self.root, "tailscale": self.root})
        self.assertEqual(migration.check(manifest, "0.0.2", ARCH, self.user, "minimal"), self.profile)
        self.assertEqual(set(manifest["checksums"]), {"metadata", "home", "tailscale"})
        home = self.root/"home"
        self.assertFalse((home/".cache").exists())
        self.assertEqual((home/"project/link").read_bytes(), b"history")
        self.assertTrue((home/"project/link").is_symlink())
        self.assertEqual((home/".bash_history").stat().st_mode & 0o777, 0o600)
        self.assertEqual((home/".bash_history").stat().st_uid, self.user.pw_uid)
        self.assertEqual((home/".local/share/orcaos/orca/pairing").read_bytes(), b"fixture")
        self.assertEqual((self.root/"tailscale/state").read_bytes(), b"fixture")

    def test_corrupt_content_is_refused(self):
        self.archive()
        bad = self.tar.read_bytes().replace(b"fixture", b"damaged")
        with self.assertRaisesRegex(ValueError, "checksum"):
            migration.unpack(io.BytesIO(bad), {"home": self.root})

    def test_no_writes_through_links_or_parent_paths(self):
        for path in ("home/../escape", "home/link/escape", "/escape"):
            with self.subTest(path=path), tempfile.TemporaryDirectory(dir=self.root) as dest:
                with tarfile.open(self.tar, "w") as archive:
                    directory = tarfile.TarInfo("home")
                    directory.type = tarfile.DIRTYPE
                    archive.addfile(directory)
                    link = tarfile.TarInfo("home/link")
                    link.type, link.linkname = tarfile.SYMTYPE, str(self.root)
                    archive.addfile(link)
                    archive.addfile(tarfile.TarInfo(path))
                with self.tar.open("rb") as source, self.assertRaisesRegex(ValueError, "Unsafe"):
                    migration.unpack(source, {"home": Path(dest)})
                self.assertFalse((self.root/"escape").exists())

    def test_refusals(self):
        for why, patch in (("architecture", {"arch": "other"}), ("newer", {"version": "0.0.10a"}),
                           ("newer", {"version": "0.0.1c"}), ("manifest", {"schema": True}),
                           ("manifest", {"revision": "bad"}), ("operator", {"operator": []}),
                           ("modules", {"profile": dict(self.profile, modules=["unknown"])})):
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, why):
                migration.check(dict(self.info, checksums={}, **patch), "0.0.1b", ARCH, self.user, "minimal")

    def test_private_export_refuses_existing_archive(self):
        with mock.patch.object(migration, "export", side_effect=lambda out, path: out.write(b"one")):
            migration.command("export", self.tar)
            self.assertEqual(self.tar.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                migration.command("export", self.tar)
            self.assertEqual(self.tar.read_bytes(), b"one")

    def test_restore_installs_modules_and_retains_previous_home(self):
        self.archive()
        (self.home/"project").write_bytes(b"old")
        fake = dict(pw_dir=str(self.home), pw_uid=self.user.pw_uid, pw_gid=self.user.pw_gid, pw_name=self.user.pw_name)
        atomic(self.root/"profile.json", read(ROOT/"profiles/minimal.json"))
        atomic(self.root/"build.json", {"version": "0.0.2", "commit": "f"*40})
        with mock.patch.multiple(migration, ETC=self.root, STATE=self.root, TAIL=self.root/"tail",
                                 guard=mock.Mock(), locked=nullcontext, manager=mock.Mock(), idle=mock.Mock(),
                                 health=mock.Mock(), stable=lambda: self.profile, apply=mock.DEFAULT) as calls, \
                mock.patch.object(migration.pwd, "getpwnam", return_value=mock.Mock(**fake)), \
                mock.patch("orcaos.transaction.install_skills"), mock.patch("orcaos.modules.tailscale.off"):
            if not sys.platform.startswith("linux"):
                def exchange(staged, live):
                    live.rename(self.root/"aside")
                    staged.rename(live)
                    (self.root/"aside").rename(staged)
                self.enter_patch(mock.patch.object(migration, "swap", exchange))
            with self.tar.open("rb") as src:
                migration.restore(src)
            calls["apply"].assert_called_once_with(self.profile)
        kept, = self.root.glob(".orcaos-import-*/home/project")
        self.assertEqual(kept.read_bytes(), b"old")
        self.assertEqual((self.home/".bash_history").read_bytes(), b"history")

    def enter_patch(self, patch):
        patch.start()
        self.addCleanup(patch.stop)


class ReleasePins(unittest.TestCase):
    def test_legacy_releases_require_export_and_import(self):
        target = (ROOT/"release/VERSION").read_text().strip()
        policy = read(ROOT/"release/upgrade.json")
        for revision, version in migration.LEGACY.items():
            with self.subTest(version=version):
                self.assertLess(migration.number(version), migration.number(target))
                self.assertFalse(release.compatible(policy, revision))

    def test_verified_bundle_survives_pending_update(self):
        old, new = "a"*40, "b"*40
        data = json.loads(release.bundle(new, ARCH, lambda name: (ROOT/name).read_bytes()))
        data["compatibility"] = {"compatibility": "in-place", "from": [old]}
        data["version"] = "0.1.0"
        raw = json.dumps(data).encode()
        digest = hashlib.sha256(raw).hexdigest()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(release, ETC=Path(tmp), STATE=Path(tmp)), \
                mock.patch("orcaos.transaction.apply") as apply, mock.patch.object(sys, "stdin") as stdin:
            atomic(Path(tmp)/"build.json", dict(version="0.0.1b", commit=old))
            atomic(Path(tmp)/"state.json", dict(plan=dict(profile={}), generation="first"))
            stdin.buffer = io.BytesIO(raw)
            with self.assertRaisesRegex(ValueError, "checksum"):
                release.update("0"*64)
            apply.assert_not_called()
            stdin.buffer = io.BytesIO(raw)
            record = release.update(digest)
            self.assertEqual(apply.call_args.kwargs["release"], record)
            atomic(Path(tmp)/"pending", dict(release=record))
            with release.selected(None, True):
                pins = release.locks(release.OPT/"rescue", ARCH)
                self.assertEqual(read(pins/"apt.json"), data["pins"]["apt.json"])
            self.assertFalse(release.compatible(data["compatibility"], "c"*40))
