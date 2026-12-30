"""Finding 12: thin guests download only the locked archives and tools their profile installs."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from orcaos import packages, profile, transaction
from orcaos.common import ROOT, read
from vm import acquire


def load_tool(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(ROOT/"tools"/name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class PlanningIndex(unittest.TestCase):
    def test_shipped_indexes_cover_each_lock_exactly(self):
        for arch in ("amd64", "arm64"):
            text = packages.planning_index(arch)
            lock = read(ROOT/"locks"/arch/"apt.json")
            self.assertEqual(text.count("\nSHA256: "), len(lock))
            self.assertIn("Package: sudo\nVersion: "+lock["sudo"][0]+"\n", text)
            self.assertIn("Filename: ./"+lock["sudo"][2]+".deb\n", text)

    def test_unknown_fields_and_line_breaks_are_refused(self):
        lock = {"tool": ["1", "pool/main/t/tool/tool_1_all.deb", "a" * 64, "10"]}
        for fields in ({"tool": {"Description": "x"}}, {"tool": {"Depends": "a\nPackage: evil"}}, {}):
            def fake(path, fields=fields):
                return lock if path.name == "apt.json" else fields
            with patch.object(packages, "read", fake), self.assertRaisesRegex(ValueError, "APT-INDEX"):
                packages.planning_index("amd64")

    def test_required_returns_only_what_apt_would_install(self):
        lock = read(ROOT/"locks/amd64/apt.json")
        plan = profile.resolve(read(ROOT/"profiles/minimal.json"), "amd64")
        simulation = "\n".join(["NOTE: simulation", f"Inst sudo [1.0] ({lock['sudo'][0]} local [amd64])",
                                f"Inst git ({lock['git'][0]} local [amd64])", "Conf git"])
        calls = []

        def run(*args, **kwargs):
            calls.append(args)
            return simulation if "-s" in args else ""
        with tempfile.TemporaryDirectory() as state, patch.object(packages, "STATE", Path(state)), \
                patch.object(packages, "run", run):
            found = packages.required(plan, "amd64")
            self.assertEqual(list(Path(state).iterdir()), [])
        self.assertEqual(found, {"git": lock["git"], "sudo": lock["sudo"]})
        install = calls[-1]
        self.assertIn("sudo="+lock["sudo"][0], install)
        with tempfile.TemporaryDirectory() as state, patch.object(packages, "STATE", Path(state)), \
                patch.object(packages, "run", lambda *a, **k: "Inst not-locked (1 x [amd64])" if "-s" in a else ""):
            with self.assertRaisesRegex(ValueError, "APT-UNLOCKED"):
                packages.required(plan, "amd64")


class Acquire(unittest.TestCase):
    def test_only_selected_archives_and_vendors_are_fetched(self):
        locks = ROOT/"locks/amd64"
        lock = read(locks/"apt.json")
        vendor = read(locks/"vendor.json")
        fetched = []

        def fetch(dest, url, sha, size, *args):
            fetched.append(sha)
            with dest.open("wb") as out:
                out.truncate(int(size))  # sparse, with the locked size
        with tempfile.TemporaryDirectory() as work, patch.object(acquire, "fetch", fetch):
            acquire.acquire(locks, Path(work)/"cache", only={lock["git"][2], lock["sudo"][2]},
                            skip_vendors=set(vendor) - {"orca-ide"})
        self.assertEqual(sorted(fetched), sorted([lock["git"][2], lock["sudo"][2], vendor["orca-ide"]["sha256"]]))


class AddLater(unittest.TestCase):
    def test_missing_archives_are_fetched_from_live_then_snapshot_and_verified(self):
        lock = read(ROOT/"locks/amd64/apt.json")
        calls = []
        with tempfile.TemporaryDirectory() as state, \
                patch.object(transaction, "STATE", Path(state)), \
                patch.object(transaction, "CACHE", Path(state)/"cache"), \
                patch.object(transaction, "ARCH", "amd64"), \
                patch.object(transaction, "wait_dhcp", return_value=True), \
                patch.object(transaction, "missing_archives", return_value={"git": lock["git"]}), \
                patch.object(transaction, "verify") as verify, \
                patch("vm.acquire.fetch", lambda dest, urls, sha, size, staging: calls.append((dest, urls, sha))):
            transaction.fetch_archives({"needed": {}})
        (dest, urls, sha), = calls
        self.assertEqual(sha, lock["git"][2])
        self.assertTrue(urls[0].startswith("https://archive.ubuntu.com/ubuntu/pool/"))
        self.assertTrue(urls[1].startswith("https://snapshot.ubuntu.com/ubuntu/"))
        verify.assert_called_once()

    def test_offline_add_is_explained(self):
        with patch.object(transaction, "missing_archives", return_value={"git": ["1", "p", "a" * 64, "1"]}), \
                patch.object(transaction, "wait_dhcp", return_value=False):
            with self.assertRaisesRegex(ValueError, "INTERNET UNAVAILABLE"):
                transaction.fetch_archives({"needed": {}})


class Resolver(unittest.TestCase):
    def test_index_matches_version_and_digest_and_refuses_injection(self):
        tool = load_tool("resolve-apt")
        lock = {"a": ["1", "pool/main/a/a_1_all.deb", "f" * 64, "5"]}
        good = "Package: a\nVersion: 1\nFilename: pool/main/a/a_1_all.deb\nSHA256: " + "f" * 64 + \
               "\nSize: 5\nDepends: b\nDescription: x\n"
        self.assertEqual(tool.index(lock, good), {"a": {"Depends": "b"}})
        other = good.replace("Version: 1", "Version: 2")
        self.assertEqual(tool.index(lock, other, partial=True), {})
        with self.assertRaises(SystemExit):
            tool.index(lock, other)


if __name__ == "__main__":
    unittest.main()


class FirstBoot(unittest.TestCase):
    def test_first_boot_fetches_only_the_plan(self):
        from vm import firstboot
        lock = read(ROOT/"locks/amd64/apt.json")
        vendor = read(ROOT/"locks/amd64/vendor.json")
        plan = profile.resolve(read(ROOT/"profiles/minimal.json"), "amd64")
        seen = {}
        with patch.multiple(firstboot, ARCH="amd64", wait_dhcp=lambda: True,
                            checks=lambda user: {"dhcp": "ok"},
                            required=lambda p: {"git": lock["git"]},
                            acquire=lambda locks, cache, **kw: seen.update(kw)):
            firstboot.download("orca", Path("/nonexistent"), plan)
        self.assertEqual(seen["only"], {lock["git"][2]})
        self.assertEqual(set(vendor) - seen["skip_vendors"], set(plan["vendor"]) & set(vendor))
        self.assertIn("node", seen["skip_vendors"])
        self.assertIn("chrome", seen["skip_vendors"])


class UpgradedPastPin(unittest.TestCase):
    """Batch 1 follow-up A2: add and remove keep packages that Ubuntu updates moved past their pins."""

    def test_upgraded_packages_are_not_downgraded(self):
        plan = {"packages": {"curl": "8.0-1", "git": "2.0-1", "sudo": "1.0-1", "golang-go": "2:1.24"}}
        rows = "\n".join(["ii \tcurl\t8.0-1ubuntu0.1", "ii \tgit\t2.0-1", "ii \tsudo\t0.9-1",
                          "rc \tgolang-go\t2:1.30"])
        with patch.object(packages, "run", return_value=rows), \
                patch.object(packages, "newer", lambda version, pinned: version > pinned):
            self.assertEqual(packages.requested(plan), ["git=2.0-1", "sudo=1.0-1", "golang-go=2:1.24"])

    def test_preflight_requests_skip_upgraded_packages(self):
        plan = {"packages": {"curl": "8.0-1", "git": "2.0-1"}, "groups": ["core"]}
        calls = []

        def run(*args, **kwargs):
            calls.append(args)
            if args[0] == "dpkg-query" and "${db:Status-Abbrev}\\t${Package}\\t${Version}\\n" in args[2]:
                return "ii \tcurl\t8.0-1ubuntu0.1\nii \tgit\t1.0-1"
            if "-s" in args:
                return "Inst git [1.0-1] (2.0-1 local [all])"
            return ""
        with tempfile.TemporaryDirectory() as state, patch.object(packages, "run", run), \
                patch.object(packages, "index", return_value=Path(state)), \
                patch.object(packages, "ARCH", "amd64"), \
                patch.object(packages, "newer", lambda version, pinned: version > pinned), \
                patch.object(packages, "read", return_value={"git": ["2.0-1", "p", "a" * 64, "1"]}):
            resolved = dict(apt={"git": ["2.0-1", "p", "a" * 64, "1"]}, aligned={}, needed={})
            cmd, args, changes, added = packages.apt_preflight(plan, resolved=resolved)
        self.assertEqual(args, ["install", "git=2.0-1"])
        self.assertEqual(changes, {"git": "2.0-1"})
