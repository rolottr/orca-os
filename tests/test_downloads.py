"""bin/orcaos-start --download: release names, SHA256SUMS, Docker and QCOW2 launches."""
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from vm import downloads
from tests.support import FakeDocker, docker_archive, host_key, load_script, without_release_key

REV = "0123456789ab" + "c" * 28


class Names(unittest.TestCase):
    def test_release_names(self):
        cases = {
            "orcaos-0123456789ab-amd64.docker.tar.gz": ("docker", "developer", "linux/amd64", "orcaos:0123456789ab-amd64"),
            "orcaos-0123456789ab-amd64-minimal.docker.tar.gz": ("docker", "minimal", "linux/amd64",
                                                                "orcaos:0123456789ab-amd64-minimal"),
            "orcaos-0123456789ab-amd64.runner-arm64.docker.tar.gz": ("docker", "developer", "linux/arm64",
                                                                     "orcaos:0123456789ab-amd64-runner-arm64"),
            "orcaos-0123456789ab-amd64-minimal.runner-arm64.docker.tar.gz": (
                "docker", "minimal", "linux/arm64", "orcaos:0123456789ab-amd64-minimal-runner-arm64"),
            "orcaos-0123456789ab-arm64.docker.tar.gz": ("docker", "developer", "linux/arm64",
                                                        "orcaos:0123456789ab-arm64"),
            "orcaos-0123456789ab-arm64-minimal.docker.tar.gz": ("docker", "minimal", "linux/arm64",
                                                                "orcaos:0123456789ab-arm64-minimal"),
        }
        for name, (fmt, preset, platform, tag) in cases.items():
            info = downloads.describe(Path("/x")/name)
            self.assertEqual((info["format"], info["preset"], info["platform"], info["tag"]),
                             (fmt, preset, platform, tag))
        qcow2 = downloads.describe(Path("orcaos-0123456789ab-amd64-minimal.qcow2"))
        self.assertEqual((qcow2["format"], qcow2["preset"], qcow2["arch"]), ("qcow2", "minimal", "amd64"))
        self.assertNotIn("tag", qcow2)
        arm_qcow2 = downloads.describe(Path("orcaos-0123456789ab-arm64.qcow2"))
        self.assertEqual((arm_qcow2["format"], arm_qcow2["preset"], arm_qcow2["arch"]), ("qcow2", "developer", "arm64"))
        for bad in ("orcaos-0123456789ab-amd64.iso", "renamed.qcow2", "orcaos-XYZ-amd64.qcow2",
                    "orcaos-0123456789ab-arm64.runner-arm64.docker.tar.gz"):
            with self.assertRaisesRegex(ValueError, "original release file name"):
                downloads.describe(Path(bad))

    def test_kit_and_download_must_share_a_release(self):
        info = downloads.describe(Path("orcaos-0123456789ab-amd64.qcow2"))
        downloads.same_release(info, REV)
        with self.assertRaisesRegex(ValueError, "same release"):
            downloads.same_release(info, "f" * 40)

    def test_kit_revision_prefers_revision_file(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder)/"REVISION").write_text(REV+"\n")
            self.assertEqual(downloads.kit_revision(Path(folder)), REV)


class Sums(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.file = self.root/"orcaos-0123456789ab-amd64.qcow2"
        self.file.write_bytes(b"disk")
        digest = hashlib.sha256(b"disk").hexdigest()
        (self.root/"SHA256SUMS").write_text(f"{'0' * 64}  other.qcow2\n{digest}  {self.file.name}\n")
        self.digest = digest
        without_release_key(self, self.root)

    def test_good_file_and_private_copy(self):
        self.assertEqual(downloads.verify(self.file), self.digest)
        copy = self.root/"copy"
        self.assertEqual(downloads.verify(self.file, dest=copy), self.digest)
        self.assertEqual(copy.read_bytes(), b"disk")

    def test_damaged_file_is_refused_and_copy_removed(self):
        self.file.write_bytes(b"damaged")
        copy = self.root/"copy"
        with self.assertRaisesRegex(ValueError, "does not match SHA256SUMS"):
            downloads.verify(self.file, dest=copy)
        self.assertFalse(copy.exists())

    def test_missing_entry_or_file(self):
        (self.root/"SHA256SUMS").write_text("0" * 64 + "  other\n")
        with self.assertRaisesRegex(ValueError, "has no entry for"):
            downloads.verify(self.file)
        (self.root/"SHA256SUMS").unlink()
        with self.assertRaisesRegex(ValueError, "Download SHA256SUMS"):
            downloads.verify(self.file)
        with self.assertRaisesRegex(ValueError, "Cannot find"):
            downloads.verify(self.root/"absent.qcow2")

    def test_links_are_refused(self):
        link = self.root/"orcaos-0123456789ab-amd64-minimal.qcow2"
        link.symlink_to(self.file)
        with self.assertRaisesRegex(ValueError, "not a link"):
            downloads.verify(link)


class DockerDownload(unittest.TestCase):
    """The real bin/orcaos-start flow against a scripted Docker CLI."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        os.chmod(self.root, 0o700)
        self.starter = load_script("orcaos-start")
        self.archive = self.root/"orcaos-0123456789ab-amd64-minimal.docker.tar.gz"
        data, self.image, _ = docker_archive("minimal", downloads.describe(self.archive)["tag"])
        self.archive.write_bytes(data)
        (self.root/"SHA256SUMS").write_text(hashlib.sha256(data).hexdigest()+"  "+self.archive.name+"\n")
        without_release_key(self, self.root)
        self.key = host_key(self.root)
        self.docker = FakeDocker(self.root, host_key=self.key, archive_tag="orcaos:0123456789ab-amd64-minimal")
        self.state = self.root/".orcaos-minimal"
        self.state.mkdir(mode=0o700)
        self.shells = []
        patcher = patch.object(self.starter, "shell", lambda docker, name, state: self.shells.append(name) or 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        rev = patch.object(downloads, "kit_revision", return_value=REV)
        rev.start()
        self.addCleanup(rev.stop)

    def start(self, fresh, download=True):
        info = downloads.describe(self.archive)
        request = dict(path=self.archive, info=info, sums=None) if download else None
        lock = os.open(self.state, os.O_DIRECTORY)
        self.addCleanup(os.close, lock)
        self.starter.start(self.docker.command, "linux/amd64", self.state, "minimal", None, None, None,
                           fresh, lock, request)

    def test_fresh_start_then_restart_from_receipts(self):
        self.start(True)
        saved = json.loads((self.state/"guest.json").read_text())
        self.assertEqual(saved["download"]["preset"], "minimal")
        self.assertEqual(saved["download"]["sha256"], hashlib.sha256(self.archive.read_bytes()).hexdigest())
        self.assertEqual(saved["image"], self.image)
        self.assertFalse((self.state/"initializing.json").exists())
        self.assertTrue((self.state/"known").read_text().endswith(self.key+"\n"))
        run, = self.docker.data()["runs"]
        self.assertEqual(run[-5:], [self.image, "--size", "minimal", "--memory", "8192"])
        self.assertIn("--memory=10g", run)
        self.assertIn("--cpus=2", run)
        self.assertEqual(len(self.shells), 1)
        # A restart needs neither the archive nor a Git checkout.
        self.archive.unlink()
        self.start(False, download=False)
        self.assertEqual(len(self.docker.data()["runs"]), 2)
        loads = [c for c in self.docker.data()["calls"] if c[0] == "load"]
        self.assertEqual(len(loads), 1)

    def test_wrong_engine_platform_is_explained(self):
        info = downloads.describe(self.archive)
        with self.assertRaisesRegex(ValueError, "runner-arm64"):
            downloads.load(self.docker.command, self.archive, info, "linux/arm64")


FAKE_LAUNCHER = textwrap.dedent('''
    import signal, sys, time
    from pathlib import Path
    args = sys.argv[1:]
    state = Path(args[args.index("--state") + 1])
    guest = state/"guest"
    guest.mkdir(parents=True, exist_ok=True)
    (guest/"uuid").write_text("4c0f3a54-6d3e-4b1e-9c55-1f0d8b0c2a11")
    (state/"args.json").write_text(" ".join(args))
    def stop(signum, frame):
        (state/"stopped").write_text("clean")
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
    print("OrcaOS starting the minimal size", flush=True)
    print("ORCAOS READY", flush=True)
    print("ORCAOS SSH orca " + Path(args[-1]).read_text().strip(), flush=True)
    time.sleep(30)
''')


class DirectQcow2(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.state = self.root/".orcaos-minimal"
        self.state.mkdir(mode=0o700)
        self.disk = self.root/"orcaos-0123456789ab-amd64-minimal.qcow2"
        self.disk.write_bytes(b"qcow2")
        (self.root/"SHA256SUMS").write_text(hashlib.sha256(b"qcow2").hexdigest()+"  "+self.disk.name+"\n")
        without_release_key(self, self.root)
        self.launcher = self.root/"launch.py"
        self.launcher.write_text(FAKE_LAUNCHER)
        self.keyfile = self.root/"key"
        self.keyfile.write_text(host_key(self.root))
        for name, value in (("kit_revision", REV), ("host_ready", None), ("check_host", None)):
            patcher = patch.object(downloads, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_direct(self, shell):
        info = downloads.describe(self.disk)
        downloads.prepare_direct(self.state, self.disk, info)
        base = self.state/"base.qcow2"
        self.assertEqual(base.read_bytes(), b"qcow2")
        self.assertEqual(base.stat().st_mode & 0o777, 0o400)
        real = downloads.sp.Popen

        def popen(command, **kwargs):
            self.assertIn("--local-identity", command)
            self.assertFalse({"ORCAOS_GUEST", "ORCAOS_PUBLIC_KEY"} & kwargs["env"].keys())
            # Hand the fake launcher the host key file as its last argument.
            return real([*command, str(self.keyfile)], **kwargs)
        with patch.object(downloads, "direct_shell", shell), patch.object(downloads.sp, "Popen", popen):
            return downloads.run_direct(self.state, launcher=self.launcher)

    def test_ctrl_c_after_the_shell_powers_the_guest_down(self):
        def shell(state, port):
            raise KeyboardInterrupt
        with self.assertRaisesRegex(SystemExit, "shut down"):
            self.run_direct(shell)
        self.assertEqual((self.state/"qemu/stopped").read_text(), "clean")
        args = (self.state/"qemu/args.json").read_text().split()
        self.assertEqual(args[args.index("--size")+1], "minimal")
        self.assertEqual(args[args.index("--memory")+1], "8192")
        known = (self.state/"qemu/guest/known").read_text()
        self.assertTrue(known.startswith("orcaos-4c0f3a54-6d3e-4b1e-9c55-1f0d8b0c2a11 ssh-ed25519 "))
        self.assertFalse((self.state/"session.json").exists())
        self.assertEqual(json.loads((self.state/"guest.json").read_text())["download"]["format"], "qcow2")



class Acceleration(unittest.TestCase):
    """Finding 11: KVM when usable, otherwise a clear emulation notice."""

    def test_choice(self):
        from vm.launch import choose_accel
        self.assertEqual(choose_accel("auto", True), "kvm")
        self.assertEqual(choose_accel("auto", False), "tcg")
        self.assertEqual(choose_accel("tcg", True), "tcg")
        self.assertEqual(choose_accel("kvm", True), "kvm")
        with self.assertRaisesRegex(ValueError, "/dev/kvm"):
            choose_accel("kvm", False)

    def test_missing_device_or_other_architecture_is_not_usable(self):
        from vm import launch
        self.assertFalse(launch.kvm_usable("/nonexistent/kvm"))
        with patch.object(launch.platform, "machine", return_value="arm64"):
            self.assertFalse(launch.kvm_usable("/dev/null"))
        with patch.object(launch.platform, "machine", return_value="x86_64"):
            # /dev/null opens but is not KVM, so the API version ioctl fails.
            self.assertFalse(launch.kvm_usable("/dev/null"))

    def test_docker_kvm_probe_is_skipped_off_linux_amd64(self):
        starter = load_script("orcaos-start")
        with patch.object(starter.sp, "run") as run:
            self.assertEqual(starter.kvm_options(["docker"], "linux/arm64", "img", Path("/tmp")), [])
            run.assert_not_called()

    def test_docker_kvm_probe_on_an_x86_64_linux_host(self):
        """The branch that runs on an x86-64 Linux host with /dev/kvm, checked on any host."""
        starter = load_script("orcaos-start")
        real_exists, real_stat = os.path.exists, os.stat
        device = os.stat_result((0o20666, 0, 0, 1, 0, 108, 0, 0, 0, 0))
        options = ["--device=/dev/kvm", "--group-add=108"]
        with tempfile.TemporaryDirectory() as state:
            for code, out, expected in ((0, "12\n", options), (1, "", []), (0, "0\n", [])):
                with self.subTest(code=code, out=out), \
                        patch.object(starter.sys, "platform", "linux"), \
                        patch.object(starter.os.path, "exists", lambda p: p == "/dev/kvm" or real_exists(p)), \
                        patch.object(starter.os, "stat",
                                     lambda p, *a, **k: device if p == "/dev/kvm" else real_stat(p, *a, **k)), \
                        patch.object(starter.sp, "run",
                                     return_value=starter.sp.CompletedProcess([], code, out, "")) as run:
                    self.assertEqual(starter.kvm_options(["docker"], "linux/amd64", "img", Path(state)), expected)
                    probe, = run.call_args.args
                    self.assertEqual(probe[:2], ["docker", "--config"])
                    for flag in ("--pull=never", "--network=none", "--cap-drop=ALL", "--read-only", *options,
                                 "--entrypoint=/usr/bin/python3"):
                        self.assertIn(flag, probe)
                    self.assertEqual(probe[-4:], ["img", "-I", "-c", starter.KVM_PROBE])
            # The probe's private Docker config folder is gone.
            self.assertEqual(os.listdir(state), [])

    def test_arm64_host_ready_and_kvm_probe(self):
        starter = load_script("orcaos-start")
        # Non-Linux refuses arm64 QCOW2 with a clear message pointing at Docker or setup-by-hand.
        with patch.object(downloads.sys, "platform", "darwin"):
            with self.assertRaisesRegex(ValueError, "setup-by-hand.md"):
                downloads.host_ready("arm64")
        # Linux x86_64 refuses arm64 QCOW2; Linux aarch64 refuses amd64 QCOW2.
        with patch.object(downloads.sys, "platform", "linux"):
            with patch.object(downloads.host_platform, "machine", return_value="x86_64"):
                with self.assertRaisesRegex(ValueError, "needs an ARM64 Linux host"):
                    downloads.host_ready("arm64")
            with patch.object(downloads.host_platform, "machine", return_value="aarch64"):
                with self.assertRaisesRegex(ValueError, "needs an x86-64 Linux host"):
                    downloads.host_ready("amd64")
                with patch.object(downloads.shutil, "which", return_value=None):
                    with self.assertRaisesRegex(ValueError, "qemu-efi-aarch64"):
                        downloads.host_ready("arm64")
        # Docker KVM probe runs for arm64 guest on a Linux arm64 host, and is skipped on macOS.
        real_exists, real_stat = os.path.exists, os.stat
        device = os.stat_result((0o20666, 0, 0, 1, 0, 108, 0, 0, 0, 0))
        with tempfile.TemporaryDirectory() as state:
            with patch.object(starter.sys, "platform", "darwin"), patch.object(starter.sp, "run") as run:
                self.assertEqual(starter.kvm_options(["docker"], "linux/arm64", "img", Path(state), "arm64"), [])
                run.assert_not_called()
            with patch.object(starter.sys, "platform", "linux"), \
                    patch.object(starter.os.path, "exists", lambda p: p == "/dev/kvm" or real_exists(p)), \
                    patch.object(starter.os, "stat",
                                 lambda p, *a, **k: device if p == "/dev/kvm" else real_stat(p, *a, **k)), \
                    patch.object(starter.sp, "run",
                                 return_value=starter.sp.CompletedProcess([], 0, "12\n", "")):
                self.assertEqual(starter.kvm_options(["docker"], "linux/arm64", "img", Path(state), "arm64"),
                                 ["--device=/dev/kvm", "--group-add=108"])


if __name__ == "__main__":
    unittest.main()
