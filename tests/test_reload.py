"""bin/orcaos-start brings back a VM's Docker image after a prune (review finding 11).

Through the real parser and main(): a download VM whose kit has since moved
to a newer release, and a VM from a local preinstalled image.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from vm import downloads, prebuilt
from vm.keys import create_identity
from tests.support import ROOT, Starter, docker_archive

REV12 = downloads.kit_revision()[:12]
NEWER_KIT = "import vm.downloads\nvm.downloads.kit_revision = lambda root=None: 'f' * 40\n"


def prune(data):
    data["images"].clear()


class DownloadReload(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        name = f"orcaos-{REV12}-amd64-minimal.docker.tar.gz"
        self.starter = Starter(self.root, archive_tag=downloads.describe(Path(name))["tag"])
        folder = self.root/"release"
        folder.mkdir()
        self.file = folder/name
        self.file.write_bytes(docker_archive(name, downloads.describe(self.file)["tag"])[0])
        (folder/"SHA256SUMS").write_text(hashlib.sha256(self.file.read_bytes()).hexdigest()+"  "+name+"\n")
        code, out = self.starter.run("--download", str(self.file))
        self.assertEqual(code, 0, out)

    def loads(self):
        return len([call for call in self.starter.docker.data()["calls"] if call[0] == "load"])

    def test_an_older_download_reloads_with_a_newer_kit(self):
        self.starter.docker.edit(prune)
        # The release's SHA256SUMS is gone too: the VM's own receipt is the reference.
        (self.file.parent/"SHA256SUMS").unlink()
        code, out = self.starter.run("--download", str(self.file), prelude=NEWER_KIT)
        self.assertEqual(code, 0, out)
        self.assertIn("Reloading the image", out)
        self.assertIn("against the file this VM was created from", out)
        self.assertEqual(self.loads(), 2)
        self.assertEqual(len(self.starter.docker.data()["runs"]), 2)

    def test_a_changed_file_or_no_file_is_refused(self):
        self.starter.docker.edit(prune)
        code, out = self.starter.run("--profile", "minimal", prelude=NEWER_KIT)
        self.assertNotEqual(code, 0)
        self.assertIn(f"Repeat the command with --download {self.file.name}", out)
        self.file.write_bytes(docker_archive("other")[0])
        code, out = self.starter.run("--download", str(self.file), prelude=NEWER_KIT)
        self.assertNotEqual(code, 0)
        self.assertIn("does not match the file this VM was created from", out)
        self.assertEqual(self.loads(), 1)

    def test_a_new_vm_still_needs_the_kit_release(self):
        code, out = self.starter.run("--download", str(self.file), "--name", "second", prelude=NEWER_KIT)
        self.assertNotEqual(code, 0)
        self.assertIn("Use the installer kit from the same release as the download", out)


class PrebuiltReload(unittest.TestCase):
    """A VM from bin/orcaos-build whose image was pruned, with its image folder kept."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.starter = Starter(self.root, archive_tag="orcaos-runtime:test")
        home = self.starter.home
        profile = json.loads((ROOT/"profiles/minimal.json").read_text())
        build = dict(schema=1, revision="a" * 40, platform="linux/amd64", arch="amd64",
                     profile=profile, lock="0" * 64, cloud="1" * 64)
        archive, self.image, _ = docker_archive("prebuilt")
        files = {"base.qcow2": b"disk", "runtime.tar": archive, "packages.tsv": b"tools\n"}
        digests = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        self.record = dict(build=build, image=self.image, tool="sha256:"+"c" * 64, sha256=digests)
        images = home/".orcaos-images"
        images.mkdir(mode=0o700)
        self.folder = images/(build["revision"][:12]+"-minimal-"+prebuilt.identifier(build)[:16])
        self.folder.mkdir(mode=0o700)
        for name, data in files.items():
            (self.folder/name).write_bytes(data)
        (self.folder/"build.json").write_text(json.dumps(self.record))
        (self.folder/"SHA256SUMS").write_text(prebuilt.checksums(self.folder, digests))
        for path in self.folder.iterdir():
            os.chmod(path, 0o600)
        state = home/".orcaos-minimal"
        state.mkdir(mode=0o700)
        public = create_identity(state)
        self.machine = "6f1c2f9e-3c0e-4a55-9a7e-0e6f0f6f0f6f"
        self.name = "orcaos-"+self.machine
        (state/"guest.json").write_text(json.dumps(dict(machine=self.machine, image=self.image,
                                                         platform="linux/amd64", public=public,
                                                         prebuilt=self.record)))
        os.chmod(state/"guest.json", 0o600)

        def engine(data):
            data["labels"] = {self.image: prebuilt.labels(build, digests["base.qcow2"])}
            data["volumes"][self.name] = {"Name": self.name, "Driver": "local", "Options": None,
                                          "Labels": {"org.orcaos.minimal.uid": str(os.getuid()),
                                                     "org.orcaos.image": self.image}}
        self.starter.docker.edit(engine)

    def test_new_download_does_not_reopen_an_older_local_build(self):
        code, out = self.starter.run("--download", "orcaos-bbbbbbbbbbbb-amd64-minimal.docker.tar.gz")
        self.assertNotEqual(code, 0)
        self.assertIn("without --download (bin/orcaos-start --profile minimal)", out)
        self.assertIn("--name NEW-NAME", out)
        self.assertEqual(self.starter.docker.data()["runs"], [])

    def test_a_pruned_image_reloads_from_its_folder_then_is_checked(self):
        code, out = self.starter.run("--profile", "minimal")
        self.assertEqual(code, 0, out)
        self.assertIn("Reloading the image", out)
        data = self.starter.docker.data()
        self.assertEqual(data["images"][self.name], self.image)
        run, = data["runs"]
        self.assertEqual(run[-4:], ["--size", "minimal", "--memory", "8192"])

    def test_a_folder_with_another_build_is_refused(self):
        other = dict(self.record, tool="sha256:"+"d" * 64)
        os.chmod(self.folder/"build.json", 0o600)
        (self.folder/"build.json").write_text(json.dumps(other))
        (self.folder/"SHA256SUMS").write_text(prebuilt.checksums(self.folder, other["sha256"]))
        code, out = self.starter.run("--profile", "minimal")
        self.assertNotEqual(code, 0)
        self.assertIn("holds another build than this VM's", out)
        self.assertEqual(self.starter.docker.data()["runs"], [])

    def test_an_image_without_the_build_labels_is_refused_after_reload(self):
        self.starter.docker.edit(lambda data: data.__setitem__("labels", {}))
        code, out = self.starter.run("--profile", "minimal")
        self.assertNotEqual(code, 0)
        self.assertIn("does not match the preinstalled disk and source", out)


if __name__ == "__main__":
    unittest.main()
