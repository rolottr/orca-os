"""A saved VM restarts from its own receipts, whatever state the checkout is in (finding 10)."""
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from orcaos.common import ROOT, read
from vm import prebuilt
from vm.keys import create_identity
from tests.support import FakeDocker, host_key, load_script

IMAGE = "sha256:"+"b" * 64


class PrebuiltRestart(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.starter = load_script("orcaos-start")
        self.state = self.root/".orcaos-minimal"
        self.state.mkdir(mode=0o700)
        self.profile = read(ROOT/"profiles/minimal.json")
        build = dict(schema=1, revision="a" * 40, platform="linux/amd64", arch="amd64",
                     profile=self.profile, lock="0" * 64, cloud="1" * 64)
        self.record = dict(build=build, image=IMAGE, tool="sha256:"+"c" * 64,
                           sha256={name: "2" * 64 for name in prebuilt.FILES})
        machine = str(uuid.uuid4())
        self.name = "orcaos-"+machine
        public = create_identity(self.state)
        (self.state/"guest.json").write_text(json.dumps(dict(machine=machine, image=IMAGE, platform="linux/amd64",
                                                             public=public, prebuilt=self.record)))
        os.chmod(self.state/"guest.json", 0o600)
        self.docker = FakeDocker(self.root, host_key=host_key(self.root))
        data = self.docker.data()
        data["images"][self.name] = IMAGE
        data["labels"] = {IMAGE: prebuilt.labels(build, "2" * 64)}
        data["volumes"][self.name] = {"Name": self.name, "Driver": "local", "Options": None,
                                      "Labels": {"org.orcaos.minimal.uid": str(os.getuid()),
                                                 "org.orcaos.image": IMAGE}}
        self.docker.state.write_text(json.dumps(data))
        for target in (self.starter, prebuilt):
            # Any live Git comparison would fail, as in a dirty or moved checkout.
            patcher = patch.object(target, "version", side_effect=AssertionError("live Git consulted"))
            patcher.start()
            self.addCleanup(patcher.stop)
        shell = patch.object(self.starter, "shell", return_value=0)
        shell.start()
        self.addCleanup(shell.stop)

    def start(self, profile=None, requested=None):
        lock = os.open(self.state, os.O_DIRECTORY)
        self.addCleanup(os.close, lock)
        self.starter.start(self.docker.command, "linux/amd64", self.state, "minimal", profile, None, requested,
                           False, lock)

    def test_restart_uses_saved_receipt_without_git(self):
        self.start()
        run, = self.docker.data()["runs"]
        self.assertEqual(run[-4:], ["--size", "minimal", "--memory", "8192"])

    def test_matching_profile_and_receipt_are_accepted_and_others_refused(self):
        self.start(profile=self.profile, requested=self.record)
        developer = read(ROOT/"profiles/developer.json")
        with self.assertRaisesRegex(ValueError, "another build"):
            self.start(profile=developer)
        other = dict(self.record, image="sha256:"+"d" * 64)
        with self.assertRaisesRegex(ValueError, "another build"):
            self.start(requested=other)

    def test_receipt_check_can_skip_live_git(self):
        image = self.root/"image"
        image.mkdir(mode=0o700)
        for name in prebuilt.FILES:
            (image/name).write_bytes(b"x")
            os.chmod(image/name, 0o600)
        (image/"build.json").write_text(json.dumps(self.record))
        os.chmod(image/"build.json", 0o600)
        (image/"SHA256SUMS").write_text(prebuilt.checksums(image, self.record["sha256"]))
        os.chmod(image/"SHA256SUMS", 0o600)
        self.assertEqual(prebuilt.receipt(image, "linux/amd64", source=False), self.record)
        with self.assertRaisesRegex(AssertionError, "live Git"):
            prebuilt.receipt(image, "linux/amd64")
        with self.assertRaisesRegex(ValueError, "Incompatible"):
            prebuilt.receipt(image, "linux/arm64", source=False)


class GitIgnore(unittest.TestCase):
    # .gitignore belongs to a Git checkout. The installer kit leaves it out,
    # and the suite also runs inside the kit.
    @unittest.skipUnless((ROOT/".git").exists(), "not a Git checkout")
    def test_files_tools_write_are_ignored(self):
        patterns = (ROOT/".gitignore").read_text().split()
        for pattern in ("orcaos-profile.json", "__pycache__/"):
            self.assertIn(pattern, patterns)


if __name__ == "__main__":
    unittest.main()
