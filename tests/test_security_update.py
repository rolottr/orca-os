"""sudo orcaos security-update: the real CLI, the real writer lock and updates.now().

Only paths are moved. guard() is replaced because it checks the guest's
identity (EFI, instance files, payload digests), which no test host has.
apt-get and unattended-upgrade are small scripts that record each call and
whether the OrcaOS writer lock was held while they ran. RealApt runs the real
apt-get where there is one (Debian and Ubuntu), against sources it cannot
reach, because only the real apt-get shows how it reports a failed refresh.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]

PRELUDE = r"""
import sys, json
from pathlib import Path
sys.path.insert(0, sys.argv[1])
work = Path(sys.argv[2])
sys.argv = ["orcaos", *sys.argv[3:]]
from orcaos import cli, common, updates as u
cli.guard = lambda: "operator"
cli.STATE = work/"state"
common.updating = lambda: (work/"updating").exists()
u.ROOTFS = work/"root"
u.COMPLETE, u.PENDING = work/"setup-complete", work/"state/pending"
u.APT_GET, u.UNATTENDED = str(work/"apt-get"), str(work/"unattended-upgrade")
u.MARK, u.UBUNTU_MARK, u.LOG = work/"mark", work/"ubuntu-mark", work/"u.log"
u.kernel = lambda *a, **k: None
cli.main()
"""

# Records its name and arguments, and whether another process could take the
# writer lock at that moment (it must not: the CLI holds it for the whole run).
FAKE = """#!{python}
import fcntl, os, sys
with open({log!r}, "a") as log, open({writer!r}, "a") as mutex:
    try:
        fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held = "free"
    except BlockingIOError:
        held = "locked"
    log.write(" ".join([os.path.basename(sys.argv[0]), *sys.argv[1:], held]) + "\\n")
# Like apt-get and unattended-upgrade, report progress on stdout.
print("Reading package lists... Done", flush=True)
# The command runs with a clean environment, so a test asks for a failure with a file.
sys.exit(100 if os.path.exists(sys.argv[0] + ".fail") else 0)
"""


class Harness(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        (self.work/"state").mkdir()
        (self.work/"setup-complete").touch()
        self.log = self.work/"calls"
        from orcaos import updates
        policy = self.work/"root"/updates.APT_POLICY
        policy.parent.mkdir(parents=True)
        policy.write_text(updates.POLICY)
        self.policy = policy
        for name in ("apt-get", "unattended-upgrade"):
            path = self.work/name
            path.write_text(FAKE.format(python=sys.executable, log=str(self.log),
                                        writer=str(self.work/"state/writer")))
            path.chmod(0o755)

    def orcaos(self, *args):
        return subprocess.run([sys.executable, "-I", "-c", PRELUDE, str(ROOT), str(self.work), *args],
                              capture_output=True, text=True, timeout=60)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


class SecurityUpdateNow(Harness):

    def test_refreshes_lists_then_installs_while_holding_the_lock(self):
        done = self.orcaos("security-update", "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.calls(), ["apt-get update --error-on=any locked", "unattended-upgrade -v locked"])
        self.assertEqual(json.loads(done.stdout)["security_update"], "finished")
        # Progress from apt-get and unattended-upgrade goes to stderr, never into the JSON.
        self.assertEqual(done.stderr.count("Reading package lists"), 2)

    def test_reports_updates_that_need_a_restart(self):
        (self.work/"mark").write_text("libc6\n")
        done = self.orcaos("security-update", "--json")
        self.assertEqual(json.loads(done.stdout)["restart_required"], ["libc6"])

    def test_refused_before_setup_has_finished(self):
        (self.work/"setup-complete").unlink()
        done = self.orcaos("security-update", "--json")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(json.loads(done.stdout)["error"], "SETUP-INCOMPLETE")
        self.assertEqual(self.calls(), [])

    def test_refused_while_an_orcaos_change_is_unfinished(self):
        (self.work/"state/pending").write_text("{}")
        done = self.orcaos("security-update", "--json")
        self.assertEqual(json.loads(done.stdout)["error"], "RESUME-OR-ROLLBACK")
        self.assertEqual(self.calls(), [])

    def test_refused_while_an_orcaos_change_runs(self):
        holder = subprocess.Popen(
            [sys.executable, "-I", "-c", "import fcntl, sys, time; f = open(sys.argv[1], 'a'); "
             "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); time.sleep(60)",
             str(self.work/"state/writer")], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        holder.stdout.close()
        done = self.orcaos("security-update", "--json")
        self.assertEqual(json.loads(done.stdout)["error"], "WRITER-BUSY")
        self.assertEqual(self.calls(), [])

    def test_a_failed_list_refresh_installs_nothing(self):
        (self.work/"apt-get.fail").touch()
        done = self.orcaos("security-update", "--json")
        self.assertEqual(done.returncode, 1)
        result = json.loads(done.stdout)
        self.assertEqual(result["error"], "SECURITY-UPDATE-FAILED")
        self.assertIn("unattended-upgrades.log", result["next_step"])
        self.assertEqual(self.calls(), ["apt-get update --error-on=any locked"])

    def test_a_missing_or_changed_policy_runs_nothing(self):
        from orcaos import updates
        for case in ("missing", "changed", "no unattended-upgrades"):
            with self.subTest(case):
                self.policy.write_text(updates.POLICY)
                (self.work/"unattended-upgrade").chmod(0o755)
                if case == "missing":
                    self.policy.unlink()
                elif case == "changed":
                    self.policy.write_text(updates.POLICY.replace('Automatic-Reboot "false"', 'Automatic-Reboot "true"'))
                else:
                    (self.work/"unattended-upgrade").rename(self.work/"away")
                done = self.orcaos("security-update", "--json")
                self.assertEqual(done.returncode, 1)
                result = json.loads(done.stdout)
                self.assertEqual(result["error"], "SECURITY-POLICY")
                self.assertIn("updates.py restore", result["next_step"])
                self.assertEqual(self.calls(), [])
                if case == "no unattended-upgrades":
                    (self.work/"away").rename(self.work/"unattended-upgrade")

    def test_json_stays_valid_while_waiting_for_an_automatic_update(self):
        # An automatic run holds the lock until the command says it is waiting.
        # The waiting notice and all child output go to stderr. stdout is
        # exactly one JSON document.
        (self.work/"updating").touch()
        holder = subprocess.Popen(
            [sys.executable, "-I", "-c", "import fcntl, sys; f = open(sys.argv[1], 'a'); "
             "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); sys.stdin.read()",
             str(self.work/"state/writer")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        holder.stdout.close()
        command = subprocess.Popen([sys.executable, "-I", "-c", PRELUDE, str(ROOT), str(self.work),
                                    "security-update", "--json"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(command.kill)
        # If the notice never comes, let go of the lock after a minute so the test fails instead of hanging.
        timer = threading.Timer(60, holder.stdin.close)
        timer.start()
        self.addCleanup(timer.cancel)
        notice = command.stderr.readline()
        holder.stdin.close()
        stdout, stderr = command.communicate(timeout=60)
        self.assertEqual(command.returncode, 0, notice + stderr)
        self.assertEqual(json.loads(stdout)["security_update"], "finished")
        self.assertIn("OrcaOS waiting for automatic security updates", notice)
        self.assertEqual(len(stdout.splitlines()), 1)

    def test_documented_run_now_command_is_what_this_runs(self):
        for doc in ("README.md", "docs/daily-use.md"):
            text = (ROOT/doc).read_text()
            self.assertIn("sudo orcaos security-update", text, doc)
            # Starting the services by hand obeys Ubuntu's daily stamps, so it is not "run now".
            self.assertIsNone(re.search(r"systemctl start apt-daily[^\n]*run now", text), doc)


REAL_APT = "/usr/bin/apt-get"


@unittest.skipUnless(os.path.exists(REAL_APT) and os.getuid(), "needs the real apt-get, run as a normal user")
class RealApt(Harness):
    """The real apt-get, run as a normal user on private lists, against a source it cannot reach."""

    def setUp(self):
        super().setUp()
        apt = self.work/"apt"
        for name in ("lists/partial", "archives/partial", "good"):
            (apt/name).mkdir(parents=True)
        (apt/"good/Packages").write_text("")
        self.sources = apt/"sources.list"
        self.sources.write_text("deb http://127.0.0.1:9/ubuntu resolute-security main\n")
        (apt/"apt.conf").write_text(
            f'Dir::State::lists "{apt}/lists"; Dir::Cache::archives "{apt}/archives"; '
            'Dir::Cache::pkgcache ""; Dir::Cache::srcpkgcache ""; '
            f'Dir::Etc::sourcelist "{self.sources}"; Dir::Etc::sourceparts "-"; Acquire::Retries "0";\n')
        wrapper = self.work/"apt-get"
        wrapper.write_text(f"#!/bin/sh\necho real apt-get \"$*\" >> {self.log}\n"
                           f"exec {REAL_APT} -c {apt}/apt.conf \"$@\"\n")
        self.good = apt/"good"

    def test_an_unreachable_source_fails_and_installs_nothing(self):
        done = self.orcaos("security-update", "--json")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(json.loads(done.stdout)["error"], "SECURITY-UPDATE-FAILED")
        self.assertIn("127.0.0.1:9", done.stderr)  # APT's own error, on stderr
        self.assertEqual(self.calls(), ["real apt-get update --error-on=any"])

    def test_a_reachable_source_refreshes_then_installs(self):
        self.sources.write_text(f"deb [trusted=yes] file:{self.good} ./\n")
        done = self.orcaos("security-update", "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["security_update"], "finished")
        self.assertEqual(self.calls(), ["real apt-get update --error-on=any", "unattended-upgrade -v locked"])


@unittest.skipUnless(os.path.exists(REAL_APT) and os.getuid(), "needs the real apt-get, run as a normal user")
class SecurityIndex(unittest.TestCase):
    """The security index used by add, remove and update is never an old copy."""

    def test_an_unreachable_archive_fails_even_with_old_lists(self):
        from unittest import mock
        from orcaos import packages
        with tempfile.TemporaryDirectory() as work:
            state = Path(work)
            old = state/"security/lists"
            old.mkdir(parents=True)
            # Lists from an earlier refresh, as apt-get keeps them when a fetch fails.
            (old/"127.0.0.1:9_ubuntu_dists_resolute-security_main_binary-amd64_Packages").write_text(
                "Package: libc6\nVersion: 1\nArchitecture: amd64\n\n")
            mirror = {"amd64": "http://127.0.0.1:9/ubuntu/", "arm64": "http://127.0.0.1:9/ubuntu/"}
            keyring = next(k for k in (packages.ARCHIVE_KEYRING, "/usr/share/keyrings/debian-archive-keyring.gpg")
                           if os.path.exists(k))
            with mock.patch.object(packages, "STATE", state), mock.patch.object(packages, "ARCHIVE_KEYRING", keyring), \
                    mock.patch.dict("orcaos.network.MIRRORS", mirror), \
                    self.assertRaisesRegex(ValueError, "APT-SECURITY-INDEX"):
                packages.security_index("amd64")


class Schedule(unittest.TestCase):
    def test_docs_give_the_ubuntu_timer_schedule(self):
        # Ubuntu 26.04 apt-daily-upgrade.timer: OnCalendar=*-*-* 6:00, RandomizedDelaySec=60m.
        for doc in ("README.md", "docs/daily-use.md"):
            text = (ROOT/doc).read_text()
            self.assertNotIn("about twice a", text, doc)
            self.assertIn("once a day", text, doc)


if __name__ == "__main__":
    unittest.main()
