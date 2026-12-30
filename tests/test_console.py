"""The first-boot failure menu and its log (review finding 16).

The menu runs the real orcaos.console.recover in its own process on a
canonical pseudo-terminal, as on the guest's serial console.
"""
import os
from pathlib import Path
import pty
import select
import subprocess as sp
import sys
import tempfile
import time
import unittest
from unittest import mock

from orcaos import console

ROOT = Path(__file__).resolve().parents[1]
MENU = """
import sys
sys.path.insert(0, {root!r})
from pathlib import Path
from orcaos import console
console.STATE = Path({state!r})
console.LOG = console.STATE/"setup-failures.log"
result = console.recover("installing packages", "APT-INSTALL", ValueError("APT-INSTALL"), wait={wait})
print("RESULT", result, flush=True)
"""


class Menu(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.state = Path(work.name)

    def menu(self, *writes, wait=2):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        script = MENU.format(root=str(ROOT), state=str(self.state), wait=wait)
        proc = sp.Popen([sys.executable, "-B", "-c", script], stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        output = b""

        def read(until):
            nonlocal output
            while time.monotonic() < until:
                if select.select([master], [], [], 0.05)[0]:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        return
                    if not chunk:
                        return
                    output += chunk
                elif proc.poll() is not None:
                    return
        limit = time.monotonic()+10
        while b"powers off in" not in output and time.monotonic() < limit:
            read(time.monotonic()+0.1)
        started = time.monotonic()
        for data in writes:
            os.write(master, data)
            read(time.monotonic()+0.2)
        read(time.monotonic()+wait+10)
        code = proc.wait(timeout=5)
        return code, output.decode(errors="replace"), time.monotonic()-started

    def test_partial_answer_and_end_of_file_key_still_times_out(self):
        # The reviewer's case: r, then the terminal's EOF character, no Enter.
        code, out, elapsed = self.menu(b"r\x04", wait=1)
        self.assertEqual(code, 0, out)
        self.assertIn("no answer. Powering off", out)
        self.assertIn("RESULT False", out)
        self.assertLess(elapsed, 5)

    def test_partial_answer_completed_later_retries(self):
        code, out, _ = self.menu(b"r\x04", b"\n")
        self.assertIn("RESULT True", out)

    def test_overlong_line_is_ignored(self):
        code, out, _ = self.menu(b"r" * 300 + b"\n", b"p\n")
        self.assertIn("type r, d or p and press Enter", out)
        self.assertIn("RESULT False", out)
        self.assertNotIn("retrying setup", out)


class Log(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.state = Path(work.name)/"state"
        self.state.mkdir(mode=0o700)
        self.log = self.state/"setup-failures.log"
        patcher = mock.patch.multiple(console, STATE=self.state, LOG=self.log)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_private_mode_is_enforced_on_an_existing_file(self):
        self.log.write_text("")
        os.chmod(self.log, 0o644)
        console.record("checking", "ROOT-DISK")
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        self.assertIn("while checking: ROOT-DISK", self.log.read_text())

    def test_links_and_special_files_are_not_written(self):
        target = self.state.parent/"elsewhere"
        target.write_text("keep\n")
        os.symlink(target, self.log)
        console.record("checking", "ROOT-DISK")
        self.log.unlink()
        os.link(target, self.log)
        console.record("checking", "ROOT-DISK")
        self.assertEqual(target.read_text(), "keep\n")
        self.log.unlink()
        os.mkfifo(self.log)
        started = time.monotonic()
        console.record("checking", "ROOT-DISK")  # no reader: must not block
        self.assertLess(time.monotonic()-started, 1)

    def test_the_log_is_bounded(self):
        for index in range(3000):
            console.record(f"step {index}", "X" * 40)
        size = self.log.stat().st_size
        self.assertLessEqual(size, console.LOG_LIMIT)
        self.assertIn("step 2999", self.log.read_text())
        self.assertTrue(self.log.read_text().split("\n")[0].endswith("X" * 40))

    def test_details_leave_out_command_arguments(self):
        error = sp.CalledProcessError(22, ["curl", "-H", "Authorization: Bearer secret-token", "https://x/?k=v"],
                                      output="secret output")
        lines = console.details("downloading", "Locked download failed", error)
        text = "\n".join(lines)
        self.assertIn("Error: curl exited with status 22", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("k=v", text)


if __name__ == "__main__":
    unittest.main()
