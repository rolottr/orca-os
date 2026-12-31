"""Fake the guest block devices, firmware and local seed mount."""
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from orcaos import network
from stick import early
from tests.test_firstboot import KEY
from vm import cloudinit, keys, payload


class Enrollment(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.serial = self.root/"serial"
        patcher = mock.patch.object(keys, "Path", return_value=self.serial)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.local = self.root/"operator.pub"
        patcher = mock.patch.object(cloudinit, "LOCAL", self.local)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_writer_key_file_enrolls_one_ed25519_key_and_refuses_anything_else(self):
        with mock.patch.object(cloudinit, "seed_key") as seed:
            self.local.write_text(KEY+" operator\n")
            self.local.chmod(0o644)
            info = {}
            self.assertEqual(cloudinit.operator_key(info), KEY)
            self.assertTrue(info["generic"])
            for text in ("", "ssh-rsa AAAAB3NzaC1yc2E", KEY+"\n"+KEY+"\n", "command=x "+KEY):
                self.local.write_text(text)
                with self.assertRaises(ValueError):
                    cloudinit.operator_key({})
            self.local.write_text(KEY+"\n")
            self.local.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "operator.pub"):
                cloudinit.operator_key({})
            seed.assert_not_called()

    def test_launcher_wins_and_a_broken_launcher_key_cannot_fall_back(self):
        with mock.patch.object(cloudinit, "seed_key") as seed:
            self.serial.write_text("orcaos:"+KEY.split()[1])
            info = {}
            self.assertEqual(cloudinit.operator_key(info), KEY)
            self.assertNotIn("generic", info)
            self.serial.write_text("orcaos:invalid")
            with self.assertRaises(ValueError):
                cloudinit.operator_key(info)
            seed.assert_not_called()

    def test_nocloud_and_configdrive_read_only_with_or_without_dmi(self):
        config = {"ssh_authorized_keys": [KEY+" operator"], "runcmd": ["ignored"], "ssh_pwauth": True}
        for label, path in (("CIDATA", "user-data"), ("config-2", "openstack/latest/user_data")):
            if label == "config-2":
                self.serial.write_text("VMware serial")
            device = dict(label=label, path="/dev/sr1", fstype="iso9660")
            calls = []

            def run(*args):
                calls.append(args)
                if args[0] == "lsblk":
                    return json.dumps({"blockdevices": [device]})
                if args[0] == "mount":
                    target = Path(args[-1])/path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("#cloud-config\n"+json.dumps(config))

            folder = tempfile.TemporaryDirectory(dir=self.root)
            with mock.patch.object(cloudinit.tempfile, "TemporaryDirectory", return_value=folder), \
                    mock.patch.object(cloudinit, "run", run):
                info = {}
                self.assertEqual(cloudinit.operator_key(info), KEY)
                self.assertTrue(info["generic"])
            self.assertIn("ro,nodev,nosuid,noexec,nosymfollow", calls[-2])
            self.assertEqual(calls[-1], ("umount", folder.name))

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "Ubuntu guest PyYAML")
    def test_proxmox_block_list(self):
        text = "#cloud-config\nuser: orca\nssh_authorized_keys:\n  - "+KEY+" name\nusers:\n  - default\n"
        self.assertEqual(cloudinit.cloud_key(text), KEY)
        with self.assertRaisesRegex(ValueError, "ssh_authorized_keys"):
            cloudinit.cloud_key("#cloud-config\npassword: ignored\n")

    def test_missing_ambiguous_and_invalid_keys_stop_enrollment(self):
        seed = dict(label="cidata", path="/dev/vdb", fstype="iso9660")
        for devices in ([], [seed, seed]):
            with mock.patch.object(cloudinit, "run", return_value=json.dumps({"blockdevices": devices})), \
                    self.assertRaisesRegex(ValueError, "Missing operator SSH key"):
                cloudinit.operator_key({})
        for value in (None, [], [KEY, KEY], ["bad"], ["command=bad "+KEY], [KEY+"\n"+KEY]):
            with self.assertRaises(ValueError):
                cloudinit.cloud_key(json.dumps({"ssh_authorized_keys": value}))

    def test_seed_writer_round_trip(self):
        with mock.patch.object(payload, "iso") as build:
            payload.nocloud(self.root, "seed.iso", {"ssh_authorized_keys": [KEY]}, "sample")
            build.assert_called_once_with(self.root, "seed.iso", "cidata")
        self.assertEqual(cloudinit.cloud_key((self.root/"user-data").read_text()), KEY)


class Hypervisor(unittest.TestCase):
    def test_fallback_dhcp_preserves_the_private_network(self):
        with tempfile.TemporaryDirectory() as work:
            network.stage_network(Path(work), next(iter(network.MIRRORS)))
            links = json.loads((Path(work)/"etc/netplan/90-orcaos.yaml").read_text())["network"]["ethernets"]
        self.assertTrue(links["zz-dhcp"]["dhcp4"])
        self.assertEqual(links["zz-dhcp"]["match"], {"name": "e*"})
        self.assertEqual(links["management"]["match"], {"macaddress": keys.MANAGEMENT_MAC})

    def test_installer_requires_one_blank_candidate_and_separate_cache(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root/"proc").mkdir()
            (root/"proc/swaps").write_text("header\n")
            block = root/"sys/class/block/sda"
            (block/"holders").mkdir(parents=True)
            (block/"diskseq").write_text("2")
            target = dict(type="disk", name="sda", path="/dev/sda", serial=None, pkname=None,
                          ro=False, rm=False, mountpoints=[None], tran="scsi")
            cache = dict(type="rom", label="ORCAOS", path="/dev/sr1", ro=True, fstype="iso9660")
            devices = [dict(type="rom"), cache, target]

            def run(*args):
                return json.dumps({"blockdevices": devices}) if args[0] == "lsblk" else ""

            with mock.patch.multiple(early, Path=lambda path: root/path.lstrip("/"), run=run,
                                     boot_device=lambda items: items[0], check_signatures=mock.Mock()):
                dev, medium = early.disks(False, io.StringIO(), generic=True)
                self.assertEqual((dev["diskseq"], medium), ("2", "/dev/sr1"))
                self.assertEqual(early.storage(dev, 1, 2, generic=True)["config"][0]["match"], {"path": "/dev/sda"})
                with self.assertRaisesRegex(ValueError, "AMBIGUOUS-BOOT"):
                    early.disks(False, io.StringIO())
                devices.append(target)
                with self.assertRaisesRegex(ValueError, "AMBIGUOUS-TARGET"):
                    early.disks(False, io.StringIO(), generic=True)
                devices.pop()
                target["children"] = [{}]
                with self.assertRaisesRegex(ValueError, "INELIGIBLE-TARGET"):
                    early.disks(False, io.StringIO(), generic=True)
