"""Every installation route ends with one durable setup-complete marker.

SSH, the boot announcement and automatic security updates all wait for that
marker, so a guest whose setup failed stays closed and retries setup instead.
The cloud image (vm/firstboot.py) route is covered in test_firstboot. This
file runs the ISO enrollment script, the NoCloud bootstrap script and the
SSH unit writer with only system commands and paths replaced.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from orcaos import access, common, network, updates
from vm import distribute

ROOT = Path(__file__).resolve().parents[1]
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOv0dWYt6mWbmDUsgmB0WI1V0bK6Ms6GObXxbjpycDmK"


class Root:
    """A temporary folder standing in for the guest's /."""

    def __init__(self, test):
        work = tempfile.TemporaryDirectory()
        test.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.complete = self.path(common.COMPLETE)
        self.calls = []
        patcher = mock.patch.multiple(network, COMPLETE=self.complete, run=self.systemctl,
                                      ready=lambda user: self.calls.append(("ready", user)))
        patcher.start()
        test.addCleanup(patcher.stop)

    def path(self, value):
        return self.root/str(value).lstrip("/")

    def systemctl(self, *args, **_):
        self.calls.append((*args, "after-marker" if self.complete.exists() else "before-marker"))
        return ""

    def opened(self):
        return [call for call in self.calls if call[:2] == ("systemctl", "start") or call[0] == "ready"]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT/path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OPENED = [("systemctl", "start", "orcaos-ssh.socket", "after-marker"), ("ready", "orca")]


class Units(unittest.TestCase):
    def test_every_gate_uses_the_same_marker(self):
        self.assertEqual(str(updates.COMPLETE), str(common.COMPLETE))
        self.assertIn(f"ConditionPathExists=!{common.COMPLETE}\n", distribute.SERVICE)
        late = (ROOT/"stick/late.py").read_text()
        self.assertIn(f"ConditionPathExists=!{common.COMPLETE}\n", late)
        for name, content in updates.files():
            if name.endswith("50-orcaos.conf"):
                self.assertIn(f"ConditionPathExists={common.COMPLETE}\n", content)

    def test_management_writes_ssh_units_that_stay_closed_until_setup_completes(self):
        self.check_management({"console": "hvc0"}, "vsock::22")
        self.check_management({"console": "ttyS0"}, access.MANAGEMENT_ADDRESS+":22")
        self.check_management({"console": "ttyS0", "generic": True}, "0.0.0.0:22")

    def check_management(self, mode, endpoint):
        guest = Root(self)
        etc = guest.path("/etc/orcaos")
        etc.mkdir(parents=True)
        (etc/"instance.json").write_text(json.dumps(dict(public=KEY, instance="orcaos-1", **mode)))
        guest.path("/dev").mkdir()
        guest.path("/dev/null").touch()
        generator = guest.path("/etc/systemd/system-generators/systemd-ssh-generator")
        generator.parent.mkdir(parents=True)
        generator.symlink_to(guest.path("/dev/null"))
        guest.path("/etc/systemd/system").mkdir(parents=True)
        guest.path("/etc/ssh").mkdir()
        guest.path("/run").mkdir()
        commands = []

        def run(*args, **_):
            commands.append(args)
            return "orca L 2026-01-01" if args[0] == "passwd" else ""
        with mock.patch.multiple(access, Path=guest.path, ETC=etc, run=run, guard=lambda: "orca",
                                 wait_dhcp=lambda: True, dhcp_route=lambda: {"dev": "ens18"},
                                 management_nic=lambda: "eth1",
                                 pwd=types.SimpleNamespace(getpwnam=lambda name: types.SimpleNamespace(
                                     pw_uid=1000, pw_dir="/home/orca"))):
            access.management()
        units = guest.path("/etc/systemd/system")
        self.assertIn(f"ListenStream={endpoint}\n", (units/"orcaos-ssh.socket").read_text())
        if mode.get("generic"):
            rules = guest.path("/etc/nftables.conf").read_text()
            self.assertIn('iifname "ens18" meta nfproto ipv4 tcp dport 22 accept', rules)
            self.assertNotIn(access.MANAGEMENT_GATEWAY, rules)
            self.assertIn("PasswordAuthentication no", (etc/"sshd").read_text())
        elif mode["console"] == "ttyS0":
            self.assertIn("ip saddr "+access.MANAGEMENT_GATEWAY, guest.path("/etc/nftables.conf").read_text())
        for unit in ("orcaos-ssh.socket", "orcaos-ready.service"):
            self.assertIn(f"\nConditionPathExists={common.COMPLETE}\n", (units/unit).read_text())
        systemctl = [args[1:] for args in commands if args[0] == "systemctl"]
        self.assertIn(("enable", "orcaos-ssh.socket"), systemctl)
        self.assertFalse([args for args in systemctl if "--now" in args or
                          (args[0] in ("start", "restart") and args[1] != "nftables")])
        self.assertFalse(guest.complete.exists())


class IsoEnrollment(unittest.TestCase):
    def setUp(self):
        self.guest = Root(self)
        self.etc = self.guest.path("/etc/orcaos")
        self.etc.mkdir(parents=True)
        self.state = self.guest.path("/var/lib/orcaos")
        self.state.mkdir(parents=True)
        (self.etc/"intent.json").write_text(json.dumps(dict(user="orca", profile={})))
        (self.etc/"instance.json").write_text("{}")
        self.enroll = load("stick/enroll.py", "orcaos_enroll_under_test")
        self.applied = []
        patcher = mock.patch.multiple(self.enroll, ETC=self.etc, STATE=self.state, Path=self.guest.path,
                                      run=lambda *args, **_: "kvm",
                                      apply=lambda profile, resume: self.applied.append(resume))
        patcher.start()
        self.addCleanup(patcher.stop)
        for patcher in (mock.patch.object(self.enroll.os, "getuid", return_value=0),
                        mock.patch.object(self.enroll.sys, "stdin", mock.Mock(isatty=lambda: True)),
                        mock.patch("builtins.print")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_success_marks_media_and_completion_then_opens_ssh(self):
        self.enroll.main()
        self.assertTrue((self.etc/"enrolled").exists())
        self.assertTrue(self.guest.complete.exists())
        self.assertEqual(self.guest.opened(), OPENED)

    def test_failed_install_leaves_ssh_closed_and_setup_to_retry(self):
        def unhealthy(profile, resume):
            raise ValueError("SERVER-HEALTH")
        with mock.patch.object(self.enroll, "apply", unhealthy), self.assertRaisesRegex(ValueError, "SERVER-HEALTH"):
            self.enroll.main()
        self.assertFalse(self.guest.complete.exists())
        self.assertEqual(self.guest.opened(), [])
        # The next boot runs enrollment again, since its unit waits for the marker.
        self.enroll.main()
        self.assertEqual(self.guest.opened(), OPENED)


class NoCloudBootstrap(unittest.TestCase):
    """vm/seed/bootstrap.py, run as cloud-init runs it, with its paths moved into a temporary root."""

    def setUp(self):
        self.guest = Root(self)
        g = self.guest.path
        payload = g("/run/payload")
        for name in ("guest/launch", "guest/browser", "bin/orcaos"):
            (payload/name).parent.mkdir(parents=True, exist_ok=True)
            (payload/name).write_text("#!/bin/sh\n")
        manifest = {name: hashlib.sha256((payload/name).read_bytes()).hexdigest()
                    for name in ("guest/launch", "guest/browser", "bin/orcaos")}
        (payload/"manifest.json").write_text(json.dumps(manifest))
        info = dict(instance="orcaos-1", arch="amd64", user="orca", console="ttyS0",
                    manifest=hashlib.sha256((payload/"manifest.json").read_bytes()).hexdigest())
        g("/mnt/orcaos").mkdir(parents=True)
        (g("/mnt/orcaos")/"instance.json").write_text(json.dumps(info))
        (g("/mnt/orcaos")/"profile.json").write_text("{}")
        g("/var/lib/cloud/data").mkdir(parents=True)
        g("/var/lib/cloud/data/instance-id").write_text("orcaos-1\n")
        g("/etc/systemd").mkdir(parents=True)
        g("/etc/cloud").mkdir()
        g("/etc/os-release").write_text('VERSION_ID="26.04"\n')
        g("/etc/machine-id").write_text("abc\n")
        for disk in ("vdb", "vdc"):
            g(f"/sys/class/block/{disk}").mkdir(parents=True)
            g(f"/sys/class/block/{disk}/ro").write_text("1\n")
        g("/usr/local/bin").mkdir(parents=True)
        self.returncode = 0

    def bootstrap(self):
        commands = []
        test = self

        class Apply:
            def __init__(self, args, **_):
                commands.append(tuple(map(str, args)))
                self.returncode = test.returncode

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def wait(self, timeout=None):
                return self.returncode

        def check_output(args, **_):
            return {"systemd-detect-virt": "kvm\n", "dpkg": "amd64\n"}[args[0]]

        def run(args, **_):
            commands.append(tuple(map(str, args)))
            return subprocess.CompletedProcess(args, 0)
        with mock.patch("pathlib.Path", self.guest.path), \
                mock.patch.multiple(subprocess, check_output=check_output, run=run, Popen=Apply), \
                mock.patch("os.getuid", return_value=0), mock.patch("builtins.print"), \
                mock.patch("orcaos.packages.copy_cache"), mock.patch("orcaos.profile.hardware"), \
                mock.patch("orcaos.profile.resolve"):
            load("vm/seed/bootstrap.py", "orcaos_bootstrap_under_test")
        return commands

    def test_success_marks_completion_then_opens_ssh(self):
        commands = self.bootstrap()
        self.assertTrue(any(args[0] == "/usr/local/bin/orcaos" and args[1] == "apply" for args in commands))
        self.assertTrue(self.guest.complete.exists())
        self.assertEqual(self.guest.opened(), OPENED)

    def test_failed_apply_leaves_ssh_closed(self):
        self.returncode = 1
        with self.assertRaises(SystemExit):
            self.bootstrap()
        self.assertFalse(self.guest.complete.exists())
        self.assertEqual(self.guest.opened(), [])


if __name__ == "__main__":
    unittest.main()
