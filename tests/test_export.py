"""The kit archive is the same bytes for the same commit (finding 20)."""
import gzip
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tarfile
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
GIT=["git","-c","user.name=t","-c","user.email=t@example.invalid","-c","commit.gpgsign=false"]


@unittest.skipUnless(shutil.which("git"), "export tests need git to create a checkout")
class Export(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name).resolve()
        repo=self.repo=self.base/"repo"
        (repo/"tools").mkdir(parents=True)
        (repo/"bin").mkdir()
        shutil.copy2(ROOT/"tools"/"export",repo/"tools"/"export")
        (repo/"README.md").write_text("OrcaOS\n")
        (repo/"bin"/"orcaos-start").write_text("#!/bin/sh\n")
        (repo/"bin"/"orcaos-start").chmod(0o755)
        (repo/"private.txt").write_text("not in the allowlist\n")
        sp.run(GIT[:1]+["init","-q"],cwd=repo,check=True)
        sp.run(GIT+["add","-A"],cwd=repo,check=True)
        sp.run(GIT+["commit","-qm","x"],cwd=repo,check=True)

    def export(self,folder,name="kit.tar.gz",umask=0o022):
        out=self.base/folder
        out.mkdir(mode=0o700)
        dest=out/name
        old=os.umask(umask)
        try:
            sp.run([sys.executable,"-B",str(self.repo/"tools"/"export"),str(dest)],
                   cwd=self.base,check=True,stdout=sp.DEVNULL)
        finally:
            os.umask(old)
        return dest

    def test_same_commit_same_bytes(self):
        one=self.export("one")
        for path in self.repo.rglob("*"):
            if ".git" not in path.parts:
                os.utime(path,(1e9,1e9))
        two=self.export("two",name="other-name.tar.gz",umask=0o002)
        self.assertEqual(one.read_bytes(),two.read_bytes())
        with gzip.open(one) as raw:
            raw.read(1)
            self.assertEqual(raw.mtime,0)
        with tarfile.open(one) as archive:
            names=archive.getnames()
            self.assertEqual(names,["README.md","bin/orcaos-start","tools/export","REVISION"])
            for member in archive.getmembers():
                self.assertEqual((member.mtime,member.uid,member.gid,member.uname,member.gname),(0,0,0,"",""))
            self.assertEqual(archive.getmember("bin/orcaos-start").mode,0o755)
            self.assertEqual(archive.getmember("README.md").mode,0o644)
            head=sp.check_output(["git","rev-parse","HEAD"],cwd=self.repo)
            self.assertEqual(archive.extractfile("REVISION").read(),head)

    def test_refuses_shared_folder(self):
        out=self.base/"shared"
        out.mkdir(mode=0o755)
        out.chmod(0o755)
        run=sp.run([sys.executable,"-B",str(self.repo/"tools"/"export"),str(out/"k.tar.gz")],
                   cwd=self.base,capture_output=True,text=True)
        self.assertNotEqual(run.returncode,0)
        self.assertFalse((out/"k.tar.gz").exists())


if __name__=="__main__":
    unittest.main()
