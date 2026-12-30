"""orcaos --version names the OrcaOS commit (finding 26)."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from orcaos import cli

COMMIT = "0123456789abcdef0123456789abcdef01234567"


class Version(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.etc, self.state, self.root = root/"etc", root/"state", root/"src"
        for folder in (self.etc, self.state, self.root):
            folder.mkdir()
        patcher = mock.patch.multiple(cli, ETC=self.etc, STATE=self.state, ROOT=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def main(self, *args):
        with mock.patch.object(cli.sys, "argv", ["orcaos", "--version", *args]), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            cli.main()
        return out.getvalue()

    def test_guest_shows_commit_profile_lock_and_generation(self):
        (self.etc/"build.json").write_text(json.dumps(dict(commit=COMMIT, lock="ab"*32, profile={"preset": "minimal"})))
        (self.state/"state.json").write_text(json.dumps(dict(generation="g"*32)))
        self.assertEqual(self.main(), f"OrcaOS 0123456789ab (profile minimal, lock {'ab'*32}, generation {'g'*32})\n")
        self.assertEqual(json.loads(self.main("--json"))["generation"], "g"*32)

    def test_guest_state_unreadable_without_sudo(self):
        (self.etc/"build.json").write_text(json.dumps(dict(commit=COMMIT, lock="ab", profile={"preset": "developer"})))
        with mock.patch.object(cli, "read", side_effect=[json.loads((self.etc/"build.json").read_text()),
                                                          PermissionError()]):
            self.assertEqual(self.main(), "OrcaOS 0123456789ab (profile developer, lock ab)\n")

    def test_exported_kit_uses_its_revision_file(self):
        (self.root/"REVISION").write_text(COMMIT+"\n")
        self.assertEqual(self.main(), "OrcaOS 0123456789ab\n")


if __name__ == "__main__":
    unittest.main()
