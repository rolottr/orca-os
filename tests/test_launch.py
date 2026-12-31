"""vm/launch.py: guest state for container intents and the QEMU command it starts."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import uuid
from unittest import mock

from vm import launch, qemu
from tests.support import efi_vars, overlay

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOv0dWYt6mWbmDUsgmB0WI1V0bK6Ms6GObXxbjpycDmK"


class Intents(unittest.TestCase):
    """ORCAOS_GUEST=prepare:ID creates a guest once and resume:ID only reopens that guest."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.base = self.root/"base.qcow2"
        self.base.write_bytes(b"base")
        self.efi = self.root/"vars"
        self.efi.write_bytes(efi_vars())
        self.id = str(uuid.uuid4())
        self.fds = []
        real = launch.os.open

        def keep(path, flags, *args, **kw):
            fd = real(path, flags, *args, **kw)
            if flags & launch.os.O_DIRECTORY:  # the state lock
                self.fds.append(fd)
            return fd

        def create(cmd, check):  # qemu-img create -f qcow2 -F qcow2 -b BASE DISK
            cmd[-1].write_bytes(overlay(str(cmd[-2])))
        for patcher in (mock.patch.object(launch.sp, "run", create),
                        mock.patch.object(launch.os, "open", keep)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def initialize(self, intent, name="state"):
        # Each call holds the state lock like a running launcher. Release it afterwards.
        try:
            return launch.initialize(self.root/name, self.base, self.efi, intent=intent)
        finally:
            while self.fds:
                launch.os.close(self.fds.pop())

    def test_prepare_then_resume_keep_one_guest(self):
        guest, machine = self.initialize("prepare:"+self.id)
        self.assertEqual(machine, self.id)
        self.assertEqual(self.initialize("prepare:"+self.id), (guest, machine))
        self.assertEqual(self.initialize("resume:"+self.id), (guest, machine))

    def test_resume_needs_the_same_guest(self):
        with self.assertRaisesRegex(ValueError, "Restore the original"):
            self.initialize("resume:"+self.id)
        self.initialize("prepare:"+self.id)
        with self.assertRaisesRegex(ValueError, "Restore the original"):
            self.initialize("resume:"+str(uuid.uuid4()))

    def test_an_empty_or_cut_disk_or_efi_file_is_refused_at_every_start(self):
        guest, _ = self.initialize("prepare:"+self.id)
        for name in ("disk.qcow2", "efi"):
            original = (guest/name).read_bytes()
            for data in (b"", original[:len(original)//2], original[:-1]):
                with self.subTest(name, size=len(data)):
                    (guest/name).write_bytes(data)
                    with self.assertRaisesRegex(ValueError, "is empty or damaged"):
                        self.initialize("resume:"+self.id)
            (guest/name).write_bytes(original)
        self.initialize("resume:"+self.id)

    def test_data_cannot_overlap_refcounts_and_snapshot_entries_must_be_whole(self):
        guest, _ = self.initialize("prepare:"+self.id)
        path = guest/"disk.qcow2"
        disk = bytearray(path.read_bytes())
        l1, refcounts = struct.unpack_from(">QQ", disk, 40)
        l2 = struct.unpack_from(">Q", disk, l1)[0] & ((1 << 56) - 1)
        struct.pack_into(">Q", disk, l2, refcounts)
        path.write_bytes(disk)
        with self.assertRaisesRegex(ValueError, "overlaps the refcount table"):
            self.initialize("resume:"+self.id)
        disk = bytearray(overlay(str(self.base)))
        struct.pack_into(">IQ", disk, 60, 2, len(disk))
        entry = struct.pack(">12xHH20xI", 1, 2, 4) + bytes(7)
        path.write_bytes(disk + entry + b"\0" + entry)
        self.initialize("resume:"+self.id)
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, "snapshot table"):
            self.initialize("resume:"+self.id)

    def test_unknown_intent_or_bad_id_is_refused(self):
        with self.assertRaises(ValueError):
            self.initialize("erase:"+self.id)
        with self.assertRaises(ValueError):
            self.initialize("prepare:not-a-uuid")
        self.assertFalse((self.root/"state/guest").exists())


class Command(unittest.TestCase):
    """main() starts QEMU with the chosen size, acceleration, loopback SSH and a read-only cache."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.guest = self.root/"guest"
        self.guest.mkdir()
        (self.root/"base.qcow2").write_bytes(b"base")
        (self.root/"cache.iso").write_bytes(b"cache")
        (self.root/"key.pub").write_text(KEY+"\n")
        self.machine = str(uuid.uuid4())

    def start(self, *args, kvm=False, size=("minimal", 8192)):
        started = []
        argv = ["launch.py", "--base", str(self.root/"base.qcow2"), "--state", str(self.root),
                "--public-key", str(self.root/"key.pub"), *args]
        with mock.patch.multiple(launch, check_container_network=lambda: None,
                                 initialize=lambda *a, **k: (self.guest, self.machine),
                                 read_public=lambda path: KEY, choose_size=lambda *a: size,
                                 kvm_usable=lambda *a, **k: kvm, supervise=lambda cmd, timeout: started.append(cmd)), \
                mock.patch.object(sys, "argv", argv), mock.patch.object(launch.os, "chdir"), \
                mock.patch.object(launch.os, "getuid", return_value=1000), \
                mock.patch("builtins.print"):
            launch.main()
        return started[0]

    @staticmethod
    def value(command, flag):
        return command[command.index(flag)+1]

    def test_emulated_minimal_guest(self):
        command = self.start("--ssh", "2299")
        self.assertEqual(self.value(command, "-accel"), "tcg")
        self.assertEqual(self.value(command, "-cpu"), "max")
        self.assertEqual((self.value(command, "-smp"), self.value(command, "-m")), ("2", "8192"))
        self.assertEqual(self.value(command, "-uuid"), self.machine)
        self.assertEqual(self.value(command, "-serial"), "chardev:tty")
        self.assertEqual(self.value(command, "-qmp"), "unix:qmp.sock,server=on,wait=off")
        self.assertEqual(self.value(command, "-smbios"), "type=1,serial=orcaos:"+KEY.split()[1])
        network = " ".join(command)
        self.assertIn("hostfwd=tcp:127.0.0.1:2299-", network)
        self.assertIn("restrict=on", network)
        self.assertNotIn("0.0.0.0", network)

    def test_kvm_when_usable_and_cache_is_read_only(self):
        command = self.start("--cache", str(self.root/"cache.iso"), kvm=True, size=("developer", 16384))
        self.assertEqual((self.value(command, "-accel"), self.value(command, "-cpu")), ("kvm", "host"))
        self.assertEqual(self.value(command, "-smp"), "4")
        self.assertIn(f"if=virtio,format=raw,readonly=on,file={self.root/'cache.iso'}", command)

    def test_arm64_guest_uses_aarch64_virt_and_aavmf(self):
        emulated = self.start("--arch", "arm64", kvm=False, size=("developer", 16384))
        self.assertEqual(emulated[0], "qemu-system-aarch64")
        self.assertEqual((self.value(emulated, "-machine"), self.value(emulated, "-accel"),
                          self.value(emulated, "-cpu")), ("virt", "tcg", "neoverse-n1"))
        self.assertIn("if=pflash,unit=0,format=raw,readonly=on,file=/usr/share/AAVMF/AAVMF_CODE.fd", emulated)
        accelerated = self.start("--arch", "arm64", kvm=True, size=("developer", 16384))
        self.assertEqual((self.value(accelerated, "-machine"), self.value(accelerated, "-accel"),
                          self.value(accelerated, "-cpu")), ("virt,gic-version=host", "kvm", "host"))
        self.assertEqual(launch.size_mark({"preset": "developer", "modules": []}, "arm64"),
                         "orcaos-size-developer-16384-arm64")
        self.assertEqual(launch.size_mark({"preset": "developer", "modules": []}, "amd64"),
                         "orcaos-size-developer-16384")

    def test_lab_seed_keeps_its_own_key_and_plain_console(self):
        code, variables = self.root/"code", self.root/"vars"
        code.write_bytes(b"code")
        with variables.open("wb") as stream:
            stream.truncate((4 << 20) - 4)
        cfg = dict(arch="amd64", cpu="Nehalem", cores=2, ram=8, ssh=2299, secure=True,
                   instance="seeded", drives=["disk.raw", "seed.iso"], wrong_rtc=True)
        with mock.patch.object(qemu, "firmware", return_value=(code, variables)):
            command = qemu.command(self.guest, cfg)
        self.assertEqual(self.value(command, "-cpu"), "Nehalem")
        self.assertEqual(self.value(command, "-machine"), "q35,smm=on")
        self.assertEqual(self.value(command, "-serial"), "stdio")
        self.assertEqual(self.value(command, "-qmp"), "unix:control,server=on,wait=off")
        self.assertIn("file=seed.iso,if=none,id=d1,format=raw,readonly=on", command)
        self.assertIn("base=2020-01-01T00:00:00,clock=vm", command)
        self.assertNotIn("-smbios", command)

    def test_installer_media_keeps_boot_priority_over_the_target(self):
        for usb, kind in ((False, "scsi-cd"), (True, "usb-storage")):
            with self.subTest(usb=usb):
                drives = qemu.installer_drives("installer.iso", "cache.iso", usb)
                self.assertTrue(any(d.startswith(kind+",drive=boot,") and d.endswith("bootindex=1") for d in drives))
                self.assertIn("virtio-blk-pci,drive=target,serial=orcaos-0,bootindex=2", drives)

    def test_bad_options_stop_before_qemu(self):
        for args in (["--ssh", "80"], ["--memory", "4096"], ["--stop-timeout", "0"]):
            with self.subTest(args=args), self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                self.start(*args)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            self.start("--accel", "kvm")


if __name__ == "__main__":
    unittest.main()
