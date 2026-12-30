"""Finding 16: guest waits stretch under software emulation and stay short with KVM."""
import subprocess as sp
import unittest
from unittest import mock

from orcaos import common, guest, network
from vm import firstboot


class Clock:
    """A monotonic clock that advances only when the code sleeps."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Emulation(unittest.TestCase):
    def test_detection_and_scaling(self):
        for virt, expected in (("qemu", True), ("kvm", False)):
            with mock.patch.object(common, "run", lambda *a, **k: virt):
                self.assertIs(common.emulated(), expected)
                self.assertEqual(common.scaled(60), 180 if expected else 60)
                self.assertEqual(common.scaled(60, 5), 300 if expected else 60)

    def test_unknown_virtualization_counts_as_fast(self):
        def fail(*a, **k):
            raise sp.CalledProcessError(1, "systemd-detect-virt")
        with mock.patch.object(common, "run", fail):
            self.assertFalse(common.emulated())


class Waits(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.slow = False
        scaled = lambda seconds, factor=3: seconds*factor if self.slow else seconds  # noqa: E731
        for module in (network, firstboot):
            patcher = mock.patch.multiple(module, time=self.clock, scaled=scaled)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(network, "emulated", lambda: self.slow)
        patcher.start()
        self.addCleanup(patcher.stop)

    def dhcp_wait(self):
        start = self.clock.now
        with mock.patch.object(network, "dhcp_ready", lambda: False):
            self.assertFalse(network.wait_dhcp())
        return self.clock.now-start

    def test_dhcp_wait(self):
        self.assertLess(self.dhcp_wait(), 65)
        self.slow = True
        waited = self.dhcp_wait()
        self.assertGreaterEqual(waited, 180)
        self.assertLess(waited, 185)

    def test_connectivity_wait_in_first_boot(self):
        def run(slow):
            self.slow = slow
            start = self.clock.now
            with mock.patch.multiple(firstboot, required=lambda plan: {}, wait_dhcp=lambda: True,
                                     checks=lambda user: {"dhcp": "ok", "https": "unavailable"}), \
                    self.assertRaisesRegex(ValueError, "INTERNET UNAVAILABLE https"):
                firstboot.download("orca", None, {"vendor": {}})
            return self.clock.now-start
        self.assertLess(run(False), 65)
        self.assertGreaterEqual(run(True), 180)

    def test_probe_timeouts(self):
        seen = []

        def as_user(user, *args, timeout, **kw):
            seen.append((args[args.index("--connect-timeout")+1], args[args.index("--max-time")+1], timeout))
            raise sp.CalledProcessError(6, "curl")
        with mock.patch.multiple(network, dhcp_ready=lambda: True, as_user=as_user,
                                 run=mock.Mock(side_effect=sp.CalledProcessError(3, "systemctl"))):
            network.checks("orca")
            self.slow = True
            network.checks("orca")
        self.assertEqual(seen[0], ("6", "12", 16))
        self.assertEqual(seen[-1], ("18", "36", 48))

    def test_ready_retries_until_its_deadline(self):
        calls = []

        def checks(user):
            calls.append(self.clock.now)
            return {"dhcp": "ok", "dns": "ok" if len(calls) > 4 else "unavailable"}
        with mock.patch.multiple(network, wait_dhcp=lambda: True, checks=checks, announce=lambda user: None,
                                 run=lambda *a, **k: "active"), mock.patch("builtins.print") as printed:
            network.ready("orca")
        self.assertEqual(len(calls), 5)
        printed.assert_called_with("ORCAOS READY", flush=True)


class ServerHealth(unittest.TestCase):
    def test_cold_start_allowance(self):
        rows = "ActiveState=active\nNRestarts=0\nActiveEnterTimestampMonotonic={}"
        with mock.patch.object(guest.time, "monotonic", lambda: 1000.0):
            for slow, allowance in ((False, 120), (True, 360)):
                with mock.patch.object(guest, "manager", lambda *a, **k: rows.format(900_000_000)):
                    self.assertEqual(guest.startup_deadline("orca", 30, slow), 900+allowance)


if __name__ == "__main__":
    unittest.main()
