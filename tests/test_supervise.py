"""vm/launch.py supervise() never leaves QEMU running (review finding 10).

Each test runs the real supervisor in its own Python process, as vm/launch.py
does, around a fake QEMU that starts a helper process of its own. The
supervisor holds an inheritable lock like the VM state lock, which must be
free once everything has exited.
"""
import fcntl
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]

FAKE_QEMU = r"""
import json, os, signal, socket, subprocess, sys, time
path, mode, work = sys.argv[1], sys.argv[2], sys.argv[3]
if mode == "stubborn":
    # A helper that ignores TERM, as a real QEMU helper might. It says when it does.
    helper = subprocess.Popen([sys.executable, "-c", "import signal, sys, time; "
                               "signal.signal(signal.SIGTERM, signal.SIG_IGN); open(sys.argv[1], 'w').close(); "
                               "time.sleep(120)", work + "/ignoring"])
    while not os.path.exists(work + "/ignoring"):
        time.sleep(0.01)
else:
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
open(work + "/helper", "w").write(str(helper.pid))
open(work + "/qemu", "w").write(str(os.getpid()))
if mode == "term0":
    signal.signal(signal.SIGTERM, lambda *a: os._exit(0))
if mode in ("noqmp", "term0", "stubborn"):
    open(work + "/ready", "w").close()
    time.sleep(120)
    sys.exit(0)
server = socket.socket(socket.AF_UNIX)
server.bind(path)
server.listen(1)
open(work + "/ready", "w").close()
conn, _ = server.accept()
stream = conn.makefile("rwb")
stream.write(b'{"QMP": {"version": {}}}\n')
stream.flush()
for line in stream:
    command = json.loads(line)
    stream.write(json.dumps({"return": {}, "id": command["id"]}).encode() + b"\n")
    stream.flush()
    if command["execute"] == "system_powerdown":
        if mode == "hang":
            time.sleep(120)
        helper.kill()
        sys.exit(0)
"""

SUPERVISOR = r"""
import fcntl, os, sys
sys.path.insert(0, {root!r})
from vm import launch
work, mode, timeout = sys.argv[1], sys.argv[2], int(sys.argv[3])
lock = open(work + "/lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)
os.set_inheritable(lock.fileno(), True)
{prelude}
code = launch.supervise([sys.executable, "-I", "-c", {fake!r}, work + "/q.sock", mode, work],
                        timeout, work + "/q.sock")
sys.stderr.write("EXIT %d\n" % code)
sys.exit(code)
"""


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie still answers kill(0); it is gone once reaped by init.
    try:
        with open(f"/proc/{pid}/stat") as stat:
            return stat.read().split()[2] != "Z"
    except OSError:
        state = sp.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(state) and not state.startswith("Z")


class Supervise(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.addCleanup(self.kill_leftovers)

    def kill_leftovers(self):
        for name in ("qemu", "helper"):
            try:
                os.kill(int((self.work/name).read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass

    def start(self, mode, timeout=60, prelude=""):
        script = SUPERVISOR.format(root=str(ROOT), fake=FAKE_QEMU, prelude=textwrap.dedent(prelude))
        proc = sp.Popen([sys.executable, "-B", "-c", script, str(self.work), mode, str(timeout)],
                        stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        self.addCleanup(proc.stderr.close)
        return proc

    def wait_ready(self, proc):
        for _ in range(400):
            if (self.work/"ready").exists() and (self.work/"helper").exists():
                return
            self.assertIsNone(proc.poll(), proc.stderr.read().decode() if proc.poll() is not None else "")
            time.sleep(0.025)
        self.fail("fake QEMU did not start")

    def finish(self, proc, limit=30):
        started = time.monotonic()
        code = proc.wait(timeout=limit)
        errors = proc.stderr.read().decode()
        return code, errors, time.monotonic()-started

    def assert_all_gone(self, names=("qemu", "helper")):
        for name in names:
            if name == "helper" and not (self.work/name).exists():
                continue  # QEMU was stopped before it started its helper.
            pid = int((self.work/name).read_text())
            for _ in range(100):
                if not alive(pid):
                    break
                time.sleep(0.05)
            self.assertFalse(alive(pid), f"{name} is still running")
        with open(self.work/"lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_lost_output_then_sigterm_still_stops_qemu(self):
        proc = self.start("noqmp")
        self.wait_ready(proc)
        proc.stdout.close()
        proc.send_signal(signal.SIGTERM)
        code, errors, _ = self.finish(proc)
        self.assertEqual(code, 143, errors)
        self.assertNotIn("Traceback", errors)
        self.assertNotIn("BrokenPipe", errors)
        self.assert_all_gone()

    def test_signal_right_after_qemu_starts(self):
        # The signal lands between starting QEMU and anything else the supervisor does.
        prelude = """
            import signal, subprocess
            real = subprocess.Popen
            def popen(*args, **kw):
                child = real(*args, **kw)
                open(work + "/qemu", "w").write(str(child.pid))
                os.kill(os.getpid(), signal.SIGTERM)
                return child
            launch.sp.Popen = popen
        """
        proc = self.start("noqmp", prelude=prelude)
        code, errors, _ = self.finish(proc)
        proc.stdout.close()
        self.assertEqual(code, 143, errors)
        self.assert_all_gone()

    def test_clean_shutdown_returns_zero(self):
        proc = self.start("clean")
        self.wait_ready(proc)
        proc.send_signal(signal.SIGTERM)
        code, errors, _ = self.finish(proc)
        self.assertIn(b"shutting down the guest", proc.stdout.read())
        proc.stdout.close()
        self.assertEqual(code, 0, errors)
        self.assert_all_gone()

    def test_second_signal_stops_at_once(self):
        proc = self.start("hang", timeout=600)
        self.wait_ready(proc)
        proc.send_signal(signal.SIGINT)
        line = proc.stdout.readline()
        self.assertIn(b"shutting down the guest", line)
        time.sleep(0.5)
        proc.send_signal(signal.SIGHUP)
        code, errors, elapsed = self.finish(proc)
        self.assertIn(b"stopping QEMU now", proc.stdout.read())
        proc.stdout.close()
        self.assertEqual(code, 143, errors)
        self.assertLess(elapsed, 20)
        self.assert_all_gone()

    def test_forced_stop_fails_even_when_qemu_exits_zero(self):
        proc = self.start("term0", timeout=1)
        self.wait_ready(proc)
        proc.send_signal(signal.SIGTERM)
        code, errors, _ = self.finish(proc)
        proc.stdout.close()
        self.assertNotEqual(code, 0, errors)
        self.assert_all_gone()

    def test_a_helper_that_ignores_term_does_not_outlive_a_forced_stop(self):
        # QEMU exits on TERM at once. Its helper ignores TERM and must still be gone.
        proc = self.start("stubborn", timeout=1)
        self.wait_ready(proc)
        proc.send_signal(signal.SIGTERM)
        code, errors, elapsed = self.finish(proc)
        proc.stdout.close()
        self.assertEqual(code, 143, errors)
        self.assert_all_gone()
        self.assertLess(elapsed, 8)  # QEMU left first, so the helper was not given the full 10 s

    @unittest.skipUnless(sys.platform.startswith("linux"), "parent-death signals are Linux only")
    def test_killing_the_supervisor_kills_qemu(self):
        proc = self.start("noqmp")
        self.wait_ready(proc)
        proc.kill()
        proc.wait()
        proc.stdout.close()
        # QEMU and the lock it inherited. Processes QEMU itself starts are its own
        # to end: nothing survives a SIGKILL to clean up after them.
        self.assert_all_gone(names=("qemu",))


@unittest.skipUnless(sys.platform.startswith("linux"), "parent-death signals are Linux only")
class StarterDeath(unittest.TestCase):
    def test_the_launcher_is_told_to_stop_when_its_starter_dies(self):
        # The starter starts the launcher with parent_death(SIGTERM), as run_direct does.
        with tempfile.TemporaryDirectory() as work:
            marker = Path(work)/"got"
            starter = textwrap.dedent(f"""
                import signal, subprocess, sys, time
                sys.path.insert(0, {str(ROOT)!r})
                from vm.launch import parent_death
                code = "import signal, time, pathlib; signal.signal(signal.SIGTERM, lambda *a: (pathlib.Path({str(marker)!r}).write_text('TERM'), exit(0))); print('up', flush=True); time.sleep(60)"
                child = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                                         stdout=sys.stdout, preexec_fn=parent_death(signal.SIGTERM))
                time.sleep(60)
            """)
            proc = sp.Popen([sys.executable, "-c", starter], stdout=sp.PIPE)
            self.assertEqual(proc.stdout.readline(), b"up\n")
            proc.kill()
            proc.wait()
            proc.stdout.close()
            for _ in range(100):
                if marker.exists():
                    break
                time.sleep(0.05)
            self.assertEqual(marker.read_text(), "TERM")


if __name__ == "__main__":
    unittest.main()
