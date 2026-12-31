"""Release checksums and optional SSH signatures, through the tools and bin/orcaos-start.

The shipped release/allowed_signers may hold zero or more keys. Tests use
fixture keys in temporary files. Review findings 6 and 7.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import shutil
import tempfile
import textwrap
import unittest
from unittest import mock

from vm import downloads, release
from tests.support import ROOT, Starter, docker_archive

REV12 = downloads.kit_revision()[:12]
QCOW2 = f"orcaos-{REV12}-amd64-minimal.qcow2"
DOCKER = f"orcaos-{REV12}-amd64-minimal.docker.tar.gz"


def new_key(path):
    sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "fixture", "-f", str(path)],
           check=True, stdin=sp.DEVNULL)
    return path


def allowed_file(path, *keys):
    lines = ["# fixture"]
    for key in keys:
        lines.append('orcaos-release namespaces="orcaos-release" '+" ".join(key.with_suffix(".pub").read_text().split()[:2]))
    path.write_text("\n".join(lines)+"\n")
    return path


class Fixture(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.key = new_key(self.root/"release-key")
        self.allowed = allowed_file(self.root/"allowed_signers", self.key)
        self.empty = allowed_file(self.root/"empty_signers")
        self.folder = self.root/"release"
        self.folder.mkdir()
        for name, data in ((QCOW2, b"disk"), (f"orcaos-{REV12}-amd64.builder.tar.gz", b"kit")):
            (self.folder/name).write_bytes(data)

    def sign(self, **kw):
        with mock.patch("builtins.print"):
            return release.sign(self.folder, self.key, self.allowed, **kw)

    def unsigned(self):
        (self.folder/"SHA256SUMS").write_text(release.listing(self.folder))


class Signatures(Fixture):
    def test_sign_then_verify(self):
        report = self.sign(write_sums=True)
        self.assertIn('Good "orcaos-release" signature', report)
        sums = (self.folder/"SHA256SUMS").read_text()
        self.assertIn(hashlib.sha256(b"disk").hexdigest()+"  "+QCOW2+"\n", sums)
        self.assertIn(report, release.check(self.folder/"SHA256SUMS", self.allowed))

    def test_changed_sums_or_other_key_is_refused(self):
        other = new_key(self.root/"other")
        with self.assertRaisesRegex(ValueError, "not in"):
            release.sign(self.folder, other, self.allowed, write_sums=True)
        self.assertFalse((self.folder/"SHA256SUMS.sig").exists())
        self.sign()
        sums = self.folder/"SHA256SUMS"
        sums.write_text(sums.read_text().replace(hashlib.sha256(b"disk").hexdigest(), "0"*64))
        with self.assertRaisesRegex(ValueError, "does not match SHA256SUMS.sig"):
            release.check(sums, self.allowed)

    def test_a_change_while_signing_leaves_no_signature(self):
        # The maintainer's folder changes between the check and the signature, at each step.
        real = sp.run
        for step in (["ssh-keygen", "-y"], ["ssh-keygen", "-Y", "sign"], ["ssh-keygen", "-Y", "verify"]):
            for change in ("sums", "file"):
                with self.subTest(step=step[-1], change=change):
                    for path in (self.folder/"SHA256SUMS", self.folder/"SHA256SUMS.sig"):
                        if path.exists():
                            path.unlink()
                    (self.folder/QCOW2).write_bytes(b"disk")
                    (self.folder/"SHA256SUMS").write_text(release.listing(self.folder))

                    def run(args, *a, step=step, change=change, **k):
                        result = real(args, *a, **k)
                        if list(args[:len(step)]) == step:
                            if change == "sums":
                                (self.folder/"SHA256SUMS").write_text("0"*64+"  "+QCOW2+"\n")
                            else:
                                (self.folder/QCOW2).write_bytes(b"other disk")
                        return result
                    with mock.patch.object(release.sp, "run", run), self.assertRaises(ValueError):
                        self.sign()
                    self.assertFalse((self.folder/"SHA256SUMS.sig").exists())
        # Unchanged, the same folder signs and verifies.
        (self.folder/QCOW2).write_bytes(b"disk")
        (self.folder/"SHA256SUMS").write_text(release.listing(self.folder))
        self.assertTrue(self.sign())
        self.assertTrue(release.check(self.folder/"SHA256SUMS", self.allowed))

    def test_signing_needs_a_complete_matching_folder(self):
        self.unsigned()
        (self.folder/"extra.txt").write_text("x")
        with self.assertRaisesRegex(ValueError, "Files not in SHA256SUMS: extra.txt"):
            self.sign()
        (self.folder/"extra.txt").unlink()
        (self.folder/QCOW2).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "do not match"):
            self.sign()
        self.assertFalse((self.folder/"SHA256SUMS.sig").exists())

    def test_without_a_key_the_release_is_unsigned_and_says_so(self):
        self.unsigned()
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertIsNone(release.check(self.folder/"SHA256SUMS", self.empty))
        self.assertIn("This release is unsigned", out.getvalue())

    def test_with_a_trusted_key_a_missing_signature_is_an_error(self):
        self.sign(write_sums=True)
        (self.folder/"SHA256SUMS.sig").unlink()
        with self.assertRaisesRegex(ValueError, "SHA256SUMS.sig is missing"):
            release.check(self.folder/"SHA256SUMS", self.allowed)

    def test_signers_files_with_zero_or_more_keys(self):
        # The shipped file: every line must be a valid key, and there may be none.
        shipped = release.keys(ROOT/"release/allowed_signers")
        self.assertTrue(all(kind == "ssh-ed25519" for kind, _ in shipped))
        self.assertEqual(release.keys(self.empty), set())
        second = new_key(self.root/"second")
        two = allowed_file(self.root/"two", self.key, second)
        self.assertEqual(len(release.keys(two)), 2)
        for bad in ('orcaos-release ssh-ed25519 AAAA', 'someone namespaces="orcaos-release" ssh-ed25519 AAAA',
                    'orcaos-release namespaces="orcaos-release" ssh-rsa AAAAB3NzaC1yc2E'):
            with self.subTest(bad):
                (self.root/"bad").write_text(bad+"\n")
                with self.assertRaisesRegex(ValueError, "Invalid line"):
                    release.keys(self.root/"bad")


class VerifyRelease(Fixture):
    """tools/verify-release as a user runs it."""

    def verify(self, *extra):
        result = sp.run([sys.executable, "-B", str(ROOT/"tools/verify-release"), str(self.folder), *extra],
                        capture_output=True, text=True)
        return result.returncode, result.stdout+result.stderr

    def test_unsigned_release_with_the_shipped_keyless_file(self):
        self.unsigned()
        code, out = self.verify("--allowed", str(self.empty))
        self.assertEqual(code, 0, out)
        self.assertIn("This release is unsigned", out)
        self.assertIn("OK "+QCOW2, out)
        self.assertIn("UNSIGNED: the files match SHA256SUMS", out)

    def test_signed_release_and_a_stripped_signature(self):
        self.sign(write_sums=True)
        code, out = self.verify("--allowed", str(self.allowed))
        self.assertEqual(code, 0, out)
        self.assertIn('Good "orcaos-release" signature', out)
        self.assertNotIn("UNSIGNED", out)
        (self.folder/"SHA256SUMS.sig").unlink()
        code, out = self.verify("--allowed", str(self.allowed))
        self.assertNotEqual(code, 0)
        self.assertIn("SHA256SUMS.sig is missing", out)

    def test_links_unlisted_release_files_and_changes_fail(self):
        self.unsigned()
        real = self.folder/QCOW2
        moved = self.root/QCOW2
        real.rename(moved)
        real.symlink_to(moved)
        code, out = self.verify("--allowed", str(self.empty))
        self.assertNotEqual(code, 0)
        self.assertIn("(links are refused): "+QCOW2, out)
        real.unlink()
        moved.rename(real)
        (self.folder/f"orcaos-{REV12}-amd64.iso").write_bytes(b"iso")
        code, out = self.verify("--allowed", str(self.empty))
        self.assertIn(f"Release files not in SHA256SUMS: orcaos-{REV12}-amd64.iso", out)
        (self.folder/f"orcaos-{REV12}-amd64.iso").unlink()
        (self.folder/"notes.txt").write_text("other files are fine")
        self.assertEqual(self.verify("--allowed", str(self.empty))[0], 0)
        real.write_bytes(b"changed")
        code, out = self.verify("--allowed", str(self.empty))
        self.assertIn("do not match SHA256SUMS: "+QCOW2, out)


TRUST = """
from pathlib import Path
from vm import release
release.SIGNERS = Path({allowed!r})
"""


class StarterDownloads(Fixture):
    """bin/orcaos-start --download in both key states. The kit's own signers file is
    replaced by a fixture only through vm.release.SIGNERS."""

    def setUp(self):
        super().setUp()
        archive, self.image, _ = docker_archive("signed", downloads.describe(Path(DOCKER))["tag"])
        (self.folder/DOCKER).write_bytes(archive)
        self.starter = Starter(self.root, archive_tag=downloads.describe(Path(DOCKER))["tag"])

    def run_starter(self, *args, allowed=None, prelude="", **kw):
        trust = TRUST.format(allowed=str(allowed)) if allowed else ""
        return self.starter.run(*args, prelude=trust+textwrap.dedent(prelude), **kw)

    def test_a_kit_without_a_key_says_the_release_is_unsigned(self):
        self.unsigned()
        code, out = self.run_starter("--download", str(self.folder/QCOW2), allowed=self.empty, qcow2=True)
        self.assertEqual(code, 0, out)
        self.assertIn("This release is unsigned", out)

    def test_trusted_key_needs_a_valid_signature(self):
        self.sign(write_sums=True)
        code, out = self.run_starter("--download", str(self.folder/DOCKER), allowed=self.allowed)
        self.assertEqual(code, 0, out)
        self.assertIn("release signature checked", out)
        (self.folder/"SHA256SUMS.sig").unlink()
        code, out = self.run_starter("--download", str(self.folder/QCOW2), "--name", "stripped",
                                     allowed=self.allowed, qcow2=True)
        self.assertNotEqual(code, 0, out)
        self.assertIn("SHA256SUMS.sig is missing", out)
        self.assertFalse((self.starter.home/".orcaos-vm-stripped").exists())

    def test_sums_changed_after_the_signature_check_are_not_used(self):
        self.sign(write_sums=True)
        swapped = b"another disk"
        # Right after ssh-keygen accepts SHA256SUMS, replace it and the download.
        swap = f"""
            import subprocess
            real = subprocess.run
            def run(args, *a, **k):
                result = real(args, *a, **k)
                if list(args[:3]) == ["ssh-keygen", "-Y", "verify"]:
                    folder = Path({str(self.folder)!r})
                    (folder/{QCOW2!r}).write_bytes({swapped!r})
                    (folder/"SHA256SUMS").write_text({hashlib.sha256(swapped).hexdigest()!r} + "  " + {QCOW2!r} + "\\n")
                return result
            subprocess.run = run
            """
        code, out = self.run_starter("--download", str(self.folder/QCOW2), allowed=self.allowed, qcow2=True,
                                     prelude=swap)
        self.assertNotEqual(code, 0, out)
        self.assertIn("does not match SHA256SUMS", out)

    def test_docker_loads_the_verified_copy_not_a_replaced_download(self):
        self.unsigned()
        other, other_id, _ = docker_archive("replacement")
        # Replace the download right after it has been hashed and copied.
        swap = f"""
            from vm import downloads
            real = downloads.verify
            def verify(path, sums=None, dest=None, **kw):
                digest = real(path, sums, dest, **kw)
                path.write_bytes({other!r})
                return digest
            downloads.verify = verify
            """
        code, out = self.run_starter("--download", str(self.folder/DOCKER), allowed=self.empty, prelude=swap)
        self.assertEqual(code, 0, out)
        saved = json.loads((self.starter.home/".orcaos-minimal/guest.json").read_text())
        self.assertEqual(saved["image"], self.image)
        self.assertNotEqual(saved["image"], other_id)
        self.assertEqual(list((self.starter.home/".orcaos-minimal").glob(".load-*")), [])

    def test_an_image_the_archive_does_not_prove_is_refused(self):
        self.unsigned()
        # Docker reports a different image ID than the verified archive proves.
        lie = """
            import json, subprocess
            real = subprocess.check_output
            def check_output(args, *a, **k):
                out = real(args, *a, **k)
                if "inspect" in args:
                    data = json.loads(out)
                    data[0]["Id"] = "sha256:" + "f" * 64
                    out = json.dumps(data)
                return out
            subprocess.check_output = check_output
            """
        code, out = self.run_starter("--download", str(self.folder/DOCKER), allowed=self.empty, prelude=lie)
        self.assertNotEqual(code, 0, out)
        self.assertIn("now points to sha256:"+"f"*64, out)
        self.assertIn("verified archive identifies "+self.image, out)


if __name__ == "__main__":
    unittest.main()


def run_tool(*args):
    result = sp.run([sys.executable, "-B", *map(str, args)], capture_output=True, text=True, cwd=ROOT)
    return result.returncode, result.stdout+result.stderr


class Names(unittest.TestCase):
    """python3 -B -m vm.release names, as the distribution guide uses it, and the
    starter's parser for the same names."""

    def test_every_profile_and_platform_round_trips_through_the_starter_parser(self):
        rev = "0123456789abcdef0123456789abcdef01234567"
        for preset in ("developer", "minimal"):
            for platform in ("linux/amd64", "linux/arm64"):
                code, out = run_tool("-m", "vm.release", "names", rev, preset, platform)
                self.assertEqual(code, 0, out)
                name, kit, archive, tag = out.split()
                self.assertEqual(kit, "orcaos-0123456789ab-amd64.builder.tar.gz")
                self.assertEqual(name.endswith("-minimal"), preset == "minimal")
                info = downloads.describe(Path(archive))
                self.assertEqual((info["preset"], info["platform"], info["tag"], info["revision"]),
                                 (preset, platform, tag, "0123456789ab"))
                disk = downloads.describe(Path(name+".qcow2"))
                self.assertEqual((disk["preset"], disk["format"]), (preset, "qcow2"))
        self.assertEqual(set(release.PRESETS), set(downloads.GUEST_SIZES))

    def test_arm64_names_round_trip_and_refuse_amd64_engine(self):
        rev = "0123456789abcdef0123456789abcdef01234567"
        for preset in ("developer", "minimal"):
            code, out = run_tool("-m", "vm.release", "names", rev, preset, "linux/arm64", "arm64")
            self.assertEqual(code, 0, out)
            name, kit, archive, tag = out.split()
            suffix = "-minimal" if preset == "minimal" else ""
            self.assertEqual(name, f"orcaos-0123456789ab-arm64{suffix}")
            self.assertEqual(kit, "orcaos-0123456789ab-amd64.builder.tar.gz")
            self.assertEqual(archive, f"orcaos-0123456789ab-arm64{suffix}.docker.tar.gz")
            self.assertEqual(tag, f"orcaos:0123456789ab-arm64{suffix}")
            info = downloads.describe(Path(archive))
            self.assertEqual((info["arch"], info["preset"], info["platform"], info["tag"]),
                             ("arm64", preset, "linux/arm64", tag))
            disk = downloads.describe(Path(name+".qcow2"))
            self.assertEqual((disk["arch"], disk["preset"], disk["format"]), ("arm64", preset, "qcow2"))
        code, out = run_tool("-m", "vm.release", "names", rev, "developer", "linux/amd64", "arm64")
        self.assertNotEqual(code, 0)
        self.assertIn("Usage:", out)

    def test_bad_arguments_are_refused(self):
        for args in (("names", "xyz", "minimal", "linux/amd64"), ("names", "0"*40, "large", "linux/amd64"),
                     ("names", "0"*40, "minimal", "linux/riscv64"), ("other",)):
            code, out = run_tool("-m", "vm.release", *args)
            self.assertNotEqual(code, 0)
            self.assertIn("Usage:", out)


class ReleaseFiles(unittest.TestCase):
    """tools/release-files on a folder of built files, then tools/verify-release
    on the result as a user downloads it."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.folder = self.root/"release"
        self.folder.mkdir()
        self.rev = "0123456789ab"
        self.files = {}
        for index, name in enumerate(sorted(release.published(self.rev))):
            data = (name*(40 if name.endswith(".iso") else 1)).encode()+bytes([index])
            (self.folder/name).write_bytes(data)
            self.files[name] = data
        self.empty = allowed_file(self.root/"empty_signers")

    def prepare(self, *extra):
        return run_tool(ROOT/"tools/release-files", self.folder, "--part-size", "100", *extra)

    def verify(self, folder):
        return run_tool(ROOT/"tools/verify-release", folder, "--allowed", self.empty)

    def test_a_complete_release_folder(self):
        self.assertEqual(len(self.files), 17)
        code, out = self.prepare()
        self.assertEqual(code, 0, out)
        names = {p.name for p in self.folder.iterdir()}
        sums = release.entries((self.folder/"SHA256SUMS").read_bytes())
        self.assertEqual(set(sums), names - {"SHA256SUMS"})
        # What the tool writes is private, whatever the caller's umask.
        written = [p for p in self.folder.iterdir() if p.name not in self.files]
        self.assertGreater(len(written), 3)
        self.assertEqual({p.name: oct(p.stat().st_mode & 0o777) for p in written if p.stat().st_mode & 0o077}, {})
        # The VPS ISO stays one file, so a provider's panel can fetch it from one URL.
        self.assertIn(release.vps_name(self.rev), names)
        for iso in (n for n in self.files if release.split(n)):
            self.assertNotIn(iso, names)
            parts = sorted(n for n in names if n.startswith(iso+".part-"))
            self.assertGreater(len(parts), 1)
            self.assertEqual(parts[:2], [iso+".part-aa", iso+".part-ab"])
            joined = b"".join((self.folder/n).read_bytes() for n in parts)
            self.assertEqual(joined, self.files[iso])
            self.assertEqual((self.folder/(iso+".sha256")).read_text(),
                             hashlib.sha256(joined).hexdigest()+"  "+iso+"\n")
        code, out = self.verify(self.folder)
        self.assertEqual(code, 0, out)
        self.assertIn("UNSIGNED", out)
        # Join an ISO in the download folder: verify-release checks it by its exact name.
        iso = f"orcaos-{self.rev}-amd64-minimal.iso"
        parts = sorted(self.folder.glob(iso+".part-*"))
        (self.folder/iso).write_bytes(b"".join(p.read_bytes() for p in parts))
        code, out = self.verify(self.folder)
        self.assertEqual(code, 0, out)
        self.assertIn("OK "+iso, out)
        (self.folder/iso).write_bytes(b"".join(p.read_bytes() for p in parts[:-1]))
        code, out = self.verify(self.folder)
        self.assertNotEqual(code, 0)
        self.assertIn("does not match "+iso+".sha256", out)
        # A changed .sha256 next to the ISO does not help.
        (self.folder/iso).write_bytes(b"other")
        (self.folder/(iso+".sha256")).write_text(hashlib.sha256(b"other").hexdigest()+"  "+iso+"\n")
        code, out = self.verify(self.folder)
        self.assertNotEqual(code, 0)
        self.assertIn("Files that do not match SHA256SUMS: "+iso+".sha256", out)

    def strict(self, *extra):
        return run_tool(ROOT/"tools/verify-release", self.folder, "--allowed", self.empty, "--strict", *extra)

    def test_the_maintainer_check_needs_every_file_of_the_frozen_revision(self):
        code, out = self.prepare()
        self.assertEqual(code, 0, out)
        full = self.rev+"cdef0123456789abcdef01234567"
        code, out = self.strict("--revision", full)
        self.assertEqual(code, 0, out)
        uploads = {p.name for p in self.folder.iterdir()} - {"SHA256SUMS"}
        self.assertIn(f"COMPLETE: all {len(uploads)} files of release {self.rev}", out)
        self.assertNotIn("Not downloaded", out)
        self.assertIn("UNSIGNED", out)
        # Another revision than the frozen one.
        other = "fedcba9876543210fedcba9876543210fedcba98"
        code, out = self.strict("--revision", other)
        self.assertNotEqual(code, 0)
        self.assertIn("not part of release fedcba987654", out)
        self.assertNotIn("COMPLETE", out)
        # Without --revision the frozen revision is this checkout's or kit's.
        self.assertEqual(self.strict(), self.strict("--revision", downloads.kit_revision()))
        qcow2 = self.folder/f"orcaos-{self.rev}-amd64.qcow2"
        iso = f"orcaos-{self.rev}-amd64-minimal.iso"
        parts = sorted(self.folder.glob(iso+".part-*"))
        cases = {
            "missing disk": (lambda: qcow2.rename(self.root/qcow2.name),
                             lambda: (self.root/qcow2.name).rename(qcow2),
                             "but missing: "+qcow2.name),
            "joined ISO": (lambda: (self.folder/iso).write_bytes(b"".join(p.read_bytes() for p in parts)),
                           lambda: (self.folder/iso).unlink(),
                           "Whole ISOs do not belong in the upload folder: "+iso),
            "hidden file": (lambda: (self.folder/".DS_Store").write_bytes(b"x"),
                            lambda: (self.folder/".DS_Store").unlink(),
                            "remove before uploading: .DS_Store"),
            "signature of an unsigned release": (lambda: (self.folder/"SHA256SUMS.sig").write_bytes(b"x"),
                                                 lambda: (self.folder/"SHA256SUMS.sig").unlink(),
                                                 "remove before uploading: SHA256SUMS.sig"),
            "unlisted notes": (lambda: (self.folder/"notes.txt").write_bytes(b"x"),
                               lambda: (self.folder/"notes.txt").unlink(),
                               "remove before uploading: notes.txt"),
        }
        for label, (damage, repair, message) in cases.items():
            with self.subTest(label):
                damage()
                try:
                    code, out = self.strict("--revision", full)
                finally:
                    repair()
                self.assertNotEqual(code, 0, out)
                self.assertIn(message, out)
                self.assertNotIn("COMPLETE", out)
        # The permissive download check skips the missing disk and still passes.
        qcow2.rename(self.root/qcow2.name)
        code, out = self.verify(self.folder)
        self.assertEqual(code, 0, out)
        self.assertIn("Not downloaded, skipped: "+qcow2.name, out)
        (self.root/qcow2.name).rename(qcow2)
        self.assertEqual(self.strict("--revision", full)[0], 0)

    def test_the_maintainer_check_refuses_a_partial_listing_and_parts_that_do_not_join(self):
        (self.folder/f"orcaos-{self.rev}-amd64.qcow2").unlink()
        code, out = self.prepare("--partial")
        self.assertEqual(code, 0, out)
        code, out = self.strict("--revision", self.rev)
        self.assertNotEqual(code, 0)
        self.assertIn(f"does not list these files of release {self.rev}: orcaos-{self.rev}-amd64.qcow2", out)
        # Parts that are each listed but do not join to the ISO's digest.
        (self.folder/f"orcaos-{self.rev}-amd64.qcow2").write_bytes(b"disk")
        (self.folder/"SHA256SUMS").unlink()
        iso = f"orcaos-{self.rev}-amd64.iso"
        (self.folder/(iso+".part-ab")).write_bytes(b"changed")
        (self.folder/"SHA256SUMS").write_text(release.listing(self.folder))
        self.assertEqual(self.verify(self.folder)[0], 0)
        code, out = self.strict("--revision", self.rev)
        self.assertNotEqual(code, 0)
        self.assertIn(f"The parts of {iso} do not join", out)
        # A part left out of the listing.
        (self.folder/(iso+".part-ab")).unlink()
        (self.folder/"SHA256SUMS").write_text(release.listing(self.folder))
        code, out = self.strict("--revision", self.rev)
        self.assertNotEqual(code, 0)
        self.assertIn(f"must list the parts of {iso} from {iso}.part-aa on, with none left out", out)

    def test_the_documented_shasum_check_reads_the_digest_file(self):
        if not shutil.which("shasum"):
            self.skipTest("shasum is not installed")
        code, out = self.prepare()
        self.assertEqual(code, 0, out)
        iso = f"orcaos-{self.rev}-amd64.iso"
        joined = self.root/"joined"
        joined.mkdir()
        (joined/iso).write_bytes(b"".join(p.read_bytes() for p in sorted(self.folder.glob(iso+".part-*"))))
        result = sp.run(["shasum", "-a", "256", "-c", str(self.folder/(iso+".sha256"))], cwd=joined,
                        capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn(iso+": OK", result.stdout)

    def test_missing_extra_and_foreign_files_are_refused(self):
        (self.folder/f"orcaos-{self.rev}-amd64.qcow2").unlink()
        code, out = self.prepare()
        self.assertNotEqual(code, 0)
        self.assertIn(f"Missing for a complete release: orcaos-{self.rev}-amd64.qcow2", out)
        self.assertFalse((self.folder/"SHA256SUMS").exists())
        for name in (f"orcaos-{self.rev}-amd64.cache.iso", "orcaos-ba9876543210-amd64.qcow2", "notes.txt"):
            (self.folder/name).write_bytes(b"x")
            code, out = self.prepare("--partial")
            self.assertNotEqual(code, 0)
            self.assertIn("Not release files of this revision: "+name, out)
            (self.folder/name).unlink()
        os.symlink(self.folder/f"orcaos-{self.rev}-amd64.iso", self.folder/f"orcaos-{self.rev}-amd64.qcow2")
        code, out = self.prepare("--partial")
        self.assertIn("links are refused", out)
        (self.folder/f"orcaos-{self.rev}-amd64.qcow2").unlink()
        # A private test build may hold a subset.
        code, out = self.prepare("--partial")
        self.assertEqual(code, 0, out)
        # A folder that already has SHA256SUMS is not prepared twice.
        code, out = self.prepare("--partial")
        self.assertNotEqual(code, 0)
        self.assertIn("already has SHA256SUMS", out)

    def test_release_files_and_strict_verify_with_arm64(self):
        folder = self.root/"multi"
        folder.mkdir()
        files = sorted(release.published(self.rev, arches=("amd64", "arm64")))
        self.assertEqual(len(files), 17)
        self.assertEqual(set(files), set(self.files))
        amd = release.published(self.rev, ("amd64",))
        arm = release.published(self.rev, ("arm64",))
        self.assertEqual((len(amd), len(arm)), (11, 8))
        self.assertEqual(amd & arm, {"orcaos-tools.json", f"orcaos-{self.rev}-amd64.builder.tar.gz"})
        for index, name in enumerate(files):
            data = (name*(40 if name.endswith(".iso") else 1)).encode()+bytes([index])
            (folder/name).write_bytes(data)
        code, out = run_tool(ROOT/"tools/release-files", folder, "--arch", "amd64", "--arch", "arm64",
                             "--part-size", "100")
        self.assertEqual(code, 0, out)
        code, out = run_tool(ROOT/"tools/verify-release", folder, "--allowed", self.empty, "--strict",
                             "--revision", self.rev, "--arch", "amd64", "--arch", "arm64")
        self.assertEqual(code, 0, out)
        self.assertIn("COMPLETE:", out)
        # Missing an arm64 disk fails strict verification.
        arm_disk = folder/f"orcaos-{self.rev}-arm64.qcow2"
        arm_disk.unlink()
        code, out = run_tool(ROOT/"tools/verify-release", folder, "--allowed", self.empty, "--strict",
                             "--revision", self.rev, "--arch", "amd64", "--arch", "arm64")
        self.assertNotEqual(code, 0)
        self.assertIn(arm_disk.name, out)
