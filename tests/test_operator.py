"""Operator commands in the guest: orcaos connect, orcaos tailscale and the Orca skills install."""
import io
import json
from pathlib import Path
import subprocess as sp
import tempfile
import types
import unittest
from unittest import mock

from orcaos import cli, transaction
from orcaos.modules import tailscale

UID = 1000


class TerminalType(unittest.TestCase):
    def test_ssh_login_uses_the_most_specific_available_terminfo(self):
        from orcaos import guest
        script = 'infocmp() { [ "$1" = "$known" ]; }\n'+guest.SSH_TERM+'echo "$TERM"'
        for tty, term, known, expected in (
                ("yes", "xterm-ghostty", "xterm-ghostty", "xterm-ghostty"),
                ("yes", "xterm-kitty", "kitty", "kitty"),
                ("yes", "xterm-ghostty", "", "xterm-256color"),
                ("yes", "vt100", "", "vt100"),
                ("", "xterm-kitty", "", "xterm-kitty")):
            with self.subTest(term=term, known=known, tty=tty):
                result = sp.check_output(["/bin/sh", "-uc", script], text=True,
                                         env=dict(TERM=term, SSH_TTY=tty, known=known))
                self.assertEqual(result.strip(), expected)


def terminal(test, *, environ):
    """Present fds 0-2 as one private SSH terminal owned by the operator."""
    for patcher in (mock.patch.object(cli.os, "getuid", return_value=UID),
                    mock.patch.object(cli.os, "geteuid", return_value=UID),
                    mock.patch.object(cli.os, "isatty", return_value=True),
                    mock.patch.object(cli.os, "ttyname", return_value="/dev/pts/3"),
                    mock.patch.object(cli.os, "tcgetpgrp", return_value=42),
                    mock.patch.object(cli.os, "getpgrp", return_value=42),
                    mock.patch.dict(cli.os.environ, environ, clear=True)):
        patcher.start()
        test.addCleanup(patcher.stop)


class PrivateOperator(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.etc, self.state, self.opt = root/"etc", root/"state", root/"opt"
        for folder in (self.etc, self.state, self.opt):
            folder.mkdir()
        (self.etc/"profile.json").write_text("{}")
        (self.etc/"instance.json").write_text(json.dumps({"user": "orca", "public": "ssh-ed25519 K"}))
        user = types.SimpleNamespace(pw_uid=UID, pw_name="orca", pw_dir="/home/orca")
        patcher = mock.patch.multiple(cli, ETC=self.etc, STATE=self.state, OPT=self.opt, ROOT=self.opt/"rescue",
                                      pwd=types.SimpleNamespace(getpwnam=lambda name: user))
        patcher.start()
        self.addCleanup(patcher.stop)

    def refused(self, text):
        with self.assertRaises(SystemExit) as caught:
            cli.private_operator("connect")
        self.assertIn(text, str(caught.exception.code))

    def test_private_ssh_terminal_is_accepted(self):
        terminal(self, environ={"SSH_TTY": "/dev/pts/3"})
        info, user = cli.private_operator("connect")
        self.assertEqual((info["user"], user.pw_uid), ("orca", UID))

    def test_outside_the_guest_or_before_setup(self):
        terminal(self, environ={"SSH_TTY": "/dev/pts/3"})
        (self.state/"pending").write_text("{}")
        self.refused("after full setup")

    def test_sudo_is_refused(self):
        terminal(self, environ={"SSH_TTY": "/dev/pts/3", "SUDO_USER": "orca"})
        self.refused("without sudo")

    def test_recorded_or_redirected_terminals_are_refused(self):
        for environ in ({"SSH_TTY": "/dev/pts/3", "ORCA_TERMINAL_HANDLE": "x"}, {"SSH_TTY": "/dev/pts/9"}, {}):
            with self.subTest(environ=environ):
                terminal(self, environ=environ)
                self.refused("plain SSH login")

    def test_each_refusal_names_its_cause_and_fix(self):
        ssh = {"SSH_TTY": "/dev/pts/3"}
        cases = (
            (dict(ssh, ORCA_TERMINAL_HANDLE="x"), "Orca managed terminal, because Orca records its output"),
            (dict(TMUX="/tmp/tmux-1000/default,9,0", SSH_TTY="/dev/pts/0"), "Ctrl-b then d"),
            (dict(STY="99.pts-0.guest", SSH_TTY="/dev/pts/0"), "screen -r"),
            (dict(ZELLIJ="0", SSH_TTY="/dev/pts/0"), "zellij attach"),
            ({"SSH_TTY": "/dev/pts/0"}, "not your SSH login terminal"),
        )
        for environ, text in cases:
            with self.subTest(environ=environ):
                terminal(self, environ=environ)
                self.refused(text)

    def test_redirects_and_background_jobs_are_named(self):
        terminal(self, environ={"SSH_TTY": "/dev/pts/3"})
        with mock.patch.object(cli.os, "isatty", side_effect=lambda fd: fd != 1):
            self.refused("without a pipe")
        with mock.patch.object(cli.os, "ttyname", side_effect=lambda fd: "/dev/pts/4" if fd == 2 else "/dev/pts/3"):
            self.refused("one terminal")
        with mock.patch.object(cli.os, "tcgetpgrp", return_value=7):
            self.refused("background")

    def test_guest_without_an_ssh_key(self):
        (self.etc/"instance.json").write_text(json.dumps({"user": "orca"}))
        terminal(self, environ={"SSH_TTY": "/dev/pts/3"})
        self.refused("no enrolled SSH key")


class Connect(unittest.TestCase):
    def setUp(self):
        self.env = {"HOME": "/home/orca"}
        patcher = mock.patch.object(cli, "connect_guest", lambda: ("/opt/orca-ide", self.env))
        patcher.start()
        self.addCleanup(patcher.stop)

    def connect(self, answers, signed=(False,), login=0, pair=0):
        states = list(signed)
        popen = mock.Mock(return_value=mock.Mock(wait=mock.Mock(return_value=login)))
        runs = mock.Mock(return_value=mock.Mock(returncode=pair))
        with mock.patch("builtins.input", side_effect=answers), \
                mock.patch.object(cli, "signed_in", lambda c, e: states.pop(0)), \
                mock.patch.object(cli.sp, "Popen", popen), mock.patch.object(cli.sp, "run", runs), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            try:
                cli.connect()
                code = None
            except SystemExit as error:
                code = error.code
        return popen, runs, out.getvalue(), code

    def test_skip_is_the_default_and_does_nothing(self):
        popen, runs, _, code = self.connect([""])
        popen.assert_not_called()
        runs.assert_not_called()
        self.assertIsNone(code)

    def test_existing_sign_in_is_kept(self):
        popen, _, text, _ = self.connect(["1"], signed=(True,))
        popen.assert_not_called()
        self.assertIn("Already signed in", text)

    def test_sign_in_runs_the_cli_login_and_confirms(self):
        popen, runs, _, code = self.connect(["x", "1"], signed=(False, True))
        self.assertEqual(popen.call_args.args[0], ["/opt/orca-ide", "auth", "login"])
        runs.assert_not_called()
        self.assertIsNone(code)

    def test_unconfirmed_sign_in_says_how_to_retry(self):
        _, _, _, code = self.connect(["1"], signed=(False, False))
        self.assertIn("retry orcaos connect", code)

    def test_pairing_signs_in_first_then_pairs_over_relay(self):
        popen, runs, _, code = self.connect(["2"], signed=(False, True))
        popen.assert_called_once()
        self.assertEqual(runs.call_args.args[0], ["/opt/orca-ide", "pair", "--mobile", "--relay"])
        self.assertIsNone(code)
        _, _, _, code = self.connect(["2"], signed=(True,), pair=1)
        self.assertIn("Could not confirm a QR code", code)


class SignedIn(unittest.TestCase):
    env = {"HOME": "/home/orca"}

    def status(self, reply, code, listeners="LISTEN 0 4096 127.0.0.1:6768 0.0.0.0:*", virt="kvm"):
        def run(*args, **_):
            if args[0].endswith("ss"):
                return listeners
            if args[0].endswith("systemd-detect-virt"):
                return virt
            return ""
        calls = []

        def status_run(args, **kw):
            calls.append(kw["timeout"])
            return types.SimpleNamespace(returncode=code, stdout=json.dumps(reply))
        with mock.patch.object(cli, "run", run), mock.patch.object(cli.sp, "run", status_run):
            return cli.signed_in("/opt/orca-ide", self.env), calls

    def account(self, state, storage="keyring"):
        return {"ok": True, "result": {"state": state, "storage": {"kind": storage}}}

    def test_states(self):
        self.assertEqual(self.status(self.account("signed-in"), 0)[0], True)
        self.assertEqual(self.status(self.account("signed-out"), 1)[0], False)
        self.assertEqual(self.status(self.account("reconnect-required"), 1)[0], False)

    def test_emulated_guests_wait_longer(self):
        self.assertEqual(self.status(self.account("signed-in"), 0, virt="qemu")[1], [60])
        self.assertEqual(self.status(self.account("signed-in"), 0)[1], [30])

    def test_refused_storage_unknown_reply_or_exposed_server_stop(self):
        for args in ((self.account("signed-out", "refused"), 1), ({"ok": False}, 1),
                     (self.account("signed-in"), 1),
                     (self.account("signed-in"), 0, "LISTEN 0 4096 0.0.0.0:6768 0.0.0.0:*")):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.status(*args)


class TailscaleTerminal(PrivateOperator):
    """The unprivileged orcaos tailscale has the helper's rules: any private
    terminal, not only the SSH login one. tests/test_tailscale.py covers which
    actions also run in a multiplexer."""

    def test_tmux_is_refused_for_up_and_a_non_login_terminal_is_accepted(self):
        terminal(self, environ={"TMUX": "/tmp/tmux-1000/default,9,0"})
        with self.assertRaises(SystemExit) as caught:
            cli.private_operator("tailscale up", ssh=False)
        self.assertIn("Ctrl-b then d", str(caught.exception.code))
        terminal(self, environ={"SSH_TTY": "/dev/pts/0"})
        info, user = cli.private_operator("tailscale up", ssh=False)
        self.assertEqual(info["user"], "orca")

    def test_the_cli_uses_those_rules(self):
        terminal(self, environ={"SSH_TTY": "/dev/pts/0"})
        with mock.patch("sys.argv", ["orcaos", "tailscale", "status"]), \
                mock.patch.object(cli.os, "execv", side_effect=SystemExit("exec")) as execv:
            with self.assertRaises(SystemExit):
                cli.main()
        self.assertEqual(execv.call_args.args[1][-1], "status")


class TailscaleStart(unittest.TestCase):
    """start() refuses any other Tailscale and runs the daemon without TCP binds or logs."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.socket = self.root/"ts.sock"
        self.runs = []
        self.firewall = "policy drop;"

    def path(self, value):
        if str(value) == "/dev/net/tun":
            return mock.Mock(is_char_device=lambda: True)
        return self.root/("host"+str(value))

    def systemctl(self, *args, **_):
        self.runs.append(args)
        if args[0] == "nft":
            return self.firewall
        if args[:2] == ("systemctl", "start"):
            self.socket.touch()
        return ""

    def patched(self, which=None):
        self.unit = self.root/"orcaos-tailscaled.service"
        return mock.patch.multiple(tailscale, Path=self.path, SOCKET=mock.Mock(is_socket=self.socket.exists,
                                                                              exists=self.socket.exists),
                                   UNIT_FILE=self.unit, run=self.systemctl, scaled=lambda seconds, factor=3: seconds)

    def start(self, which=None):
        with self.patched(), \
                mock.patch.object(tailscale.shutil, "which", lambda name: which if name != "modprobe" else None), \
                mock.patch.object(tailscale.sp, "run", lambda *a, **k: types.SimpleNamespace(returncode=1)):
            tailscale.start("/opt/tailscaled")

    def test_persistent_unit_has_no_tcp_binds_and_no_output(self):
        self.start()
        unit = self.unit.read_text()
        for item in ("SocketBindDeny=tcp", "StandardOutput=null", "StandardError=null", "Requires=nftables.service",
                     "After=nftables.service", "StateDirectoryMode=0700", "RuntimeDirectoryMode=0700",
                     "TS_DISABLE_PORTMAPPER=true", "TS_DEBUG_FIREWALL_MODE=nftables", "StartLimitBurst=5",
                     "WantedBy=multi-user.target", "ExecStart=/usr/bin/python3 -I "+tailscale.LAUNCH+" daemon"):
            self.assertIn(item, unit)
        self.assertIn("--no-logs-no-support", tailscale.DAEMON_ARGS)
        self.assertEqual([args for args in self.runs if args[0] == "systemctl"],
                         [("systemctl", "daemon-reload"), ("systemctl", "start", tailscale.UNIT)])
        self.runs.clear()
        self.socket.unlink()
        self.start()
        self.assertNotIn(("systemctl", "daemon-reload"), self.runs)

    def test_another_tailscale_or_an_open_firewall_is_refused(self):
        with self.assertRaisesRegex(ValueError, "TAILSCALE-CONFLICT"):
            self.start(which="/usr/bin/tailscale")
        self.firewall = "policy accept;"
        with self.assertRaisesRegex(ValueError, "TAILSCALE-FIREWALL"):
            self.start()
        self.assertFalse(self.unit.exists())
        self.assertFalse([args for args in self.runs if args[0] == "systemctl"])

    def test_removal_deletes_the_unit(self):
        with self.patched(), mock.patch.multiple(tailscale, vendors=lambda: {"tailscale": {}},
                                                 active=lambda pin: True), \
                mock.patch.object(tailscale.sp, "run", lambda *a, **k: types.SimpleNamespace(returncode=0)):
            self.unit.write_text(tailscale.SERVICE)
            tailscale.stop()
        self.assertFalse(self.unit.exists())
        self.assertEqual([args[:2] for args in self.runs],
                         [("systemctl", "stop"), ("systemctl", "disable"), ("systemctl", "daemon-reload")])

    def test_doctor_flags_an_enabled_unit_that_did_not_start(self):
        with mock.patch.multiple(tailscale, binaries=lambda pin: ("cli", "daemon"), active=lambda pin: False), \
                mock.patch.object(tailscale, "enabled", return_value=True):
            self.assertFalse(tailscale.check({}))
        with mock.patch.multiple(tailscale, binaries=lambda pin: ("cli", "daemon"), active=lambda pin: False), \
                mock.patch.object(tailscale, "enabled", return_value=False):
            self.assertTrue(tailscale.check({}))


class TailscaleLaunch(unittest.TestCase):
    """The unit's ExecStart repeats every check before it becomes tailscaled."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name).resolve()
        state, opt = root/"state", root/"opt"
        state.mkdir()
        (opt/"g1").mkdir(parents=True)
        (opt/"current").symlink_to(opt/"g1")
        self.pin = {"version": "1"}
        self.plan = {"generation": "g1", "plan": {"vendor": {"tailscale": self.pin}}}
        (state/"state.json").write_text(json.dumps(self.plan))
        self.state = state
        self.calls = []
        patcher = mock.patch.multiple(tailscale, STATE=state, OPT=opt, guard=lambda: self.calls.append("guard"),
                                      vendors=lambda: {"tailscale": self.pin},
                                      binaries=lambda pin: ("/opt/tailscale", "/opt/tailscaled"),
                                      preflight=lambda: self.calls.append("preflight"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def launch(self, ppid=1, environ=None):
        with mock.patch.object(tailscale.os, "getppid", return_value=ppid), \
                mock.patch.dict(tailscale.os.environ, environ or {"INVOCATION_ID": "x"}, clear=True), \
                mock.patch.object(tailscale.os, "execv", lambda path, args: self.calls.append(args)):
            tailscale.launch()

    def test_checks_then_runs_the_locked_daemon(self):
        self.launch()
        self.assertEqual(self.calls, ["guard", "preflight", ["/opt/tailscaled", *tailscale.DAEMON_ARGS]])

    def test_refused_outside_its_unit_or_when_not_selected(self):
        with self.assertRaisesRegex(ValueError, "TAILSCALE-UNIT-ONLY"):
            self.launch(ppid=4242)
        with self.assertRaisesRegex(ValueError, "TAILSCALE-UNIT-ONLY"):
            self.launch(environ={"PATH": "/usr/bin"})
        self.plan["plan"]["vendor"] = {}
        (self.state/"state.json").write_text(json.dumps(self.plan))
        with self.assertRaisesRegex(ValueError, "TAILSCALE-NOT-ACTIVE"):
            self.launch()
        self.assertNotIn("preflight", self.calls)


class Skills(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.mark = Path(work.name)/"skills-incomplete"
        self.virt = "kvm"
        patcher = mock.patch.multiple(transaction, SKILLS_MARK=self.mark,
                                      scaled=lambda seconds, factor=3: seconds*factor if self.virt == "qemu" else seconds)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(transaction.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def install(self, *replies):
        replies = list(replies)
        calls = []

        def as_user(user, *args, **kw):
            calls.append((args, kw["timeout"]))
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return json.dumps(reply)
        with mock.patch.object(transaction, "as_user", as_user), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, mock.patch("sys.stdout"):
            result = transaction.install_skills("orca")
        return result, calls, err.getvalue()

    def report(self, left=0, missing=()):
        return {"executed": True, "summary": {"ok": True, "leftAloneCount": left}, "notInstalled": list(missing)}

    def test_all_skills_go_to_all_five_clis(self):
        self.mark.write_text("old notice")
        ok, calls, warning = self.install(self.report())
        self.assertTrue(ok)
        self.assertEqual(warning, "")
        self.assertFalse(self.mark.exists())
        args = calls[0][0]
        self.assertEqual(args[:4], ("orca-ide", "skills", "install", "--all"))
        agents = args[args.index("--agent")+1].split(",")
        self.assertEqual(sorted(agents), ["antigravity", "claude", "codex", "grok", "opencode2"])

    def test_skipped_locations_are_reported(self):
        self.assertIn("skipped", self.install(self.report(left=2))[2])

    def test_one_failure_is_retried(self):
        ok, calls, warning = self.install(sp.TimeoutExpired("orca-ide", 60), self.report())
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)
        self.assertFalse(self.mark.exists())

    def test_emulated_guests_get_a_longer_timeout(self):
        self.assertEqual(self.install(self.report())[1][0][1], 60)
        self.virt = "qemu"
        self.assertEqual(self.install(self.report())[1][0][1], 300)

    def test_incomplete_install_warns_and_leaves_a_login_notice(self):
        for reply in (self.report(missing=["x"]), sp.CalledProcessError(1, "orca-ide"), {"executed": False}):
            with self.subTest(reply=str(reply)):
                ok, calls, warning = self.install(reply, reply)
                self.assertFalse(ok)
                self.assertEqual(len(calls), 2)
                self.assertIn("incomplete", warning)
                self.assertIn(transaction.SKILLS_FIX, warning)
                self.assertEqual(self.mark.read_text(), transaction.SKILLS_FIX+"\n")

    def test_login_profile_shows_the_notice_to_the_operator(self):
        from orcaos import guest
        text = guest.PROFILE.format(uid=1000)
        self.assertIn('if [ "$(id -u)" = 1000 ]', text)
        self.assertIn("/etc/orcaos/skills-incomplete", text)
        self.assertIn("orcaos doctor", text)


class MissingSkills(unittest.TestCase):
    """The doctor probe reads a dry run: anything but keep or leave is missing."""

    @staticmethod
    def plan(*ops):
        skills = {}
        for name, kind in ops:
            skills.setdefault(name, []).append({"kind": kind, "path": "/home/orca/x/"+name})
        return {"executed": False, "notInstalled": [],
                "plan": {"skills": [{"name": n, "ops": o} for n, o in skills.items()]}}

    def missing(self, reply):
        with mock.patch.object(transaction, "as_user", lambda *a, **k: json.dumps(reply)), \
                mock.patch.object(transaction, "scaled", lambda seconds, factor=3: seconds):
            return transaction.missing_skills("orca")

    def test_all_in_place(self):
        self.assertEqual(self.missing(self.plan(("orca-cli", "keep"), ("orchestration", "keep"))), [])

    def test_missing_link_or_copy_is_named(self):
        reply = self.plan(("orca-cli", "keep"), ("orca-cli", "link"), ("orchestration", "write"),
                          ("jira-tickets", "leave"))
        self.assertEqual(self.missing(reply), ["orca-cli", "orchestration"])

    def test_dry_run_is_requested(self):
        seen = []
        with mock.patch.object(transaction, "as_user", lambda *a, **k: seen.append(a) or json.dumps(self.plan())), \
                mock.patch.object(transaction, "scaled", lambda seconds, factor=3: seconds):
            transaction.missing_skills("orca")
        self.assertIn("--dry-run", seen[0])


if __name__ == "__main__":
    unittest.main()
