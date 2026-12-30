"""Recovery advice must be something the named command accepts and that resolves the error."""
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from orcaos import cli, common, errors, profile, recovery, transaction

ROOT = Path(__file__).resolve().parents[1]


def orcaos_vm_create(arch, cpu):
    """The error code bin/orcaos-vm create stops with, in an empty private VM folder."""
    with tempfile.TemporaryDirectory() as home:
        os.chmod(home, 0o700)
        env = {**os.environ, "ORCAOS_HOME": home, "ORCAOS_IMAGES": home+"/images"}
        done = subprocess.run([sys.executable, "-B", str(ROOT/"bin/orcaos-vm"), "create", "--arch", arch,
                               "--profile", "minimal", "--cpu", cpu],
                              capture_output=True, text=True, timeout=60, env=env)
    return (done.stdout+done.stderr).strip().splitlines()[-1].split(":")[0]


class CpuAdvice(unittest.TestCase):
    def suggested(self, text):
        return set(re.findall(r"--cpu ([A-Za-z0-9-]+)", text))

    def test_every_suggested_model_is_accepted_by_orcaos_vm(self):
        hints = [errors.text(code) for code in ("HW-SSE42-REQUIRED", "HW-X86-V3-REQUIRED",
                                                 "HW-ARM64-DOTPROD-LSE-REQUIRED", "HW-FLAGS", "HW-OTHER", "CPU")]
        models = set().union(*map(self.suggested, hints))
        self.assertEqual(models, {"max"})
        for arch in ("amd64", "arm64"):
            for model in models:
                # Past the CPU check, create stops at the missing base image.
                self.assertNotEqual(orcaos_vm_create(arch, model), "CPU", (arch, model))

    def test_models_named_by_the_cpu_error_are_the_accepted_ones(self):
        hint = errors.text("CPU")
        for arch, model in (("amd64", "Nehalem"), ("amd64", "qemu64"), ("arm64", "cortex-a72")):
            self.assertIn(model, hint)
            self.assertNotEqual(orcaos_vm_create(arch, model), "CPU", (arch, model))
        # The old advice named a model orcaos-vm refuses.
        self.assertEqual(orcaos_vm_create("amd64", "host"), "CPU")
        self.assertNotIn("--cpu host", hint)


class ResumeWithChangedLocks(unittest.TestCase):
    """sudo orcaos update resume when the pending plan no longer matches the files in /opt/orcaos."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        state = Path(work.name)
        p = json.loads((ROOT/"profiles/minimal.json").read_text())
        plan = profile.resolve(p, "amd64")
        plan["lock"] = "0"*64  # planned from other lock files
        self.pending = state/"pending"
        self.pending.write_text(json.dumps(dict(plan=plan, overrides={}, baseline={})))
        (state/"state.json").write_text(json.dumps(dict(generation="a"*32, plan=plan)))
        for patcher in (mock.patch.object(cli, "guard", lambda: "orca"),
                        mock.patch.object(recovery, "guard", lambda: "orca"),
                        mock.patch.object(transaction, "guard", lambda: "orca"),
                        mock.patch.object(recovery, "PENDING", self.pending),
                        mock.patch.object(transaction, "PENDING", self.pending),
                        mock.patch.object(transaction, "CURRENT", state/"state.json"),
                        mock.patch.object(transaction, "STATE", state),
                        mock.patch.object(transaction, "ARCH", "amd64"),
                        mock.patch.object(transaction, "resolve",
                                          lambda p, overrides=None: profile.resolve(p, "amd64", overrides)),
                        mock.patch.object(common, "updating", lambda: False),
                        mock.patch.object(recovery, "run", lambda *a, **k: ""),
                        mock.patch.object(transaction, "run", lambda *a, **k: ""),
                        mock.patch.object(transaction, "hardware", lambda plan: None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_advice_names_the_files_and_a_resume_that_can_work(self):
        before = self.pending.read_text()
        with mock.patch.object(sys, "argv", ["orcaos", "update", "resume", "--json"]), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out, \
                self.assertRaises(SystemExit) as stop:
            cli.main()
        self.assertEqual(stop.exception.code, 1)
        result = json.loads(out.getvalue())
        self.assertEqual(result["error"], "RESUME-LOCK")
        self.assertIn("lock files", result["message"])
        self.assertNotIn("Another OrcaOS change is running", result["message"])
        self.assertIn("sudo orcaos update resume", result["next_step"])
        self.assertIn("restore a backup", result["next_step"])
        self.assertEqual(self.pending.read_text(), before)


if __name__ == "__main__":
    unittest.main()
