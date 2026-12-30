"""e2e and qualification runs record first-boot failures and answer the menu at once."""
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

from e2e import run
from orcaos import console

ROOT = Path(__file__).resolve().parents[1]

# A guest console: prints what vm/firstboot.py prints on a failure, then
# waits for the menu answer like orcaos/console.py. It powers off (exit 0)
# on p and gives up after 8 seconds with exit 3.
GUEST = r"""
import os, select, sys, time
for line in sys.argv[1:]:
    sys.stdout.write(line + "\r\n")
sys.stdout.flush()
deadline = time.monotonic() + 8
got = b""
while time.monotonic() < deadline:
    if select.select([0], [], [], 0.1)[0]:
        got += os.read(0, 64)
        if got.startswith(b"p"):
            sys.stdout.write("powering off\r\n")
            sys.stdout.flush()
            sys.exit(0)
sys.exit(3)
"""


class Menu(unittest.TestCase):
    def test_the_harness_matches_the_guest_prompt(self):
        out = io.StringIO()
        with mock.patch.object(console, "record"), mock.patch("sys.stdout", out), \
                mock.patch.object(console.select, "select", return_value=([], [], [])):
            console.recover("installing packages", "APT-INSTALL", ValueError("APT-INSTALL"), stream=io.StringIO(), wait=1)
        self.assertIn(run.SETUP_MENU.decode(), out.getvalue())


class FailureRecord(unittest.TestCase):
    def test_every_step_the_guest_names_is_known(self):
        named = set()
        for source in ("vm/firstboot.py", "stick/enroll.py"):
            text = (ROOT/source).read_text()
            named |= set(re.findall(r'step\("([^"]+)"\)', text)) | set(re.findall(r'STEP *= *"([^"]+)"', text))
        self.assertGreater(len(named), 8)
        self.assertEqual(named - set(run.SETUP_STEPS), set())

    def test_common_failures_keep_step_and_family_without_console_text(self):
        cases = [
            (b"waiting for the network: ORCAOS INTERNET UNAVAILABLE dhcp",
             dict(step="waiting for the network", reason="INTERNET-UNAVAILABLE", checks=["dhcp"])),
            (b"waiting for the network: ORCAOS INTERNET UNAVAILABLE dns https",
             dict(step="waiting for the network", reason="INTERNET-UNAVAILABLE", checks=["dns", "https"])),
            (b"downloading locked packages and tools: ORCAOS INTERNET UNAVAILABLE curl exit 6 for "
             b"https://example.invalid/a?token=SECRET and https://example.invalid/b",
             dict(step="downloading locked packages and tools", reason="INTERNET-UNAVAILABLE", curl_exit=6)),
            (b"downloading locked packages and tools: Locked download failed, curl exit 22 for https://example.invalid/x",
             dict(step="downloading locked packages and tools", reason="DOWNLOAD-FAILED", curl_exit=22)),
            (b"installing the selected tools: APT-INSTALL",
             dict(step="installing the selected tools", reason="APT-INSTALL")),
            (b"creating the operator account: CalledProcessError",
             dict(step="creating the operator account", reason="CalledProcessError")),
            (b"/home/orca/SECRET: password SECRET \x1b[31m" + b"A"*500,
             dict(step="other", reason="unrecognized")),
        ]
        for tail, expected in cases:
            record = run.setup_failure(b"ORCAOS SETUP FAILED while " + tail, 2)
            self.assertEqual(record, dict(cycle=2, **expected), tail)
            self.assertNotIn("SECRET", json.dumps(record))


class Announcements(unittest.TestCase):
    def test_a_failure_line_that_quotes_a_marker_is_not_the_marker(self):
        quoted = b"ORCAOS SETUP FAILED while waiting for the network: ORCAOS INTERNET UNAVAILABLE dhcp\r\n"
        self.assertFalse(run.announced(quoted, b"ORCAOS INTERNET UNAVAILABLE"))
        # Kernel messages can share a serial line with a real announcement.
        self.assertTrue(run.announced(b"[   9.1] audit: x ORCAOS READY\r\n", b"ORCAOS READY"))
        self.assertTrue(run.announced(quoted + b"ORCAOS INTERNET UNAVAILABLE dns\r\n", b"ORCAOS INTERNET UNAVAILABLE"))


class SerialLoop(unittest.TestCase):
    """run.execute() reading a guest console that fails first setup."""

    def execute(self, lines, **kw):
        report = dict(isolated=False, exits=[], observations=[])
        command = [sys.executable, "-I", "-c", GUEST, *lines]
        with tempfile.TemporaryDirectory() as path, \
                mock.patch.object(run.vm, "command", lambda path, cfg: command), \
                mock.patch.object(run.vm, "poweroff", lambda path, cfg, proc: proc.terminate()):
            started = time.monotonic()
            with self.assertRaises(ValueError) as error:
                run.execute(Path(path), {}, "Q1", 1, report, time.monotonic()+60, **kw)
        return str(error.exception), report, time.monotonic()-started

    FAILURE = ["OrcaOS checking the virtual hardware",
               "ORCAOS SETUP FAILED while waiting for the network: ORCAOS INTERNET UNAVAILABLE dhcp",
               "OrcaOS setup stopped while waiting for the network. The disk and finished downloads are kept.",
               "OrcaOS on this console type r and Enter to retry now, d for details or p to power off. "
               "Without an answer the VM powers off in 10 minutes."]

    def check(self, kw):
        reason, report, took = self.execute(self.FAILURE, **kw)
        self.assertEqual(reason, "SETUP-FAILED")
        self.assertEqual(report["exits"], [0])  # the guest powered off on p
        self.assertLess(took, 6)
        self.assertEqual(report["setup_failures"], [dict(cycle=1, step="waiting for the network",
                                                         reason="INTERNET-UNAVAILABLE", checks=["dhcp"])])

    def test_a_normal_run_answers_the_menu_and_keeps_the_failure(self):
        self.check({})

    def test_an_interrupted_enrollment_run_answers_the_menu_too(self):
        self.check(dict(stop_enrollment=True))

    def test_an_interrupted_enrollment_run_answers_the_menu_for_any_failure(self):
        lines = [self.FAILURE[0], "ORCAOS SETUP FAILED while creating the operator account: EXISTING-HOME",
                 *self.FAILURE[2:]]
        reason, report, took = self.execute(lines, stop_enrollment=True)
        self.assertEqual((reason, report["exits"]), ("SETUP-FAILED", [0]))
        self.assertLess(took, 6)
        self.assertEqual(report["setup_failures"], [dict(cycle=1, step="creating the operator account",
                                                         reason="EXISTING-HOME")])


if __name__ == "__main__":
    unittest.main()
