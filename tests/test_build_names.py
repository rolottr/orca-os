"""vm.distribute names each build after its profile, as the starter and the
release notes expect (review finding 8). Runs the real main() with the
container paths mapped to a temporary folder and the builders replaced."""
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests.support import ROOT
from vm import distribute, downloads

REVISION = "0123456789abcdef0123456789abcdef01234567"


class BuildNames(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        (self.root/"src").mkdir()
        (self.root/"src/REVISION").write_text(REVISION+"\n")
        (self.root/"out").mkdir(mode=0o700)
        (self.root/".dockerenv").touch()

    def build(self, action, preset, arch=None):
        real = Path

        def mapped(*parts):
            path = real(*parts)
            if str(path) in ("/inputs", "/out", "/.dockerenv"):
                return real(str(self.root)+str(path))
            return path

        def write(*args, **kw):
            target = next(a for a in list(args)+list(kw.values()) if isinstance(a, real) and a.parent.parent == self.root/"out")
            target.write_bytes(b"image")

        argv = ["distribute", action, "--profile", str(ROOT/f"profiles/{preset}.json")]
        if arch:
            argv += ["--arch", arch]
        out = io.StringIO()
        with mock.patch.object(distribute, "Path", side_effect=mapped), \
                mock.patch.object(distribute, "ROOT", self.root/"src"), \
                mock.patch.object(distribute.os, "geteuid", return_value=1000), \
                mock.patch.object(distribute, "build_disk", side_effect=write), \
                mock.patch.object(distribute, "cache_image", side_effect=write), \
                mock.patch.object(distribute, "run", side_effect=write), \
                mock.patch("sys.argv", argv), mock.patch("sys.stdout", out):
            distribute.main()
        return out.getvalue().split()[1]

    def test_disk_and_iso_carry_the_profile_and_the_cache_does_not(self):
        rev12 = REVISION[:12]
        self.assertEqual(self.build("disk", "minimal"), f"orcaos-{rev12}-amd64-minimal.qcow2")
        self.assertEqual(self.build("disk", "developer"), f"orcaos-{rev12}-amd64.qcow2")
        self.assertEqual(self.build("iso", "minimal"), f"orcaos-{rev12}-amd64-minimal.iso")
        self.assertEqual(self.build("iso", "developer"), f"orcaos-{rev12}-amd64.iso")
        self.assertEqual(self.build("cache", "minimal"), f"orcaos-{rev12}-amd64.cache.iso")
        self.assertEqual(downloads.describe(Path(f"orcaos-{rev12}-amd64-minimal.qcow2"))["preset"], "minimal")
        self.assertEqual(sorted(os.listdir(self.root/"out")), sorted([
            f"orcaos-{rev12}-amd64-minimal.qcow2", f"orcaos-{rev12}-amd64.qcow2",
            f"orcaos-{rev12}-amd64-minimal.iso", f"orcaos-{rev12}-amd64.iso", f"orcaos-{rev12}-amd64.cache.iso"]))

    def test_arm64_names_carry_arm64_and_profile(self):
        rev12 = REVISION[:12]
        self.assertEqual(self.build("disk", "developer", arch="arm64"), f"orcaos-{rev12}-arm64.qcow2")
        self.assertEqual(self.build("disk", "minimal", arch="arm64"), f"orcaos-{rev12}-arm64-minimal.qcow2")
        self.assertEqual(self.build("iso", "developer", arch="arm64"), f"orcaos-{rev12}-arm64.iso")
        self.assertEqual(self.build("cache", "minimal", arch="arm64"), f"orcaos-{rev12}-arm64.cache.iso")
        info = downloads.describe(Path(f"orcaos-{rev12}-arm64-minimal.qcow2"))
        self.assertEqual((info["arch"], info["preset"]), ("arm64", "minimal"))


if __name__ == "__main__":
    unittest.main()
