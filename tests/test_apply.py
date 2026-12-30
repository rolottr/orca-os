"""The real package transaction for both shipped profiles on both architectures.

tests/apply_guest.py runs bin/orcaos apply, add, remove, update resume and
rollback, and the first-setup call that vm/firstboot.py and stick/enroll.py make,
through the real transaction.apply. Only the guest boundary is modelled: APT and
dpkg, downloads, file digests and guest services. Each package change must run
the real package resolver once, and its one result must reach both the download
and the final dry run.
"""
import json
import subprocess as sp
import sys
import unittest

from tests.support import ROOT

CHANGES = ("first setup stopped halfway", "first setup resumed after reboot", "add", "remove",
           "add stopped before any change", "add stopped halfway", "resume")
NO_PACKAGE_CHANGE = ("unchanged apply", "rollback")
INTERRUPTED = ("first setup stopped halfway", "add stopped before any change", "add stopped halfway")
GROUPS = {"minimal": ["core"], "developer": ["core", "developer"]}


class RealTransaction(unittest.TestCase):
    def run_guest(self, arch):
        result = sp.run([sys.executable, "-B", "-m", "tests.apply_guest", arch], cwd=ROOT,
                        capture_output=True, text=True, timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        return json.loads(result.stdout)

    def test_both_profiles_on_both_architectures(self):
        for arch in ("amd64", "arm64"):
            report = self.run_guest(arch)
            self.assertEqual(report["unexpected"], [], arch)
            self.assertEqual(sorted(report["profiles"]), ["developer", "minimal"])
            for preset, steps in report["profiles"].items():
                self.assertEqual(sorted(steps), sorted(CHANGES+NO_PACKAGE_CHANGE))
                for name, step in steps.items():
                    with self.subTest(arch=arch, profile=preset, step=name):
                        self.check(preset, name, step)

    def check(self, preset, name, step):
        if name in INTERRUPTED:
            self.assertEqual(step["error"], "interrupted: power lost during apt-get install")
            self.assertTrue(step["pending"])
        else:
            self.assertIsNone(step["error"])
            self.assertFalse(step["pending"])
            self.assertTrue(step["installed_matches_plan"])
            self.assertEqual(step["current"], step["generation"])
        if name in NO_PACKAGE_CHANGE:
            self.assertEqual(step["resolutions"], 0)
            self.assertEqual(step["offline"], [])
            return
        # The real resolver ran once, and its result reached both consumers.
        self.assertEqual(step["resolutions"], 1)
        self.assertTrue(step["same_result"])
        self.assertTrue(step["resolved_matches_planning"])
        # The final dry run used the offline index built from the fetched archives.
        self.assertEqual(len(step["offline"]), 1)
        self.assertEqual(step["offline"][0]["installs"], step["needed"])
        if name == "first setup stopped halfway":
            self.assertGreater(len(step["needed"]), 5)
            self.assertEqual(step["downloads"], len(step["needed"]))
        if name == "first setup resumed after reboot":
            self.assertEqual(step["downloads"], 0)
            self.assertEqual(step["groups"], GROUPS[preset])
        if name in ("add", "resume"):
            self.assertTrue(step["needed"])
            self.assertEqual(step["added"], step["needed"])
            self.assertEqual(step["groups"], GROUPS[preset]+["go"])
        if name == "remove":
            self.assertTrue(step["removed"])
            self.assertEqual(step["planning"][0]["removes"], step["removed"])
            self.assertEqual(step["groups"], GROUPS[preset])


if __name__ == "__main__":
    unittest.main()
