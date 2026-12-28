import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import distribute, launch


class DistributionTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.base = self.root/"base.qcow2"
        self.base.write_bytes(b"clean")
        self.efi = self.root/"vars"
        self.efi.write_bytes(b"firmware")

    def initialize(self, name):
        def create(command, check):
            self.assertEqual(command[1:8], ["create", "-q", "-f", "qcow2", "-F", "qcow2", "-b"])
            command[-1].write_bytes(b"overlay")
        real_open = os.open
        locks = []

        def capture(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_DIRECTORY and path == self.root/name:
                locks.append(fd)
            return fd
        try:
            with patch.object(launch.sp, "run", create), patch.object(os, "open", capture):
                return launch.initialize(self.root/name, self.base, self.efi)
        finally:
            for fd in locks:
                os.close(fd)

    def test_persistent_distinct_guests(self):
        guest, identity = self.initialize("one")
        (guest/"efi").write_bytes(b"changed")
        self.assertEqual((guest, identity), self.initialize("one"))
        other, second = self.initialize("two")
        self.assertNotEqual(identity, second)
        self.assertEqual((guest/"efi").read_bytes(), b"changed")
        self.assertEqual((other/"efi").read_bytes(), b"firmware")
        self.assertEqual(self.base.read_bytes(), b"clean")

    def test_rejects_replaced_base_and_unsafe_state(self):
        self.initialize("one")
        self.base.write_bytes(b"replacement")
        with self.assertRaisesRegex(ValueError, "Base image changed"):
            self.initialize("one")
        (self.root/"two").symlink_to(self.root/"one")
        with self.assertRaises(ValueError):
            self.initialize("two")
        (self.root/"one").chmod(0o755)
        with self.assertRaises(ValueError):
            self.initialize("one")

    def test_cache_refuses_extras_even_before_iso_creation(self):
        with patch.object(distribute, "hashes", return_value={}), patch.object(distribute, "iso") as build:
            with self.assertRaisesRegex(ValueError, "CACHE-CONTENTS"):
                distribute.cache_image(self.root, self.root/"private.iso")
            build.assert_not_called()

    def test_reject_symlink_and_comma_in_drive(self):
        link = self.root/"link"
        link.symlink_to(self.base)
        comma = self.root/"disk,readonly=off"
        comma.touch()
        for path in (link, comma):
            with self.assertRaises(ValueError):
                launch.regular(path)
