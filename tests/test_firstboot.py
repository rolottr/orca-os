"""First boot in the guest: account enrollment, the setup order and activation of preinstalled tools.

The guest's absolute paths are mapped into a temporary folder and system
commands are recorded instead of run, so no guest or root access is needed.
"""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from orcaos import network, preinstall
from vm import firstboot

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOv0dWYt6mWbmDUsgmB0WI1V0bK6Ms6GObXxbjpycDmK"
LARGE = str((64 << 30) // 512)
SMALL = str((8 << 30) // 512)


class Guest:
    """A temporary root standing in for the guest's file system and accounts."""

    def __init__(self, test):
        work = tempfile.TemporaryDirectory()
        test.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.etc = self.root/"etc/orcaos"
        self.etc.mkdir(parents=True)
        (self.root/"etc/machine-id").write_text("abc123\n")
        (self.root/"dev/disk/by-partlabel").mkdir(parents=True)
        self.disk("vda", "vda1", LARGE)
        (self.root/"sys/firmware/efi").mkdir(parents=True)
        self.users = {}
        self.groups = set()
        self.sudo = []
        self.homes = {}
        self.commands = []

    def disk(self, parent, part, size):
        self.parent = parent
        self.source = self.root/"dev"/part
        self.source.touch()
        label = self.root/"dev/disk/by-partlabel/cloudimg-rootfs"
        label.unlink(missing_ok=True)
        label.symlink_to(self.source)
        block = self.root/"sys/class/block"/part
        block.mkdir(parents=True)
        (block/"partition").write_text("1")
        (block/"size").write_text(size)

    def path(self, value):
        return self.root/str(value).lstrip("/")

    def run(self, *args, **_):
        self.commands.append(list(args))
        if args[0] == "findmnt":
            return str(self.source)
        if args[0] == "lsblk":
            return self.parent
        if args[0] == "systemd-detect-virt":
            return "kvm"
        if args[0] == "useradd":
            name = args[-1]
            if name in self.users or name in self.groups or 1000 in self.users.values():
                raise subprocess.CalledProcessError(9, args)
            self.users[name] = 1000
            self.groups.add(name)
            self.sudo.append(name)
            (self.root/"home"/name).mkdir(parents=True)
            (self.root/"home"/name/".bashrc").touch()
        if args[0] == "groupdel":
            self.groups.remove(args[-1])
        return ""

    def userdel(self, args, **_):
        """userdel -r: exit 12 when the home folder is missing."""
        self.commands.append(list(args))
        name = args[-1]
        del self.users[name]
        self.groups.discard(name)
        if name in self.sudo:
            self.sudo.remove(name)
        home = self.root/"home"/name
        if not home.exists():
            return types.SimpleNamespace(returncode=12)
        shutil.rmtree(home)
        return types.SimpleNamespace(returncode=0)

    def getpwnam(self, name):
        if name not in self.users:
            raise KeyError(name)
        return types.SimpleNamespace(pw_uid=self.users[name], pw_dir=self.homes.get(name, "/home/"+name))

    def getpwuid(self, uid):
        for name, value in self.users.items():
            if value == uid:
                return types.SimpleNamespace(pw_name=name)
        raise KeyError(uid)

    def getgrnam(self, name):
        if name == "sudo":
            return types.SimpleNamespace(gr_mem=list(self.sudo))
        if name not in self.groups:
            raise KeyError(name)
        return types.SimpleNamespace(gr_mem=[])

    def patches(self):
        return [mock.patch.multiple(firstboot, Path=self.path, ETC=self.etc, run=self.run,
                                    operator_key=lambda info: KEY,
                                    pwd=types.SimpleNamespace(getpwnam=self.getpwnam, getpwuid=self.getpwuid),
                                    grp=types.SimpleNamespace(getgrnam=self.getgrnam),
                                    sp=types.SimpleNamespace(run=self.userdel, DEVNULL=None,
                                                             CalledProcessError=subprocess.CalledProcessError))]


class Enroll(unittest.TestCase):
    def setUp(self):
        self.guest = Guest(self)
        for patcher in self.guest.patches():
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_fresh_disk_creates_the_operator_once(self):
        firstboot.enroll({"user": "orca", "arch": "amd64"})
        adds = [c for c in self.guest.commands if c[0] == "useradd"]
        self.assertEqual(adds, [["useradd", "-u", "1000", "-m", "-s", "/bin/bash", "-G", "sudo", "orca"]])
        info = json.loads((self.guest.etc/"instance.json").read_text())
        self.assertEqual((info["user"], info["public"], info["machine"]), ("orca", KEY, "abc123"))
        instance = (self.guest.root/"var/lib/cloud/data/instance-id").read_text()
        self.assertEqual(instance, info["instance"])
        self.assertFalse((self.guest.etc/"enrolling.json").exists())

    def test_small_cloud_disk_grows_but_a_small_preinstalled_disk_is_refused(self):
        (self.guest.root/"sys/class/block/vda1/size").write_text(SMALL)
        firstboot.enroll({"user": "orca"})
        self.assertIn(["growpart", "/dev/vda", "1"], self.guest.commands)
        guest = Guest(self)
        (guest.root/"sys/class/block/vda1/size").write_text(SMALL)
        with mock.patch.multiple(firstboot, Path=guest.path, ETC=guest.etc, run=guest.run,
                                 operator_key=lambda info: KEY):
            with self.assertRaisesRegex(ValueError, "PREINSTALLED-DISK-SIZE"):
                firstboot.enroll({"user": "orca", "preinstalled": "lock"})

    def test_scsi_and_nvme_grow_only_the_mounted_labeled_root(self):
        for disk, part in (("sda", "sda1"), ("nvme0n1", "nvme0n1p1")):
            self.guest.disk(disk, part, SMALL)
            firstboot.prepare_root({})
            self.assertIn(["growpart", "/dev/"+disk, "1"], self.guest.commands)
            self.assertIn(["resize2fs", self.guest.source], self.guest.commands)
        self.guest.source = self.guest.root/"dev/sda1"
        self.guest.commands.clear()
        with self.assertRaisesRegex(ValueError, "ROOT-DISK"):
            firstboot.prepare_root({})
        self.assertEqual([cmd[0] for cmd in self.guest.commands], ["findmnt"])

    def marker(self, public=KEY):
        (self.guest.etc/"enrolling.json").write_text(json.dumps(dict(user="orca", machine="abc123", public=public)))

    def finishes(self):
        firstboot.enroll({"user": "orca"})
        self.assertEqual(self.guest.users, {"orca": 1000})
        self.assertEqual(self.guest.sudo, ["orca"])
        self.assertTrue((self.guest.root/"home/orca/.bashrc").exists())
        self.assertTrue((self.guest.etc/"instance.json").exists())
        self.assertFalse((self.guest.etc/"enrolling.json").exists())

    def test_reboot_before_useradd_ran(self):
        self.marker()
        self.finishes()
        self.assertEqual([c[0] for c in self.guest.commands if c[0] in ("useradd", "userdel", "groupdel")],
                         ["useradd"])

    def test_reboot_after_a_complete_useradd_makes_the_account_again(self):
        self.marker()
        self.guest.run("useradd", "-u", "1000", "-m", "-s", "/bin/bash", "-G", "sudo", "orca")
        (self.guest.root/"home/orca/partial").touch()
        self.finishes()
        self.assertFalse((self.guest.root/"home/orca/partial").exists())

    def test_a_home_folder_already_on_the_disk_is_never_removed(self):
        # The reviewer's case: a home folder exists on a fresh target, and setup is interrupted.
        home = self.guest.root/"home/orca"
        home.mkdir(parents=True)
        (home/"prior").touch()
        for attempt in range(2):
            with self.assertRaisesRegex(ValueError, "EXISTING-HOME"):
                firstboot.enroll({"user": "orca"})
        self.assertTrue((home/"prior").exists())
        self.assertFalse((self.guest.etc/"enrolling.json").exists())
        self.assertNotIn("useradd", [c[0] for c in self.guest.commands])
        (home/"prior").unlink()
        home.rmdir()
        home.parent.mkdir(exist_ok=True)
        (home.parent/"elsewhere").mkdir()
        home.symlink_to(home.parent/"elsewhere")
        with self.assertRaisesRegex(ValueError, "EXISTING-HOME"):
            firstboot.enroll({"user": "orca"})

    def test_retry_checks_the_recorded_home(self):
        self.marker()
        self.guest.run("useradd", "-u", "1000", "-m", "-s", "/bin/bash", "-G", "sudo", "orca")
        self.guest.homes["orca"] = "/srv/data"
        with self.assertRaisesRegex(ValueError, "EXISTING-USER"):
            firstboot.enroll({"user": "orca"})
        self.assertNotIn("userdel", [c[0] for c in self.guest.commands])

    def test_a_home_userdel_cannot_remove_stops_setup(self):
        self.marker()
        self.guest.run("useradd", "-u", "1000", "-m", "-s", "/bin/bash", "-G", "sudo", "orca")
        real = self.guest.userdel

        def stuck(args, **kw):
            self.guest.commands.append(list(args))
            del self.guest.users[args[-1]]
            return types.SimpleNamespace(returncode=12)
        self.guest.userdel = stuck
        with mock.patch.object(firstboot, "sp", types.SimpleNamespace(run=stuck, DEVNULL=None,
                                                                      CalledProcessError=subprocess.CalledProcessError)):
            with self.assertRaisesRegex(ValueError, "USERDEL"):
                firstboot.enroll({"user": "orca"})
        self.assertTrue((self.guest.root/"home/orca/.bashrc").exists())
        self.guest.userdel = real

    def test_reboot_inside_useradd_is_cleaned_up(self):
        # Account without sudo membership or home, then only a group, then only a home folder.
        for leftover in ("account", "group", "home"):
            with self.subTest(leftover=leftover):
                self.guest.users.clear()
                self.guest.groups.clear()
                self.guest.sudo.clear()
                shutil.rmtree(self.guest.root/"home", ignore_errors=True)
                (self.guest.etc/"instance.json").unlink(missing_ok=True)
                self.marker()
                if leftover == "account":
                    self.guest.users["orca"] = 1000
                    self.guest.groups.add("orca")
                elif leftover == "group":
                    self.guest.groups.add("orca")
                else:
                    (self.guest.root/"home/orca").mkdir(parents=True)
                self.finishes()

    def test_existing_account_without_a_marker_is_refused(self):
        self.guest.users["orca"] = 1000
        with self.assertRaisesRegex(ValueError, "EXISTING-USER"):
            firstboot.enroll({"user": "orca"})
        self.assertFalse((self.guest.etc/"enrolling.json").exists())
        self.guest.users = {"other": 1000}
        with self.assertRaisesRegex(ValueError, "EXISTING-USER"):
            firstboot.enroll({"user": "orca"})
        self.assertNotIn("useradd", [c[0] for c in self.guest.commands])

    def test_another_key_or_reserved_name_is_refused(self):
        self.guest.users["orca"] = 1000
        self.marker(public="ssh-ed25519 other")
        with self.assertRaisesRegex(ValueError, "EXISTING-USER"):
            firstboot.enroll({"user": "orca"})
        self.assertEqual(self.guest.users, {"orca": 1000})
        with self.assertRaisesRegex(ValueError, "RESERVED-USER"):
            firstboot.enroll({"user": "root"})


class SetupOrder(unittest.TestCase):
    """main() picks activation, a supplied cache or a download, then installs and reports ready."""

    def setUp(self):
        self.guest = Guest(self)
        self.state = self.guest.root/"var/lib/orcaos"
        self.state.parent.mkdir(parents=True)
        self.cache = self.state/"cache"
        self.calls = []
        record = self.calls.append

        def download(user, incoming, plan):
            record(("download", incoming.name))
            incoming.mkdir()

        self.patch = mock.patch.multiple(
            firstboot, Path=self.guest.path, ETC=self.guest.etc, STATE=self.state, CACHE=self.cache,
            run=self.guest.run, ARCH="amd64", resolve=lambda profile: {"vendor": {}},
            hardware=lambda plan: None, guard=lambda: "orca",
            enroll=lambda info: record(("enroll",)),
            activate_preinstalled=lambda info: record(("activate",)),
            download=download, apply=lambda profile, resume: record(("apply", resume)))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        # The real network.finish() runs. Only systemctl and the network check are recorded.
        self.complete = self.guest.etc/"setup-complete"

        def systemctl(*args, **_):
            record(("run", *args, "after-marker" if self.complete.exists() else "before-marker"))
            return ""
        patcher = mock.patch.multiple(network, COMPLETE=self.complete, run=systemctl,
                                      ready=lambda user: record(("ready", user)))
        patcher.start()
        self.addCleanup(patcher.stop)
        for patcher in (mock.patch.object(firstboot.os, "getuid", return_value=0), mock.patch("builtins.print"),
                        mock.patch.object(firstboot.sys, "stdin", mock.Mock(isatty=lambda: True))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def distribution(self, **extra):
        (self.guest.etc/"distribution.json").write_text(json.dumps(dict(user="orca", profile={}, **extra)))

    def test_preinstalled_image_activates_without_downloading_or_installing(self):
        self.distribution(preinstalled="lock")
        firstboot.main()
        self.assertEqual(self.calls, [("enroll",), ("activate",), ("run", "systemctl", "start", "orcaos-ssh.socket", "after-marker"), ("ready", "orca")])
        self.assertTrue(self.complete.exists())

    def test_thin_image_downloads_then_installs(self):
        self.distribution()
        firstboot.main()
        self.assertEqual(self.calls, [("enroll",), ("download", "incoming"), ("apply", False), ("run", "systemctl", "start", "orcaos-ssh.socket", "after-marker"), ("ready", "orca")])
        self.assertTrue(self.complete.exists())
        self.assertTrue(self.cache.is_dir())
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o755)

    def test_seed_on_second_virtio_drive_is_never_used_as_a_cache_after_reboot(self):
        self.distribution()
        (self.guest.etc/"instance.json").write_text('{"generic":true}')
        self.guest.path("/sys/class/block/vdb").mkdir()
        firstboot.main()
        self.assertIn(("download", "incoming"), self.calls)

    def test_reboot_after_an_interrupted_install_resumes_it(self):
        self.distribution()
        (self.guest.etc/"instance.json").write_text("{}")
        self.cache.mkdir(parents=True)
        (self.state/"pending").write_text("{}")
        firstboot.main()
        self.assertEqual(self.calls, [("apply", True), ("run", "systemctl", "start", "orcaos-ssh.socket", "after-marker"), ("ready", "orca")])

    def test_the_failing_step_is_named(self):
        self.distribution()

        def broken(profile, resume):
            raise ValueError("APT-SIMULATION")
        with mock.patch.object(firstboot, "apply", broken), self.assertRaisesRegex(ValueError, "APT-SIMULATION"):
            firstboot.main()
        self.assertEqual(firstboot.STEP, "installing the selected tools")

    def test_failed_server_health_leaves_ssh_closed_and_setup_incomplete(self):
        """A late failure, after the SSH units are written, must not open SSH or mark setup done."""
        for preinstalled in (False, True):
            with self.subTest(preinstalled=preinstalled):
                self.calls.clear()
                self.distribution(**({"preinstalled": "lock"} if preinstalled else {}))

                def unhealthy(*args, **kwargs):
                    raise ValueError("SERVER-HEALTH")
                with mock.patch.multiple(firstboot, apply=unhealthy, activate_preinstalled=unhealthy), \
                        self.assertRaisesRegex(ValueError, "SERVER-HEALTH"):
                    firstboot.main()
                self.assertFalse(self.complete.exists())
                self.assertFalse([call for call in self.calls if call[0] in ("run", "ready")])

    def test_refuses_to_run_outside_a_guest(self):
        self.distribution()
        with mock.patch.object(firstboot.os, "getuid", return_value=1000), \
                self.assertRaisesRegex(ValueError, "GUEST-ONLY"):
            firstboot.main()
        self.assertEqual(self.calls, [])

    def test_detected_hypervisors_still_require_a_vm(self):
        self.distribution(preinstalled="lock")
        for virt in ("kvm", "qemu", "vmware", "microsoft", "oracle", "apple", "amazon", "google"):
            with self.subTest(virt=virt), mock.patch.object(firstboot, "run", return_value=virt):
                firstboot.main()
                self.assertTrue(self.complete.exists())
                self.complete.unlink()
        with mock.patch.object(firstboot, "run", return_value="none"), self.assertRaisesRegex(ValueError, "GUEST-ONLY"):
            firstboot.main()
        self.assertFalse(self.complete.exists())

    def test_accepts_arm64_guest(self):
        self.distribution(arch="arm64")
        with mock.patch.object(firstboot, "ARCH", "arm64"):
            firstboot.main()
        self.assertEqual(self.calls, [("enroll",), ("download", "incoming"), ("apply", False),
                                      ("run", "systemctl", "start", "orcaos-ssh.socket", "after-marker"),
                                      ("ready", "orca")])


class Activation(unittest.TestCase):
    """Preinstalled tools become the first generation exactly once, even across reboots."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name).resolve()
        self.etc, self.state, self.opt = root/"etc", root/"state", root/"opt"
        for folder in (self.etc, self.state, self.opt):
            folder.mkdir()
        self.prepared = self.opt/"preinstalled"
        self.prepared.mkdir()
        self.plan = {"lock": "L1", "groups": ["core"], "packages": {}}
        self.info = {"profile": {}, "preinstalled": "L1", "manifest": "M", "commit": "C"}
        self.receipt = self.etc/"preinstalled.json"
        self.receipt.write_text(json.dumps(dict(plan=self.plan, packages={}, owned=["x"], manifest="M", commit="C")))
        self.calls = []
        record = self.calls.append
        current = self.state/"state.json"

        def switch(user, generation, before, after):
            record(("switch", generation, before, after))
            (self.opt/"current").symlink_to(self.opt/generation)

        def save(state, old):
            current.write_text(json.dumps(state))
        self.patch = mock.patch.multiple(
            preinstall, ETC=self.etc, STATE=self.state, OPT=self.opt, PREPARED=self.prepared,
            RECEIPT=self.receipt, CURRENT=current, PENDING=self.state/"pending",
            guard=lambda: "orca", resolve=lambda profile, overrides: dict(self.plan),
            hardware=lambda plan: None, check_packages=lambda plan, changed: None,
            configure=lambda user: record(("configure",)), switch=switch, save=save,
            finish=lambda state: record(("finish",)), record=lambda event, data: None,
            health=lambda user: record(("health",)))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def generation(self):
        return (self.etc/"activating").read_text()

    def test_first_activation_moves_the_prepared_tree_into_a_generation(self):
        preinstall.activate_preinstalled(self.info)
        generation = self.generation()
        self.assertRegex(generation, "^[0-9a-f]{32}$")
        self.assertFalse(self.prepared.exists())
        self.assertTrue((self.opt/generation).is_dir())
        self.assertEqual(self.calls, [("configure",), ("switch", generation, [], ["core"]), ("finish",)])

    def test_reboot_after_the_rename_reuses_the_same_generation(self):
        (self.etc/"activating").write_text("a"*32)
        self.prepared.rename(self.opt/("a"*32))
        preinstall.activate_preinstalled(self.info)
        self.assertEqual(self.calls[1], ("switch", "a"*32, [], ["core"]))

    def test_a_finished_activation_only_checks_health(self):
        preinstall.activate_preinstalled(self.info)
        self.calls.clear()
        preinstall.activate_preinstalled(self.info)
        self.assertEqual(self.calls, [("health",)])

    def test_a_receipt_from_another_build_is_refused(self):
        for key, value in (("manifest", "other"), ("commit", "other"), ("preinstalled", "L2")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "PREINSTALL-MISMATCH"):
                preinstall.activate_preinstalled(dict(self.info, **{key: value}))
        self.assertEqual(self.calls, [])

    def test_missing_prepared_tree_is_refused(self):
        self.prepared.rmdir()
        with self.assertRaisesRegex(ValueError, "MISSING-PREINSTALL"):
            preinstall.activate_preinstalled(self.info)


if __name__ == "__main__":
    unittest.main()
