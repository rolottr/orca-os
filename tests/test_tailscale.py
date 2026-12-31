"""orcaos tailscale against a model of systemd and tailscaled that starts fresh.

The helper's real command(), up(), start(), install(), active(), off() and
verify() run. Only these are replaced:
- systemctl, by a model of one Type=exec unit: start sets it activating, runs
  the unit's ExecStartPost (the real verify(), as PID 1's child) and ends
  active, or failed with the daemon stopped. stop cancels a start in progress.
- tailscaled and its CLI, by a model whose preferences begin as Tailscale
  1.106.6's own defaults for a new state folder (read from the pinned binary
  with debug prefs): ShieldsUp false, CorpDNS true, NetfilterMode 2,
  WantRunning false, LoggedOut true. set and up apply the flags they get.
- The host checks that need a real guest: payload digests (binaries), the
  /proc identity of the unit's main process (ours) and the TUN, conflict and
  firewall preflight.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess as sp
import tempfile
import threading
import types
import unittest
from unittest import mock

from orcaos import cli
from orcaos.modules import tailscale
from tests.test_operator import PrivateOperator, terminal

PIN = {"version": "1.106.6", "entry": "t/tailscale", "executable": "e", "daemon": "d"}
FRESH = {"ShieldsUp": False, "RunSSH": False, "RouteAll": False, "CorpDNS": True, "NetfilterMode": 2,
         "WantRunning": False, "LoggedOut": True, "AdvertiseRoutes": None, "ExitNodeID": "", "ExitNodeIP": ""}
FLAG_PREFS = {"--shields-up": ("ShieldsUp", True), "--accept-dns=false": ("CorpDNS", False),
              "--accept-routes=false": ("RouteAll", False), "--ssh=false": ("RunSSH", False),
              "--netfilter-mode=off": ("NetfilterMode", 0)}


class Model:
    """systemd's view of orcaos-tailscaled.service and the daemon behind it."""

    def __init__(self, test, root):
        self.test, self.root = test, root
        self.state = "inactive"  # inactive, activating, active, failed
        self.enabled = False
        self.transient = "no"
        self.daemon = False  # the tailscaled process
        self.prefs = dict(FRESH)  # kept in the daemon's state folder across restarts
        self.log = []  # every systemctl and CLI call, in order
        self.fail = {}  # CLI action -> exception to raise
        self.ignore_set = False
        self.prefs_at_up = None
        self.hang_start = False  # the start job never finishes (as while ExecStartPost waits)
        self.listener = None

    # The daemon's local API socket.
    def open_socket(self):
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(tailscale.SOCKET))

    def close_socket(self):
        if self.listener:
            self.listener.close()
            self.listener = None
        try:
            os.unlink(tailscale.SOCKET)
        except FileNotFoundError:
            pass

    def stop_daemon(self):
        self.daemon = False
        self.close_socket()

    def systemctl(self, *args, **kw):
        assert args[0] == "systemctl", args
        self.log.append(args[1:])
        verb = args[1]
        if verb == "show":
            field = args[args.index("-p")+1]
            return {"ActiveState": self.state, "MainPID": "4242" if self.daemon else "0",
                    "Transient": self.transient}[field]
        if verb == "start":
            self.boot_start()
        elif verb == "stop":
            if "--no-block" in args:
                return ""
            self.state = "inactive"
            self.stop_daemon()
        elif verb == "enable":
            self.enabled = True
        elif verb == "disable":
            self.enabled = False
        elif verb == "reset-failed" and self.state == "failed":
            self.state = "inactive"
        return ""

    def boot_start(self):
        """systemctl start of a Type=exec unit: ExecStart, then ExecStartPost, then active."""
        if not tailscale.UNIT_FILE.is_file():
            raise sp.CalledProcessError(5, ["systemctl", "start"])
        unit = tailscale.UNIT_FILE.read_text()
        self.test.assertIn(f"ExecStartPost=/usr/bin/python3 -I {tailscale.LAUNCH} verify", unit)
        self.state, self.daemon = "activating", True
        self.open_socket()
        if self.hang_start:
            raise sp.TimeoutExpired(["systemctl", "start"], 180)
        try:
            with mock.patch.object(tailscale.os, "getppid", return_value=1), \
                    mock.patch.dict(tailscale.os.environ, {"INVOCATION_ID": "x"}):
                tailscale.verify()
        except ValueError:
            self.state = "failed"
            self.stop_daemon()
            raise sp.CalledProcessError(1, ["systemctl", "start", tailscale.UNIT])
        self.state = "active"

    def tailscale_cli(self, args, **kw):
        """The tailscale CLI over the daemon's socket."""
        self.test.assertEqual(args[1], tailscale.SOCKET_ARG)
        action = args[2]
        self.log.append(("cli", action))
        if not self.daemon:
            raise sp.CalledProcessError(1, args)
        if action in self.fail:
            raise self.fail[action]
        if action == "debug":
            return json.dumps(self.prefs)
        flags = [a for a in args[3:]]
        if action == "set" and not self.ignore_set:
            self.prefs.update(dict(FLAG_PREFS[f] for f in flags))
        elif action == "up":
            self.prefs_at_up = dict(self.prefs)
            self.prefs.update(dict(FLAG_PREFS[f] for f in flags), WantRunning=True, LoggedOut=False)
        elif action == "down":
            self.prefs["WantRunning"] = False
        elif action == "logout":
            self.prefs.update(WantRunning=False, LoggedOut=True)
        return types.SimpleNamespace(returncode=0, stdout="")

    def run(self, *args, **kw):
        if args[0] == "systemctl":
            return self.systemctl(*args, **kw)
        return self.tailscale_cli(list(args), **kw)

    def sp_run(self, args, **kw):
        if args[0] == "systemctl":
            self.systemctl(*args)
            return types.SimpleNamespace(returncode=0)
        return self.tailscale_cli(list(args), **kw)

    def reboot(self):
        self.stop_daemon()
        self.state = "inactive"
        if self.enabled:
            try:
                self.boot_start()
            except sp.CalledProcessError:
                pass


class Fresh(unittest.TestCase):
    def setUp(self):
        work = tempfile.mkdtemp(prefix="ts", dir="/tmp")  # short: a UNIX socket path is limited
        self.addCleanup(shutil.rmtree, work)
        root = Path(work).resolve()
        state, opt = root/"state", root/"opt"
        state.mkdir()
        (opt/"g1").mkdir(parents=True)
        (opt/"current").symlink_to(opt/"g1")
        (state/"state.json").write_text(json.dumps({"generation": "g1", "plan": {"vendor": {"tailscale": PIN}}}))
        self.model = model = Model(self, root)
        self.addCleanup(model.close_socket)
        self.first = root/"run/orcaos/tailscale-first-connect"
        for patcher in (
                mock.patch.multiple(tailscale, STATE=state, OPT=opt, guard=lambda: "orca",
                                    vendors=lambda: {"tailscale": PIN},
                                    binaries=lambda pin: ("/opt/tailscale", "/opt/tailscaled"),
                                    ours=lambda pid, pin: pid == "4242", preflight=lambda: None,
                                    UNIT_FILE=root/"orcaos-tailscaled.service", SOCKET=root/"ts.sock",
                                    FIRST_CONNECT=self.first, run=model.run,
                                    scaled=lambda seconds, factor=3: 2),
                mock.patch.object(tailscale.sp, "run", model.sp_run),
                mock.patch.object(tailscale, "Popen", self.login_process),
                mock.patch.object(tailscale.time, "sleep", lambda s: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        terminal(self, environ={"SUDO_USER": "orca"})

    def login_process(self, args, **kw):
        result = tailscale.sp.run(args, check=True, **kw)
        return types.SimpleNamespace(poll=lambda: result.returncode, returncode=result.returncode)

    def order(self):
        return [entry[0] if entry[0] != "cli" else "cli "+entry[1] for entry in self.model.log]

    def assertOff(self):
        self.assertFalse(self.model.enabled, self.model.log)
        self.assertFalse(self.model.daemon, self.model.log)
        self.assertIn(self.model.state, ("inactive", "failed"))
        self.assertFalse(self.first.exists())

    def test_first_up_on_a_fresh_daemon_locks_down_before_it_connects(self):
        tailscale.command("up")
        m = self.model
        self.assertEqual((m.state, m.enabled, m.daemon), ("active", True, True))
        # Nothing connected with Tailscale's defaults: the lock-down was in place before up.
        self.assertEqual(tailscale.drift("/opt/tailscale", m.prefs_at_up), [])
        order = self.order()
        self.assertLess(order.index("start"), order.index("cli set"))
        self.assertLess(order.index("cli set"), order.index("cli up"))
        checks = [i for i, name in enumerate(order) if name == "cli debug"]
        self.assertTrue(any(order.index("cli set") < i < order.index("cli up") for i in checks))
        self.assertLess(max(checks), order.index("enable"))
        self.assertFalse(self.first.exists())

    def test_later_boots_are_strict(self):
        tailscale.command("up")
        self.model.reboot()
        self.assertEqual((self.model.state, self.model.enabled), ("active", True))
        self.model.prefs["CorpDNS"] = True  # changed outside OrcaOS
        self.model.reboot()
        self.assertOff()
        self.assertIn(("stop", "--no-block", tailscale.UNIT), self.model.log)
        self.assertFalse(tailscale.check(PIN))
        self.assertEqual(tailscale.failure(), "TAILSCALE-PREFS: CorpDNS")
        self.model.reboot()
        self.assertFalse(tailscale.check(PIN))
        tailscale.command("up")
        self.assertIsNone(tailscale.failure())

    def test_a_boot_without_first_connect_never_accepts_defaults(self):
        tailscale.UNIT_FILE.write_text(tailscale.SERVICE)
        self.model.enabled = True
        self.model.reboot()  # fresh preferences, not running a session, but no up asked for it
        self.assertOff()

    def test_a_fresh_daemon_that_ignores_the_lock_down_never_connects(self):
        self.model.ignore_set = True
        with self.assertRaisesRegex(ValueError, "TAILSCALE-PREFS"):
            tailscale.command("up")
        self.assertNotIn("cli up", self.order())
        self.assertOff()

    def test_failed_cancelled_or_timed_out_up_leaves_it_off(self):
        for failure in (sp.CalledProcessError(1, "up"), KeyboardInterrupt(), sp.TimeoutExpired("up", 60)):
            with self.subTest(failure=type(failure).__name__):
                self.model.fail = {"up": failure}
                with self.assertRaises(type(failure)):
                    tailscale.command("up")
                self.assertOff()

    def test_waiting_login_times_out_or_accepts_a_disconnect_from_another_terminal(self):
        for action in (None, "down", "logout"):
            ready = threading.Event()
            proc = mock.Mock()
            proc.poll.side_effect = lambda: proc.returncode
            proc.returncode = None
            proc.kill.side_effect = lambda: setattr(proc, "returncode", -9)

            def waiting(*args, **kw):
                ready.set()
                return proc

            def up():
                with self.assertRaisesRegex(ValueError, "cancelled" if action else "TAILSCALE-LOGIN-TIMEOUT"):
                    tailscale.command("up")

            with mock.patch.object(tailscale, "Popen", waiting), \
                    mock.patch.object(tailscale, "LOGIN_TIMEOUT", 5 if action else 0):
                if action:
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(1) as pool:
                        login = pool.submit(up)
                        self.assertTrue(ready.wait(3))
                        tailscale.command(action)
                        login.result(timeout=3)
                    self.assertIn("cli "+action, self.order())
                else:
                    up()
            proc.kill.assert_called_once()
            self.assertOff()

    def test_cleanup_still_stops_and_disables_when_down_times_out(self):
        self.model.fail = {"up": sp.CalledProcessError(1, "up"), "down": sp.TimeoutExpired("down", 30)}
        with self.assertRaises(sp.CalledProcessError):
            tailscale.command("up")
        self.assertOff()

    def test_a_start_that_never_finishes_is_stopped(self):
        self.model.hang_start = True
        with self.assertRaises(sp.TimeoutExpired):
            tailscale.command("up")
        self.assertOff()

    def test_down_and_logout_stop_and_disable_even_while_starting(self):
        for action in ("down", "logout"):
            with self.subTest(action=action):
                tailscale.UNIT_FILE.write_text(tailscale.SERVICE)
                m = self.model
                m.enabled, m.state, m.daemon = True, "activating", True
                m.open_socket()
                tailscale.command(action)
                self.assertIn(("stop", tailscale.UNIT), m.log)
                self.assertOff()

    def test_down_and_logout_stop_and_disable_when_the_cli_times_out(self):
        for action in ("down", "logout"):
            with self.subTest(action=action):
                tailscale.command("up")
                self.model.fail = {action: sp.TimeoutExpired(action, 60)}
                with self.assertRaises(sp.TimeoutExpired):
                    tailscale.command(action)
                self.assertOff()
                self.model.fail = {}

    def test_down_and_logout_on_a_running_daemon(self):
        for action in ("down", "logout"):
            with self.subTest(action=action):
                tailscale.command("up")
                tailscale.command(action)
                self.assertIn("cli "+action, self.order())
                self.assertOff()
                self.model.reboot()
                self.assertOff()

    def test_down_on_a_failed_unit(self):
        tailscale.UNIT_FILE.write_text(tailscale.SERVICE)
        self.model.enabled, self.model.state = True, "failed"
        tailscale.command("down")
        self.assertOff()
        self.assertFalse([name for name in self.order() if name.startswith("cli")])

    def test_status_needs_a_running_daemon_and_changes_nothing(self):
        with self.assertRaisesRegex(ValueError, "TAILSCALE-STOPPED"):
            tailscale.command("status")
        tailscale.command("up")
        self.model.transient = "yes"
        before = (self.model.state, self.model.enabled)
        tailscale.command("status")
        self.assertEqual((self.model.state, self.model.enabled), before)

    def test_up_replaces_a_transient_session_from_an_older_release(self):
        m = self.model
        m.state, m.daemon, m.transient = "active", True, "yes"
        m.open_socket()
        # An older OrcaOS brought it up with the same lock-down flags.
        m.prefs.update(dict(FLAG_PREFS.values()), WantRunning=True, LoggedOut=False)
        tailscale.command("up")
        self.assertIn(("stop", tailscale.UNIT), m.log)
        self.assertEqual((m.state, m.enabled), ("active", True))

    def test_a_saved_session_without_the_lock_down_is_refused_once_then_up_recovers(self):
        # For example tailscale up was run by hand with other flags. Starting it would
        # reconnect with those settings, so the start check takes it down first.
        self.model.prefs.update(WantRunning=True, LoggedOut=False)
        with self.assertRaisesRegex(ValueError, "TAILSCALE-START"):
            tailscale.command("up")
        self.assertOff()
        self.assertFalse(self.model.prefs["WantRunning"])
        self.assertNotIn("cli up", self.order())
        tailscale.command("up")  # what TAILSCALE-PREFS advises
        self.assertEqual((self.model.state, self.model.enabled), ("active", True))
        self.assertEqual(tailscale.drift("/opt/tailscale", self.model.prefs_at_up), [])

    def test_module_removal_stops_a_unit_that_is_still_starting(self):
        tailscale.UNIT_FILE.write_text(tailscale.SERVICE)
        m = self.model
        m.enabled, m.state, m.daemon = True, "activating", True
        with mock.patch.object(tailscale, "vendors", lambda: {"tailscale": PIN}):
            tailscale.stop()
        self.assertFalse(tailscale.UNIT_FILE.exists())
        self.assertFalse(m.daemon or m.enabled)

    def test_doctor_reports_drift(self):
        tailscale.command("up")
        version = {"short": "1.106.6", "long": "x", "daemonLong": "x"}
        real = tailscale.run
        with mock.patch.object(tailscale, "run", lambda *a, **k: json.dumps(version) if "version" in a else real(*a, **k)):
            self.assertTrue(tailscale.check(PIN))
            self.model.prefs["ShieldsUp"] = False
            self.assertFalse(tailscale.check(PIN))


REAL = os.environ.get("ORCAOS_TEST_TAILSCALE", "")
RUN = sp.run  # tailscale.sp is this subprocess module, and its run is patched in the tests


@unittest.skipUnless(REAL and os.path.isfile(os.path.join(REAL, "tailscaled")) and os.path.isdir("/proc"),
                     "set ORCAOS_TEST_TAILSCALE to a folder with the pinned Linux tailscale and tailscaled")
class RealDaemon(Fresh):
    """The same flow with the pinned tailscaled itself, in userspace networking
    with a new state folder and no network. It cannot log in, so the operator
    cancels at the login prompt: everything up does before that, and the
    cleanup after it, runs against the real daemon."""

    def setUp(self):
        super().setUp()
        m = self.model
        sock = str(tailscale.SOCKET)
        statedir = m.root/"tsstate"
        patcher = mock.patch.object(tailscale, "SOCKET_ARG", "--socket="+sock)
        patcher.start()
        self.addCleanup(patcher.stop)
        cli_path = os.path.join(REAL, "tailscale")
        procs = []

        def open_socket():
            proc = sp.Popen([os.path.join(REAL, "tailscaled"), "--tun=userspace-networking", "--socket="+sock,
                             "--statedir="+str(statedir), "--no-logs-no-support"],
                            stdout=sp.DEVNULL, stderr=sp.DEVNULL)
            procs.append(proc)
            pause = threading.Event()  # time.sleep is patched for the helper
            for _ in range(400):
                if Path(sock).is_socket():
                    return
                if proc.poll() is not None:
                    raise AssertionError(f"tailscaled exited with {proc.returncode}")
                pause.wait(0.05)
            raise AssertionError("tailscaled did not open its socket")

        def stop_daemon():
            m.daemon = False
            for proc in procs:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(20)

        def real_cli(args, **kw):
            m.log.append(("cli", args[2]))
            if args[2] == "up":
                # The login prompt: record what the daemon has, then the operator presses Ctrl-C.
                m.prefs_at_up = json.loads(RUN([cli_path, "--socket="+sock, "debug", "prefs"], check=True,
                                                  capture_output=True, text=True, timeout=20).stdout)
                raise KeyboardInterrupt
            done = RUN([cli_path, *args[1:]], capture_output=True, text=True,
                          timeout=kw.get("timeout") or 60)
            if kw.get("check") or args[2] == "debug":
                if done.returncode:
                    raise sp.CalledProcessError(done.returncode, args)
            return done

        def run(*args, **kw):
            if args[0] == "systemctl":
                return m.systemctl(*args, **kw)
            return real_cli(list(args), **kw).stdout.strip()

        def sp_run(args, **kw):
            if args[0] == "systemctl":
                m.systemctl(*args)
                return types.SimpleNamespace(returncode=0)
            return real_cli(list(args), **kw)
        for patcher in (mock.patch.multiple(m, open_socket=open_socket, stop_daemon=stop_daemon),
                        mock.patch.object(tailscale, "run", run), mock.patch.object(tailscale.sp, "run", sp_run),
                        mock.patch.object(tailscale, "binaries", lambda pin: (cli_path, None))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(stop_daemon)

    def test_first_up_locks_the_real_daemon_down_before_login_and_a_cancel_turns_it_off(self):
        with self.assertRaises(KeyboardInterrupt):
            tailscale.command("up")
        at_up = self.model.prefs_at_up
        self.assertEqual(tailscale.drift(None, at_up), [], at_up)
        self.assertFalse(at_up["WantRunning"])
        self.assertOff()

    # The model-only cases need a daemon that can log in.
    test_first_up_on_a_fresh_daemon_locks_down_before_it_connects = None
    test_later_boots_are_strict = None
    test_a_fresh_daemon_that_ignores_the_lock_down_never_connects = None
    test_failed_cancelled_or_timed_out_up_leaves_it_off = None
    test_waiting_login_times_out_or_accepts_a_disconnect_from_another_terminal = None
    test_cleanup_still_stops_and_disables_when_down_times_out = None
    test_down_and_logout_stop_and_disable_when_the_cli_times_out = None
    test_down_and_logout_on_a_running_daemon = None
    test_status_needs_a_running_daemon_and_changes_nothing = None
    test_up_replaces_a_transient_session_from_an_older_release = None
    test_a_saved_session_without_the_lock_down_is_refused_once_then_up_recovers = None
    test_doctor_reports_drift = None
    test_a_start_that_never_finishes_is_stopped = None
    test_down_and_logout_stop_and_disable_even_while_starting = None
    test_module_removal_stops_a_unit_that_is_still_starting = None
    test_down_on_a_failed_unit = None


class Multiplexers(PrivateOperator):
    """down and logout must be able to disconnect from tmux, screen or zellij.
    up and status can show a login link, so they stay on a plain terminal."""

    def run_cli(self, action, **environ):
        terminal(self, environ=dict({"SSH_TTY": "/dev/pts/0"}, **environ))
        with mock.patch("sys.argv", ["orcaos", "tailscale", action]), \
                mock.patch.object(cli.os, "execv", side_effect=SystemExit("exec")) as execv, \
                self.assertRaises(SystemExit) as stop:
            cli.main()
        return execv.call_args.args[1][-1] if execv.called else stop.exception.code

    def test_cli(self):
        for variable, value in (("TMUX", "/tmp/tmux-1000/default,9,0"), ("STY", "9.pts-0"), ("ZELLIJ", "0")):
            for action in ("down", "logout"):
                self.assertEqual(self.run_cli(action, **{variable: value}), action, (variable, action))
            for action in ("up", "status"):
                self.assertIn("does not run inside", self.run_cli(action, **{variable: value}), (variable, action))
        self.assertEqual(self.run_cli("status"), "status")

    def test_other_rules_still_apply_to_down(self):
        terminal(self, environ={"TMUX": "x", "ORCA_TERMINAL_HANDLE": "h"})
        with self.assertRaises(SystemExit) as stop:
            cli.private_operator("tailscale down", ssh=False, multiplexer=False)
        self.assertIn("Orca managed terminal", str(stop.exception.code))

    def test_helper(self):
        model_test = Fresh("test_down_on_a_failed_unit")
        model_test.setUp()
        self.addCleanup(model_test.doCleanups)
        terminal(self, environ={"SUDO_USER": "orca", "TMUX": "x"})
        tailscale.UNIT_FILE.write_text(tailscale.SERVICE)
        model_test.model.enabled = True
        tailscale.command("down")
        self.assertFalse(model_test.model.enabled)
        with self.assertRaisesRegex(ValueError, "does not run inside tmux"):
            tailscale.command("up")


if __name__ == "__main__":
    unittest.main()
