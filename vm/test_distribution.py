import hashlib
import json
import os
from pathlib import Path
import subprocess as sp
import tempfile
import unittest
from unittest.mock import patch

from . import acquire, distribute, launch
from .payload import PAYLOAD
from tests.support import efi_vars, overlay


class DistributionTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.base = self.root/"base.qcow2"
        self.base.write_bytes(b"clean")
        self.efi = self.root/"vars"
        self.efi.write_bytes(efi_vars())

    def initialize(self, name):
        def create(command, check):
            self.assertEqual(command[1:8], ["create", "-q", "-f", "qcow2", "-F", "qcow2", "-b"])
            command[-1].write_bytes(overlay(str(command[-2])))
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
        # The guest saves a UEFI variable: the store changes after its headers.
        changed = bytearray(efi_vars())
        changed[4096:4103] = b"changed"
        (guest/"efi").write_bytes(changed)
        self.assertEqual((guest, identity), self.initialize("one"))
        other, second = self.initialize("two")
        self.assertNotEqual(identity, second)
        self.assertEqual((guest/"efi").read_bytes(), changed)
        self.assertEqual((other/"efi").read_bytes(), efi_vars())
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


class SnapshotFallbackTests(unittest.TestCase):
    DEB = "pool/main/s/sudo/sudo_1.9.17p2-1ubuntu3.3_amd64.deb"

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.locks = Path(work.name)/"amd64"
        self.locks.mkdir()
        self.cache = Path(work.name)/"cache"
        self.body = b"locked package bytes"
        self.sha = hashlib.sha256(self.body).hexdigest()
        (self.locks/"apt.json").write_text(json.dumps(
            {"sudo": ["1.9.17p2-1ubuntu3.3", self.DEB, self.sha, str(len(self.body))]}))
        (self.locks/"apt-snapshot.json").write_text(json.dumps({"snapshot": "20261228T205536Z"}))
        self.live = "https://archive.ubuntu.com/ubuntu/"+self.DEB
        self.dated = "https://snapshot.ubuntu.com/ubuntu/20261228T205536Z/"+self.DEB

    def run_acquire(self, responses):
        tried = []

        def transfer(command, stop):
            url = command[-1]
            tried.append(url)
            result = responses[url]
            if isinstance(result, int):
                raise sp.CalledProcessError(result, command)
            Path(command[command.index("-o")+1]).write_bytes(result)
        with patch.object(acquire, "transfer", transfer), patch("builtins.print"):
            acquire.acquire(self.locks, self.cache, packages_only=True)
        return tried

    def test_missing_live_pin_comes_from_dated_snapshot(self):
        tried = self.run_acquire({self.live: 22, self.dated: self.body})
        self.assertEqual(tried, [self.live, self.dated])
        self.assertEqual((self.cache/self.sha).read_bytes(), self.body)

    def test_live_pool_is_preferred(self):
        self.assertEqual(self.run_acquire({self.live: self.body}), [self.live])

    def test_snapshot_bytes_are_still_checked(self):
        with self.assertRaisesRegex(ValueError, "ARTIFACT-DIGEST"):
            self.run_acquire({self.live: 22, self.dated: b"replaced bytes"})
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_network_failure_names_url_without_fallback(self):
        with self.assertRaises(acquire.FetchError) as caught:
            self.run_acquire({self.live: 6})
        self.assertEqual(caught.exception.urls, [self.live])
        self.assertIn(self.live, str(caught.exception))

    def test_both_sources_missing_names_both_urls(self):
        with self.assertRaises(acquire.FetchError) as caught:
            self.run_acquire({self.live: 22, self.dated: 22})
        self.assertEqual(caught.exception.returncode, 22)
        self.assertEqual(caught.exception.urls, [self.live, self.dated])

    def test_rejects_malformed_snapshot_id(self):
        (self.locks/"apt-snapshot.json").write_text(json.dumps({"snapshot": "latest/../x"}))
        with self.assertRaisesRegex(ValueError, "SNAPSHOT-ID"):
            self.run_acquire({})

    def test_shipped_lock_records_a_snapshot(self):
        for arch in ("amd64", "arm64"):
            self.assertTrue(acquire.snapshot(acquire.ROOT/"locks"/arch).startswith(acquire.SNAPSHOT[arch]))
            self.assertIn(f"locks/{arch}/apt-snapshot.json", PAYLOAD)


class FailedSetupTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        from orcaos import console
        self.console = console
        patcher = patch.multiple(console, STATE=Path(work.name), LOG=Path(work.name)/"setup-failures.log")
        patcher.start()
        self.addCleanup(patcher.stop)

    def choose(self, answers, wait=5):
        read, write = os.pipe()
        os.write(write, answers.encode())
        os.close(write)
        printed = []
        error = acquire.FetchError(22, ["curl"], ["https://archive.example/a.deb", "https://snapshot.example/a.deb"])
        with os.fdopen(read) as stream, patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))):
            result = self.console.recover("downloading locked packages and tools",
                                          "Locked download failed, curl exit 22", error, stream, wait)
        return result, "\n".join(printed)

    def test_retry_after_showing_details(self):
        retry, text = self.choose("d\nr\n")
        self.assertTrue(retry)
        self.assertIn("Tried: https://snapshot.example/a.deb", text)
        self.assertIn("while downloading locked packages and tools", self.console.LOG.read_text())
        self.assertEqual(self.console.LOG.stat().st_mode & 0o777, 0o600)

    def test_power_off_on_request_silence_or_closed_console(self):
        self.assertFalse(self.choose("x\np\n")[0])
        self.assertFalse(self.choose("")[0])
        self.assertFalse(self.choose("r\n", wait=0)[0])

    def test_download_failure_names_step_and_urls(self):
        from . import firstboot
        urls = ["https://archive.ubuntu.com/ubuntu/pool/x.deb", "https://snapshot.ubuntu.com/ubuntu/1/pool/x.deb"]

        def fail(*args, **kwargs):
            raise acquire.FetchError(22, ["curl"], urls)
        with patch.multiple(firstboot, wait_dhcp=lambda: True, checks=lambda user: {"dhcp": "ok"}, acquire=fail,
                            required=lambda plan: {}):
            with self.assertRaisesRegex(ValueError, "curl exit 22 for .*archive.*snapshot") as caught:
                firstboot.download("orca", Path("/nonexistent"), {"vendor": {}})
        self.assertEqual(firstboot.STEP, "downloading locked packages and tools")
        self.assertEqual(caught.exception.__cause__.urls, urls)


class GuestSizeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.guest = Path(work.name)

    def choose(self, mark, *args):
        with patch.object(launch, "marked_size", return_value=mark) as probe:
            return launch.choose_size(self.guest, Path("/base.qcow2"), *args), probe.call_count

    def test_minimal_image_starts_minimal_and_is_saved(self):
        profile = {"preset": "minimal", "modules": ["desktop"]}
        self.assertEqual(launch.size_mark(profile), "orcaos-size-minimal-12288")
        self.assertEqual(self.choose(("minimal", 12288)), (("minimal", 12288), 1))
        # Later boots reuse the saved size without probing the image.
        self.assertEqual(self.choose(None), (("minimal", 12288), 0))

    def test_explicit_size_wins_and_is_saved(self):
        self.choose(("minimal", 8192))
        self.assertEqual(self.choose(None, "developer")[0], ("developer", 16384))
        self.assertEqual(self.choose(None)[0], ("developer", 16384))
        self.assertEqual(self.choose(None, "developer", 20480)[0], ("developer", 20480))
        self.assertEqual(self.choose(None)[0], ("developer", 20480))

    def test_unmarked_image_defaults_to_developer_without_saving(self):
        self.assertEqual(self.choose(None)[0], ("developer", 16384))
        self.assertFalse((self.guest/"size.json").exists())

    def test_rejects_memory_below_size(self):
        with self.assertRaisesRegex(ValueError, "between 16384"):
            self.choose(None, "developer", 8192)

    def test_conflicting_marks(self):
        names = [{"name": "orcaos-size-minimal-8192"}, {"name": "orcaos-size-developer-16384"}]
        result = sp.CompletedProcess([], 0, stdout=json.dumps({"snapshots": names}))
        with patch.object(launch.sp, "run", return_value=result):
            with self.assertRaisesRegex(ValueError, "conflicting"):
                launch.marked_size(Path("/base.qcow2"))
        result.stdout = json.dumps({"snapshots": names[:1]})
        with patch.object(launch.sp, "run", return_value=result):
            self.assertEqual(launch.marked_size(Path("/base.qcow2")), ("minimal", 8192))


FAKE_QEMU = r"""
import json, socket, sys, time
path, mode = sys.argv[1], sys.argv[2]
if mode == "noqmp":
    open(path + ".ready", "w").close()
    time.sleep(60)
server = socket.socket(socket.AF_UNIX)
server.bind(path)
server.listen(1)
open(path + ".ready", "w").close()
conn, _ = server.accept()
stream = conn.makefile("rwb")
stream.write(b'{"QMP": {"version": {}}}\n')
stream.flush()
for line in stream:
    command = json.loads(line)
    stream.write(b'{"event": "NOISE"}\n')
    stream.write(json.dumps({"return": {}, "id": command["id"]}).encode() + b"\n")
    stream.flush()
    if command["execute"] == "system_powerdown":
        if mode == "hang":
            time.sleep(60)
        sys.exit(0)
"""


class CleanStopTests(unittest.TestCase):
    def supervise(self, mode, timeout=30):
        import signal
        import sys
        import threading
        import time
        work = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(work.cleanup)
        control = Path(work.name)/"q.sock"
        ready = Path(str(control)+".ready")

        def signal_when_ready():
            for _ in range(200):
                if ready.exists():
                    break
                time.sleep(0.05)
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=signal_when_ready, daemon=True).start()
        started = time.monotonic()
        with patch("builtins.print"):
            code = launch.supervise([sys.executable, "-I", "-c", FAKE_QEMU, str(control), mode], timeout, control)
        return code, time.monotonic()-started

    def test_sigterm_powers_down_the_guest(self):
        code, elapsed = self.supervise("clean")
        self.assertEqual(code, 0)
        self.assertLess(elapsed, 10)

    def test_timeout_stops_qemu(self):
        code, elapsed = self.supervise("hang", timeout=1)
        self.assertEqual(code, 143)
        self.assertLess(elapsed, 15)

    def test_missing_qmp_stops_qemu_at_once(self):
        code, elapsed = self.supervise("noqmp")
        self.assertEqual(code, 143)
        self.assertLess(elapsed, 10)


class DoctorPinTests(unittest.TestCase):
    def check(self, installed):
        from orcaos import doctor
        newer = {("1.9.17p2-1ubuntu3.4", "1.9.17p2-1ubuntu3.3")}

        def fake(command, stdin, **kw):
            if command[0] == "dpkg-query":
                rows = "".join(f"ii \t{name}\t{installed[name]}\n" for name in command[3:])
                return sp.CompletedProcess(command, 0, rows)
            return sp.CompletedProcess(command, 0 if (command[2], command[4]) in newer else 1)
        with patch.object(doctor.sp, "run", fake):
            return doctor.installed_versions({"sudo": "1.9.17p2-1ubuntu3.3", "git": "1:2.51.0-1"})

    def test_security_update_is_healthy_and_reported(self):
        self.assertEqual(self.check({"sudo": "1.9.17p2-1ubuntu3.4", "git": "1:2.51.0-1"}), ["sudo"])
        self.assertEqual(self.check({"sudo": "1.9.17p2-1ubuntu3.3", "git": "1:2.51.0-1"}), [])

    def test_older_package_is_unhealthy(self):
        self.assertIsNone(self.check({"sudo": "1.9.17p2-1ubuntu3.2", "git": "1:2.51.0-1"}))
