"""Automatic Ubuntu security updates in persistent guests."""
import io
import json
import shutil
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from orcaos import common, doctor, network, recovery, updates

ROOT = Path(__file__).resolve().parents[1]


def version_key(text):
    """A small stand-in for dpkg --compare-versions on the versions used here."""
    return [int(part) if part.isdigit() else part for part in
            text.replace("-", ".").replace("ubuntu", ".").split(".")]


def newer(left, right):
    return version_key(left) > version_key(right)


class GeneratedConfiguration(unittest.TestCase):
    def test_security_pocket_only_and_never_reboot(self):
        policy = updates.POLICY
        self.assertIn('APT::Periodic::Enable "1";', policy)
        self.assertIn('APT::Periodic::Unattended-Upgrade "1";', policy)
        self.assertIn("#clear Unattended-Upgrade::Allowed-Origins;", policy)
        self.assertIn("#clear Unattended-Upgrade::Origins-Pattern;", policy)
        self.assertIn('Unattended-Upgrade::Allowed-Origins { "${distro_id}:${distro_codename}-security"; };',
                      policy)
        self.assertNotIn("-updates", policy)
        self.assertIn('Unattended-Upgrade::Automatic-Reboot "false";', policy)
        self.assertNotIn("Periodic::Enable \"0\"", policy)

    def test_dpkg_hooks_can_never_fail_dpkg(self):
        hooks = [line for line in updates.POLICY.splitlines() if line.startswith("DPkg::")]
        self.assertEqual(len(hooks), 2)
        for line in hooks:
            self.assertIn(f"if [ -f {updates.HOOK} ]", line)
            self.assertIn("|| true; fi", line)

    def test_no_run_before_setup_or_during_an_orcaos_change(self):
        gates = {name: content for name, content in updates.files() if name.endswith("50-orcaos.conf")}
        self.assertEqual(sorted(gates), ["etc/systemd/system/apt-daily-upgrade.service.d/50-orcaos.conf",
                                         "etc/systemd/system/apt-daily.service.d/50-orcaos.conf"])
        for name, mode in (("apt-daily", "update"), ("apt-daily-upgrade", "install")):
            content = gates[f"etc/systemd/system/{name}.service.d/50-orcaos.conf"]
            self.assertIn("ConditionPathExists=/etc/orcaos/setup-complete\n", content)
            # The empty ExecStart= replaces Ubuntu's own, so the locked runner is the only one.
            self.assertIn(f"ExecStart=\nExecStart=/usr/bin/python3 -I {updates.HOOK} daily {mode}\n", content)

    def test_login_notice_reads_only_run_files(self):
        self.assertIn("/run/orcaos/restart-required", updates.NOTICE)
        self.assertIn("sudo reboot", updates.NOTICE)

    def test_staged_guest_has_policy_gates_notice_and_its_own_mirror(self):
        for arch, mirror in (("amd64", "https://archive.ubuntu.com/ubuntu/"),
                             ("arm64", "https://ports.ubuntu.com/ubuntu-ports/")):
            with tempfile.TemporaryDirectory() as work:
                root = Path(work)
                network.stage_network(root, arch)
                self.assertIn("URIs: "+mirror+"\n", (root/network.APT_SOURCES).read_text())
                self.assertIn("resolute-security", (root/network.APT_SOURCES).read_text())
                for name, content in updates.files():
                    self.assertEqual((root/name).read_text(), content)
                    self.assertEqual((root/name).stat().st_mode & 0o777, 0o644)


class RestartRequired(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.root = root
        (root/"run").mkdir()
        (root/"boot").mkdir()
        (root/"setup-complete").touch()
        self.versions = {"libc6": "2.43-2ubuntu1", "systemd": "259.9-0ubuntu0.1"}
        self.running = "7.0.0-48-generic"
        (root/"boot/vmlinuz-7.0.0-48-generic").touch()
        patcher = mock.patch.multiple(
            updates, RUN=root/"run/orcaos", MARK=root/"run/orcaos/restart-required",
            BEFORE=root/"run/orcaos/dpkg-before.json", UBUNTU_MARK=root/"run/reboot-required.pkgs",
            COMPLETE=root/"setup-complete", newer=newer,
            installed=lambda names: {n: v for n, v in self.versions.items() if n in names},
            kernel=lambda: updates_kernel(root/"boot", self.running))
        patcher.start()
        self.addCleanup(patcher.stop)

    def dpkg_run(self, **changes):
        updates.before()
        self.versions.update(changes)
        updates.after()

    def test_nothing_updated_means_no_restart(self):
        self.dpkg_run()
        self.assertEqual(updates.restart_required(), [])
        self.assertFalse(updates.MARK.exists())
        self.assertFalse(updates.BEFORE.exists())

    def test_library_update_is_noted_and_kept_until_reboot(self):
        self.dpkg_run(libc6="2.43-2ubuntu1.1")
        self.dpkg_run()
        self.dpkg_run(systemd="259.9-0ubuntu0.2")
        self.assertEqual(updates.restart_required(), ["libc6", "systemd"])

    def test_newer_kernel_is_noted(self):
        (self.root/"boot/vmlinuz-7.0.0-50-generic").touch()
        self.dpkg_run()
        self.assertEqual(updates.MARK.read_text(), "linux-image-7.0.0-50-generic\n")
        self.running = "7.0.0-50-generic"
        updates.MARK.unlink()  # /run is empty after the restart
        self.assertEqual(updates.restart_required(), [])

    def test_setup_changes_are_not_reported(self):
        updates.COMPLETE.unlink()
        self.dpkg_run(libc6="2.43-2ubuntu1.1")
        self.assertEqual(updates.restart_required(), [])
        self.assertFalse(updates.RUN.exists())

    def test_ubuntu_reboot_note_is_included(self):
        updates.UBUNTU_MARK.write_text("dbus\n")
        self.assertEqual(updates.restart_required(), ["dbus"])


updates_kernel = updates.kernel


class Report(unittest.TestCase):
    """Doctor says automatic=true only when every part of the real gate is in place."""

    def report(self, timers="enabled", complete=True, binary=True, change=None, loaded=True):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for name, content in updates.files():
                (root/name).parent.mkdir(parents=True, exist_ok=True)
                (root/name).write_text(content)
            if change:
                change(root)
            if binary:
                (root/"usr/bin").mkdir(parents=True)
                (root/"usr/bin/unattended-upgrade").touch()
            if complete:
                (root/"setup-complete").touch()

            def systemctl(args, **_):
                if args[1] == "is-enabled":
                    out = timers if args[2] == "apt-daily-upgrade.timer" else "enabled"
                elif "ExecStart" in args:
                    out = "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I %s daily x }" % (
                        updates.HOOK if loaded else "/usr/lib/apt/apt.systemd.daily")
                else:
                    out = "Mon 2026-12-28 06:12:00 UTC"
                return types.SimpleNamespace(stdout=out+"\n")
            with mock.patch.multiple(updates, ROOTFS=root, LOG=root/"missing.log",
                                     COMPLETE=root/"setup-complete", restart_required=lambda: ["libc6"]), \
                    mock.patch.object(updates.sp, "run", systemctl):
                return updates.report()

    def test_on_when_everything_is_in_place(self):
        result = self.report()
        self.assertTrue(result["automatic"])
        self.assertNotIn("problems", result)
        self.assertEqual(result["restart_required"], ["libc6"])
        self.assertNotIn("last_run", result)

    def test_each_broken_part_turns_it_off_and_is_named(self):
        def remove_policy(root):
            (root/updates.APT_POLICY).unlink()

        def old_gate(root):
            (root/"etc/systemd/system/apt-daily.service.d/50-orcaos.conf").write_text(
                "[Unit]\nConditionPathExists=/etc/orcaos/configured\n")
        for case, kwargs, problem in (
                ("setup unfinished, as on ISO and NoCloud guests before", dict(complete=False),
                 "setup has not finished"),
                ("timer off", dict(timers="disabled"), "apt-daily-upgrade.timer is not enabled"),
                ("package missing", dict(binary=False), "unattended-upgrades package is not installed"),
                ("policy missing", dict(change=remove_policy), "/etc/apt/apt.conf.d/99orcaos"),
                ("old gate", dict(change=old_gate), "apt-daily.service.d/50-orcaos.conf"),
                ("drop-in not loaded", dict(loaded=False), "does not run under the OrcaOS lock")):
            with self.subTest(case):
                result = self.report(**kwargs)
                self.assertFalse(result["automatic"])
                self.assertTrue(any(problem in text for text in result["problems"]), result["problems"])


# A stand-in for /usr/lib/apt/apt.systemd.daily: records its mode, starts a
# child that inherits its open files, as unattended-upgrade does, and waits
# until the test lets it finish.
FAKE_DAILY = """#!/bin/sh
echo "$1" >> {log}
sh -c 'while [ ! -e {release} ]; do sleep 0.05; done' &
while [ ! -e {release} ]; do sleep 0.05; done
"""


class LockedDailyRun(unittest.TestCase):
    """The real updates.py daily runner against the real writer lock, in separate processes."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.state = self.root/"state"
        self.state.mkdir()
        self.complete = self.root/"setup-complete"
        self.complete.touch()
        self.log = self.root/"daily.log"
        self.release = self.root/"release"
        self.daily = self.root/"apt.systemd.daily"
        self.daily.write_text(FAKE_DAILY.format(log=self.log, release=self.release))
        self.daily.chmod(0o755)
        self.addCleanup(self.release.touch)

    def start(self, mode="install"):
        """Run updates.py daily MODE as systemd would, with only its paths moved."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; "
                "from orcaos import updates as u; "
                "u.COMPLETE, u.WRITER, u.PENDING, u.DAILY = (Path(sys.argv[2]), Path(sys.argv[3]), "
                "Path(sys.argv[4]), sys.argv[5]); sys.exit(u.daily(sys.argv[6]))")
        run = subprocess.Popen([sys.executable, "-I", "-c", code, str(ROOT), str(self.complete),
                                 str(self.state/"writer"), str(self.state/"pending"), str(self.daily), mode],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(run.stdout.close)
        self.addCleanup(lambda: run.poll() is None and run.kill())
        return run

    def wait_for_log(self):
        deadline = time.monotonic()+20
        while not self.log.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

    def test_update_first_then_an_orcaos_change_waits_for_the_whole_run(self):
        run = self.start()
        self.wait_for_log()
        self.assertEqual(self.log.read_text(), "install\n")
        held = threading.Event()

        def change():
            with common.writer(self.state, limit=30, pause=0.05):
                held.set()
        with mock.patch.object(common, "updating", return_value=True), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as out:
            # On stderr: stdout carries only a command's result, which may be JSON.
            waiter = threading.Thread(target=change)
            waiter.start()
            time.sleep(0.5)
            self.assertFalse(held.is_set())
            self.release.touch()
            waiter.join(20)
        self.assertTrue(held.is_set())
        self.assertEqual(run.wait(20), 0)
        self.assertIn("waiting for automatic security updates", out.getvalue())

    def test_lock_outlives_the_daily_script_while_its_children_run(self):
        # systemd stops only the main process (KillMode=process), so children keep the lock.
        self.daily.write_text("#!/bin/sh\necho \"$1\" >> {0}\n"
                              "sh -c 'while [ ! -e {1} ]; do sleep 0.05; done' &\n".format(self.log, self.release))
        run = self.start()
        self.assertEqual(run.wait(20), 0)
        with mock.patch.object(common, "updating", return_value=False), \
                self.assertRaisesRegex(ValueError, "WRITER-BUSY"):
            with common.writer(self.state, limit=0):
                pass
        self.release.touch()
        deadline = time.monotonic()+20
        while True:
            try:
                with mock.patch.object(common, "updating", return_value=False), common.writer(self.state, limit=0):
                    break
            except ValueError:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)

    def test_orcaos_change_first_then_the_update_is_skipped(self):
        with common.writer(self.state):
            run = self.start("update")
            output = run.communicate(timeout=20)[0]
        self.assertEqual(run.returncode, 0)
        self.assertIn("an OrcaOS change is running", output)
        self.assertFalse(self.log.exists())

    def test_unfinished_change_or_unfinished_setup_skips_the_update(self):
        (self.state/"pending").write_text("{}")
        run = self.start()
        self.assertIn("unfinished", run.communicate(timeout=20)[0])
        self.assertEqual(run.returncode, 0)
        (self.state/"pending").unlink()
        self.complete.unlink()
        run = self.start()
        self.assertIn("setup has not finished", run.communicate(timeout=20)[0])
        self.assertFalse(self.log.exists())

    def test_interrupted_update_releases_the_lock_once_all_its_processes_end(self):
        self.daily.write_text("#!/bin/sh\necho $$ >> {0}\nexec sleep 60\n".format(self.log))
        run = self.start()
        self.wait_for_log()
        # The wrapper is gone, but the APT run it started still holds the lock.
        run.kill()
        run.wait(20)
        with mock.patch.object(common, "updating", return_value=False), \
                self.assertRaisesRegex(ValueError, "WRITER-BUSY"):
            with common.writer(self.state, limit=0):
                pass
        os.kill(int(self.log.read_text()), 9)
        deadline = time.monotonic()+20
        while True:
            try:
                with mock.patch.object(common, "updating", return_value=False), common.writer(self.state, limit=0):
                    break
            except ValueError:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)

    def test_exit_status_and_signals_reach_systemd(self):
        # Install the TERM trap before signalling readiness, so the signal never arrives first.
        self.daily.write_text("#!/bin/sh\ntrap 'exit 7' TERM\necho $$ >> {0}\nwhile :; do sleep 0.05; done\n"
                              .format(self.log))
        run = self.start()
        self.wait_for_log()
        run.terminate()
        self.assertEqual(run.wait(20), 7)

    def test_second_orcaos_change_is_refused_at_once(self):
        with common.writer(self.state), mock.patch.object(common, "updating", return_value=False):
            other = subprocess.run(
                [sys.executable, "-I", "-c", "import sys, fcntl; f = open(sys.argv[1], 'a'); "
                 "fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)", str(self.state/"writer")],
                capture_output=True, text=True)
            self.assertIn("BlockingIOError", other.stderr)
            started = time.monotonic()
            with self.assertRaisesRegex(ValueError, "WRITER-BUSY"):
                with common.writer(self.state, limit=60):
                    pass
            self.assertLess(time.monotonic()-started, 5)

    def test_update_that_never_finishes_gives_up_with_a_code(self):
        run = self.start()
        self.wait_for_log()
        with mock.patch.object(common, "updating", return_value=True), mock.patch("sys.stdout"), \
                self.assertRaisesRegex(ValueError, "SECURITY-UPDATE-RUNNING"):
            with common.writer(self.state, limit=0.3, pause=0.05):
                pass
        self.release.touch()
        self.assertEqual(run.wait(20), 0)


REAL_DAILY = "/usr/lib/apt/apt.systemd.daily"


@unittest.skipUnless(os.path.exists(REAL_DAILY) and shutil.which("flock") and shutil.which("apt-config")
                     and os.path.isdir("/proc"), "needs Ubuntu's or Debian's real apt.systemd.daily")
class RealDailyScript(unittest.TestCase):
    """updates.py daily around the real /usr/lib/apt/apt.systemd.daily.

    The real script runs exec 3>daily_lock and starts its worker with 3>&-,
    so a lock that rides on descriptor 3 is lost. APT_CONFIG moves APT's
    state folder into a temporary one and turns the periodic work off, so the
    script does nothing once it has its own lock. The test holds that
    daily_lock to keep the script waiting inside its flock -w 3600 3.
    """

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.state = self.root/"state"
        self.state.mkdir()
        (self.root/"apt").mkdir()
        self.complete = self.root/"setup-complete"
        self.complete.touch()
        conf = self.root/"apt.conf"
        conf.write_text(f'Dir::State "{self.root}/apt"; APT::Periodic::Enable "0";\n')
        self.env = dict(os.environ, APT_CONFIG=str(conf))
        self.daily_lock = self.root/"apt/daily_lock"

    def hold_daily_lock(self):
        """Take daily_lock the way the script does (flock). Never waits: a leftover holder is a test bug."""
        import fcntl
        holder = self.daily_lock.open("a")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return holder

    def start(self, mode):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; "
                "from orcaos import updates as u; "
                "u.COMPLETE, u.WRITER, u.PENDING = (Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])); "
                "sys.exit(u.daily(sys.argv[5]))")
        run = subprocess.Popen([sys.executable, "-I", "-c", code, str(ROOT), str(self.complete),
                                str(self.state/"writer"), str(self.state/"pending"), mode],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=self.env)
        self.addCleanup(run.stdout.close)
        self.addCleanup(lambda: run.poll() is None and run.kill())
        return run

    def waiting_scripts(self):
        """PIDs of the script's own flock -w 3600 3, which means it is running and waiting."""
        found = []
        for entry in Path("/proc").iterdir():
            try:
                if (entry/"cmdline").read_bytes() == b"flock\0-w\0003600\0003\0":
                    found.append(int(entry.name))
            except (OSError, ValueError):
                pass
        return found

    def wait_until_waiting(self, run):
        deadline = time.monotonic()+20
        while not self.waiting_scripts():
            self.assertIsNone(run.poll(), run.stdout.read() if run.poll() is not None else "")
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def writer_state(self):
        with mock.patch.object(common, "updating", return_value=False):
            try:
                with common.writer(self.state, limit=0):
                    return "free"
            except ValueError as error:
                return str(error)

    def wait_free(self):
        deadline = time.monotonic()+20
        while self.writer_state() != "free":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def test_a_running_script_keeps_the_orcaos_lock_in_both_modes(self):
        for mode in ("update", "install"):
            with self.subTest(mode=mode):
                holder = self.hold_daily_lock()
                try:
                    run = self.start(mode)
                    self.wait_until_waiting(run)
                    self.assertEqual(self.writer_state(), "WRITER-BUSY")
                finally:
                    holder.close()
                self.assertEqual(run.wait(20), 0)
                self.wait_free()

    def test_an_orcaos_change_first_means_the_script_never_starts(self):
        for mode in ("update", "install"):
            with self.subTest(mode=mode), mock.patch.object(common, "updating", return_value=False), \
                    common.writer(self.state):
                run = self.start(mode)
                output = run.communicate(timeout=20)[0]
                self.assertEqual(run.returncode, 0)
                self.assertIn("an OrcaOS change is running", output)
                self.assertFalse(self.daily_lock.exists())

    def test_the_lock_outlives_a_killed_or_stopped_wrapper_until_the_script_ends(self):
        import signal
        for how in (signal.SIGKILL, signal.SIGTERM):
            with self.subTest(signal=how):
                holder = self.hold_daily_lock()
                try:
                    run = self.start("install")
                    self.wait_until_waiting(run)
                    run.send_signal(how)
                    code = run.wait(20)
                    if how == signal.SIGTERM:
                        self.assertEqual(code, 128+signal.SIGTERM)
                    # The script's own processes still run, and still hold the OrcaOS lock.
                    self.assertTrue(self.waiting_scripts())
                    self.assertEqual(self.writer_state(), "WRITER-BUSY")
                finally:
                    holder.close()
                self.wait_free()


HAVE_DPKG = bool(shutil.which("dpkg-query") and shutil.which("dpkg"))


def dpkg_database(test, rows):
    """A private dpkg database with (package, status, version) rows, used by the
    real dpkg-query through DPKG_ADMINDIR."""
    admin = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, admin)
    (admin/"info").mkdir()
    (admin/"updates").mkdir()
    (admin/"status").write_text("".join(
        f"Package: {name}\nStatus: {status}\nVersion: {version}\nArchitecture: all\n"
        f"Maintainer: t\nDescription: t\n\n" for name, status, version in rows))
    patcher = mock.patch.dict(os.environ, {"DPKG_ADMINDIR": str(admin)})
    patcher.start()
    test.addCleanup(patcher.stop)


@unittest.skipUnless(HAVE_DPKG, "needs dpkg-query and dpkg")
class RollbackOnPatchedGuest(unittest.TestCase):
    """Rollback switches tool generations only, so packages newer than their pins are
    fine. Anything not fully installed still needs a checkpoint (review finding 13).
    Real dpkg-query reads a private dpkg database."""

    PIN = "1.9.17p2-1ubuntu3.3"

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.state = Path(work.name)
        (self.state/"writer").touch()
        plan = {"profile": {}, "groups": ["core"], "packages": {"sudo": self.PIN, "git": "1:2.51.0-1"},
                "vendor": {"orca-ide": {"version": "1"}}}
        self.old = {"generation": "a"*32, "plan": plan}
        (self.state/"state.json").write_text(json.dumps({"generation": "b"*32, "plan": plan}))
        (self.state/("a"*32+".json")).write_text(json.dumps(self.old))
        self.switched = []
        patcher = mock.patch.multiple(
            recovery, STATE=self.state, PENDING=self.state/"pending", guard=lambda: "orca",
            resolve=lambda profile, overrides: plan, idle=lambda user: None, record=lambda *a: None,
            switch=lambda user, generation, *a, **k: self.switched.append(generation),
            save=lambda *a: None, finish=lambda *a: None, run=lambda *a, **k: "")
        patcher.start()
        self.addCleanup(patcher.stop)

    def rollback(self, status, version):
        dpkg_database(self, [("git", "install ok installed", "1:2.51.0-1"), ("sudo", status, version)])
        return recovery.rollback("a"*32)

    def test_security_update_does_not_block_rollback(self):
        self.assertEqual(self.rollback("install ok installed", "1.9.17p2-1ubuntu3.4"), self.old)
        self.assertEqual(self.switched, ["a"*32])

    def test_exact_pins_and_held_packages_still_roll_back(self):
        self.assertEqual(self.rollback("install ok installed", self.PIN), self.old)
        self.assertEqual(self.rollback("hold ok installed", self.PIN), self.old)

    def test_older_removed_missing_or_broken_packages_need_a_checkpoint(self):
        for status, version in (("install ok installed", "1.9.17p2-1ubuntu3.2"),
                                ("deinstall ok config-files", self.PIN),
                                ("install ok half-configured", self.PIN),
                                ("install ok half-installed", self.PIN),
                                ("install reinstreq installed", self.PIN),
                                ("purge ok not-installed", self.PIN)):
            with self.subTest(status=status, version=version):
                with self.assertRaisesRegex(ValueError, "CHECKPOINT-REQUIRED"):
                    self.rollback(status, version)
        dpkg_database(self, [("git", "install ok installed", "1:2.51.0-1")])
        with self.assertRaisesRegex(ValueError, "CHECKPOINT-REQUIRED"):
            recovery.rollback("a"*32)
        self.assertEqual(self.switched, [])


@unittest.skipUnless(HAVE_DPKG, "needs dpkg-query and dpkg")
class DoctorPackages(unittest.TestCase):
    """doctor's package check with real dpkg-query (review finding 13)."""

    def check(self, *rows):
        dpkg_database(self, rows)
        return doctor.installed_versions({"procps": "2:4.0.4-9ubuntu1", "git": "1:2.51.0-1"})

    def test_states(self):
        git = ("git", "install ok installed", "1:2.51.0-1")
        self.assertEqual(self.check(git, ("procps", "install ok installed", "2:4.0.4-9ubuntu1")), [])
        self.assertEqual(self.check(git, ("procps", "install ok installed", "2:4.0.4-9ubuntu1.1")), ["procps"])
        self.assertEqual(self.check(git, ("procps", "hold ok installed", "2:4.0.4-9ubuntu1")), [])
        # The reviewer's case: dpkg --remove --force-depends procps leaves rc with the pinned version.
        self.assertIsNone(self.check(git, ("procps", "deinstall ok config-files", "2:4.0.4-9ubuntu1")))
        self.assertIsNone(self.check(git, ("procps", "install ok half-configured", "2:4.0.4-9ubuntu1")))
        self.assertIsNone(self.check(git))


if __name__ == "__main__":
    unittest.main()
