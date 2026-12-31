"""bin/orcaos-start through its real parser and main() for every published download name.

Only programs outside the kit are faked: docker, ssh and, for QCOW2, the
host's QEMU (the Linux check and vm/launch.py). Review finding 1.
"""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from vm import downloads
from tests.support import Starter, docker_archive

REV12 = downloads.kit_revision()[:12]
NAMES = {
    ("developer", "linux/amd64"): f"orcaos-{REV12}-amd64.docker.tar.gz",
    ("developer", "linux/arm64"): f"orcaos-{REV12}-amd64.runner-arm64.docker.tar.gz",
    ("minimal", "linux/amd64"): f"orcaos-{REV12}-amd64-minimal.docker.tar.gz",
    ("minimal", "linux/arm64"): f"orcaos-{REV12}-amd64-minimal.runner-arm64.docker.tar.gz",
    ("developer", "qcow2"): f"orcaos-{REV12}-amd64.qcow2",
    ("minimal", "qcow2"): f"orcaos-{REV12}-amd64-minimal.qcow2",
    ("developer", "arm64-docker"): f"orcaos-{REV12}-arm64.docker.tar.gz",
    ("minimal", "arm64-docker"): f"orcaos-{REV12}-arm64-minimal.docker.tar.gz",
    ("developer", "arm64-qcow2"): f"orcaos-{REV12}-arm64.qcow2",
    ("minimal", "arm64-qcow2"): f"orcaos-{REV12}-arm64-minimal.qcow2",
}
SIZES = {"developer": ("4", "16384", "--memory=18g"), "minimal": ("2", "8192", "--memory=10g")}


class Downloads(unittest.TestCase):
    def fixture(self, preset, platform):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name).resolve()
        name = NAMES[preset, platform]
        info = downloads.describe(Path(name))
        engine_platform = "linux/arm64" if platform in ("linux/arm64", "arm64-docker", "arm64-qcow2") else "linux/amd64"
        starter = Starter(root, platform=engine_platform, archive_tag=info.get("tag", ""))
        downloads_dir = root/"release"
        downloads_dir.mkdir()
        file = downloads_dir/name
        is_qcow2 = platform.endswith("qcow2")
        file.write_bytes(b"release bytes "+name.encode() if is_qcow2 else docker_archive(name, info["tag"])[0])
        (downloads_dir/"SHA256SUMS").write_text(hashlib.sha256(file.read_bytes()).hexdigest()+"  "+name+"\n")
        return starter, file, info

    def check_docker(self, preset, platform):
        starter, file, info = self.fixture(preset, platform)
        cores, memory, limit = SIZES[preset]
        code, out = starter.run("--download", str(file))
        self.assertEqual(code, 0, out)
        self.assertIn(f"Starting {preset} with {cores} vCPUs", out)
        state = starter.home/(".orcaos-"+preset)
        saved = json.loads((state/"guest.json").read_text())
        self.assertEqual((saved["download"]["file"], saved["download"]["preset"]), (file.name, preset))
        data = starter.docker.data()
        run, = data["runs"]
        self.assertEqual(run[-4:], ["--size", preset, "--memory", memory])
        self.assertIn(f"--cpus={cores}", run)
        self.assertIn(limit, run)
        self.assertIn("--platform", run)
        self.assertEqual(run[run.index("--platform")+1], platform)
        self.assertEqual(len(starter.ssh_log.read_text().splitlines()), 1)
        # Restart: the same command, then the command without the download.
        for args in (("--download", str(file)), ("--profile", preset) if preset == "minimal" else ()):
            code, out = starter.run(*args)
            self.assertEqual(code, 0, out)
        data = starter.docker.data()
        self.assertEqual(len(data["runs"]), 3)
        self.assertEqual(len([c for c in data["calls"] if c[0] == "load"]), 1)

    def check_qcow2(self, preset):
        starter, file, info = self.fixture(preset, "qcow2")
        cores, memory, _ = SIZES[preset]
        code, out = starter.run("--download", str(file), qcow2=True)
        self.assertEqual(code, 0, out)
        self.assertIn(f"Starting {preset} with {cores} vCPUs", out)
        state = starter.home/(".orcaos-"+preset)
        self.assertEqual((state/"base.qcow2").read_bytes(), file.read_bytes())
        launches = (state/"qemu/launches").read_text().splitlines()
        self.assertEqual(len(launches), 1)
        args = launches[0].split()
        self.assertEqual((args[args.index("--size")+1], args[args.index("--memory")+1]), (preset, memory))
        for args in (("--download", str(file)), ("--profile", preset) if preset == "minimal" else ()):
            code, out = starter.run(*args, qcow2=True)
            self.assertEqual(code, 0, out)
        self.assertEqual(len((state/"qemu/launches").read_text().splitlines()), 3)
        self.assertEqual(len(starter.ssh_log.read_text().splitlines()), 3)
        self.assertEqual(starter.docker.data()["calls"], [])

    def test_developer_docker_amd64(self):
        self.check_docker("developer", "linux/amd64")

    def test_developer_docker_arm64_runner(self):
        self.check_docker("developer", "linux/arm64")

    def test_minimal_docker_amd64(self):
        self.check_docker("minimal", "linux/amd64")

    def test_minimal_docker_arm64_runner(self):
        self.check_docker("minimal", "linux/arm64")

    def test_developer_qcow2(self):
        self.check_qcow2("developer")

    def test_minimal_qcow2(self):
        self.check_qcow2("minimal")

    def test_named_vm_and_helpers_can_be_kept_for_inspection(self):
        starter, file, _ = self.fixture("minimal", "linux/amd64")
        code, out = starter.run("--name", "lab", "--download", str(file), "--keep-containers")
        self.assertEqual(code, 0, out)
        data = starter.docker.data()
        self.assertIn("orcaos-vm-lab", data["volumes"])
        runs = [c for c in data["calls"] if c[0] == "run"]
        self.assertFalse(any("--rm" in c for c in runs))
        names = {c[c.index("--name")+1] for c in runs}
        self.assertEqual(names - {"orcaos-vm-lab.kvm"},
                         {"orcaos-vm-lab", "orcaos-vm-lab.memory", "orcaos-vm-lab.init"})

    def test_extra_tag_stops_import_and_a_racing_tag_is_reported(self):
        starter, file, info = self.fixture("minimal", "linux/amd64")
        for extra in ("other:latest", None):
            file.write_bytes(docker_archive(file.name, info["tag"], extra)[0])
            (file.parent/"SHA256SUMS").write_text(hashlib.sha256(file.read_bytes()).hexdigest()+"  "+file.name+"\n")
            old = "sha256:"+"f"*64
            starter.docker.edit(lambda data: data.update(displaced=old))
            code, out = starter.run("--download", str(file))
            if extra:
                self.assertNotEqual(code, 0)
                self.assertIn("Expected only the Docker tag", out)
                self.assertFalse(any(c[0] == "load" for c in starter.docker.data()["calls"]))
            else:
                self.assertEqual(code, 0, out)
                self.assertIn("docker image tag "+old, out)

    def test_small_engine_is_refused_before_reading_the_archive(self):
        starter, file, _ = self.fixture("minimal", "linux/amd64")
        file.unlink()
        for resources in (f"{8 << 30} 8", f"{64 << 30} 1"):
            starter.docker.edit(lambda data: data.update(resources=resources))
            code, out = starter.run("--download", str(file))
            self.assertNotEqual(code, 0)
            self.assertIn("Docker's resource settings", out)

    def test_wrong_engine_is_refused_before_import(self):
        starter, file, _ = self.fixture("minimal", "linux/arm64")
        data = starter.docker.data()
        data["platform"] = "linux/amd64"
        starter.docker.state.write_text(json.dumps(data))
        code, out = starter.run("--download", str(file))
        self.assertNotEqual(code, 0)
        self.assertIn("plain amd64", out)
        self.assertFalse([c for c in starter.docker.data()["calls"] if c[0] == "load"])

    def test_arm64_docker_and_qcow2_downloads_pass_arm64_arch(self):
        for preset in ("developer", "minimal"):
            starter, file, _ = self.fixture(preset, "arm64-docker")
            code, out = starter.run("--download", str(file))
            self.assertEqual(code, 0, out)
            run, = starter.docker.data()["runs"]
            self.assertEqual(run[run.index("--arch")+1], "arm64")
            self.assertEqual(run[run.index("--platform")+1], "linux/arm64")
            starter_q, file_q, _ = self.fixture(preset, "arm64-qcow2")
            code, out = starter_q.run("--download", str(file_q), qcow2=True)
            self.assertEqual(code, 0, out)
            args = (starter_q.home/(".orcaos-"+preset)/"qemu/launches").read_text().splitlines()[0].split()
            self.assertEqual(args[args.index("--arch")+1], "arm64")

    def test_arm64_docker_archive_refused_on_amd64_engine(self):
        starter, file, _ = self.fixture("developer", "arm64-docker")
        data = starter.docker.data()
        data["platform"] = "linux/amd64"
        starter.docker.state.write_text(json.dumps(data))
        code, out = starter.run("--download", str(file))
        self.assertNotEqual(code, 0)
        self.assertIn("linux/arm64", out)
        self.assertFalse([c for c in starter.docker.data()["calls"] if c[0] == "load"])


if __name__ == "__main__":
    unittest.main()
