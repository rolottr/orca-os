"""Adding packages after security updates, with real APT and dpkg (review finding 12).

libc6-dev needs libc6 at exactly its own version. After a security update
moves libc6 past its pin, the pinned libc6-dev no longer installs. These
tests run orcaos.packages against real apt-get and dpkg-query, with a
private dpkg database, private APT state and small real .deb files. The
Ubuntu security index is given as text instead of being downloaded.
Skipped where APT is not installed.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import tempfile
import textwrap
import unittest
from unittest import mock

from orcaos import packages

HAVE_APT = all(shutil.which(tool) for tool in ("apt-get", "dpkg-query", "dpkg-deb")) and \
    os.path.exists("/usr/lib/apt/apt-helper")
PIN, PATCH = "2.43-2ubuntu2.9", "2.43-2ubuntu2.10"


@unittest.skipUnless(HAVE_APT, "needs apt-get, dpkg-query and dpkg-deb")
class PatchedSystem(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.arch = sp.check_output(["dpkg", "--print-architecture"], text=True).strip()
        for name in ("src/locks/"+self.arch, "state", "cache", "admin/info", "admin/updates", "debs",
                     "etc/apt.conf.d", "etc/preferences.d"):
            (self.root/name).mkdir(parents=True)
        (self.root/"admin/status").write_text("")
        config = self.root/"apt.conf"
        # APT reads this file first, then the configuration and preferences named here, so
        # the host's own, such as APT::Get::Assume-Yes on CI runners, never apply.
        config.write_text(textwrap.dedent(f"""\
            Dir::Etc::main "{self.root}/etc/apt.conf";
            Dir::Etc::parts "{self.root}/etc/apt.conf.d";
            Dir::Etc::preferences "{self.root}/etc/preferences";
            Dir::Etc::preferencesparts "{self.root}/etc/preferences.d";
            Dir::State::status "{self.root}/admin/status";
            Dir::Log "{self.root}/state";
            Debug::NoLocking "true";
            APT::Sandbox::User "{os.environ.get('USER') or 'root'}";
            """))
        env = mock.patch.dict(os.environ, {"APT_CONFIG": str(config), "DPKG_ADMINDIR": str(self.root/"admin")})
        env.start()
        self.addCleanup(env.stop)
        # The release lock: glibc's three binaries at the pin, and sudo.
        self.lock, self.index = {}, {}
        for name, version, depends in self.binaries(PIN) + [("sudo", "1.9-1", "libc6 (>= 2.34)")]:
            deb = self.deb(name, version, depends)
            self.lock[name] = [version, f"pool/main/x/{deb.name}", self.digest(deb), str(deb.stat().st_size)]
            self.index[name] = {"Architecture": self.arch, "Depends": depends} if depends else \
                {"Architecture": self.arch}
        locks = self.root/"src/locks"/self.arch
        (locks/"apt.json").write_text(json.dumps(self.lock))
        (locks/"apt-index.json").write_text(json.dumps(self.index))
        self.fetched = []
        for patcher in (mock.patch.multiple(packages, ROOT=self.root/"src", STATE=self.root/"state",
                                            CACHE=self.root/"cache", ARCH=self.arch),
                        mock.patch.object(packages, "security_index", self.security)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.published = self.binaries(PATCH)

    def binaries(self, version):
        return [("libc6", version, ""), ("libc-dev-bin", version, f"libc6 (>> 2.43)"),
                ("libc6-dev", version, f"libc6 (= {version}), libc-dev-bin (= {version})")]

    def deb(self, name, version, depends):
        out = self.root/"debs"/f"{name}_{version}_{self.arch}.deb"
        if out.exists():
            return out
        tree = self.root/"debs"/f"{name}_{version}"
        (tree/"DEBIAN").mkdir(parents=True)
        # dpkg-deb needs 0755 folders. Other tests run tools that set umask 077 in this process.
        for folder in (tree, tree/"DEBIAN"):
            folder.chmod(0o755)
        lines = [f"Package: {name}", f"Version: {version}", f"Architecture: {self.arch}",
                 "Maintainer: test <t@example.invalid>", "Description: test package", "Source: glibc"
                 if name.startswith("libc") else "Source: sudo"]
        if depends:
            lines.append("Depends: "+depends)
        (tree/"DEBIAN/control").write_text("\n".join(lines)+"\n")
        sp.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(tree), str(out)], check=True,
               stdout=sp.DEVNULL)
        return out

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def install(self, name, version, source="glibc", held=False):
        with (self.root/"admin/status").open("a") as status:
            want = "hold" if held else "install"
            status.write(f"Package: {name}\nStatus: {want} ok installed\nVersion: {version}\n"
                         f"Architecture: {self.arch}\nSource: {source}\nMaintainer: t\nDescription: t\n\n")

    def security(self, arch=None):
        """Ubuntu's security index as the stanzas APT would have fetched."""
        self.fetched.append(arch)
        records = []
        for name, version, depends in self.published:
            deb = self.deb(name, version, depends)
            record = {"Package": name, "Version": version, "Architecture": self.arch, "Source": "glibc",
                      "Filename": f"pool/main/g/glibc/{deb.name}", "SHA256": self.digest(deb),
                      "Size": str(deb.stat().st_size), "Description": "test\n more"}
            if depends:
                record["Depends"] = depends
            records.append(record)
        # A newer sudo from another, unpatched source is never taken.
        records.append({"Package": "sudo", "Version": "1.9-1ubuntu0.1", "Architecture": self.arch,
                        "Source": "sudo", "Filename": "pool/main/s/sudo/sudo_1.9-1ubuntu0.1.deb",
                        "SHA256": "1" * 64, "Size": "10"})
        return records

    def cache(self, entries):
        for version, filename, digest, size in entries.values():
            source = self.root/"debs"/Path(filename).name
            shutil.copyfile(source, self.root/"cache"/digest)

    def test_libc6_dev_installs_at_the_patched_version(self):
        self.install("libc6", PATCH)
        plan = {"packages": {"libc6-dev": PIN}, "groups": ["core"]}
        resolved = packages.resolve(plan, arch=self.arch)
        needed = resolved["needed"]
        self.assertEqual({n: e[0] for n, e in needed.items()}, {"libc6-dev": PATCH, "libc-dev-bin": PATCH})
        self.assertTrue(all(e[1].startswith("pool/main/g/glibc/") for e in needed.values()))
        self.cache(needed)
        cmd, args, changes, added = packages.apt_preflight(plan, resolved=resolved)
        self.assertEqual(changes, {"libc6-dev": PATCH, "libc-dev-bin": PATCH})
        self.assertEqual(args, ["install", "libc6-dev="+PATCH])
        self.assertEqual(sorted(added), ["libc-dev-bin", "libc6-dev"])

    def test_without_security_updates_the_pins_are_used_offline(self):
        self.install("libc6", PIN)
        plan = {"packages": {"libc6-dev": PIN}, "groups": ["core"]}
        needed = packages.required(plan, self.arch)
        self.assertEqual({n: e[0] for n, e in needed.items()}, {"libc6-dev": PIN, "libc-dev-bin": PIN})
        self.cache(needed)
        _, _, changes, _ = packages.apt_preflight(plan)
        self.assertEqual(changes, {"libc6-dev": PIN, "libc-dev-bin": PIN})
        self.assertEqual(self.fetched, [])

    def test_no_matching_security_build_changes_nothing(self):
        self.install("libc6", PATCH)
        self.published = [b for b in self.binaries(PATCH) if b[0] != "libc-dev-bin"]
        plan = {"packages": {"libc6-dev": PIN}, "groups": ["core"]}
        with self.assertRaisesRegex(ValueError, "APT-PATCHED-DEPENDENCY"):
            packages.required(plan, self.arch)

    def test_the_pinned_plan_fails_without_alignment(self):
        # The reviewer's reproduction: the pin alone cannot be installed.
        self.install("libc6", PATCH)
        with mock.patch.object(packages, "aligned", return_value={}):
            with self.assertRaisesRegex(ValueError, "APT-PATCHED-DEPENDENCY"):
                packages.required({"packages": {"libc6-dev": PIN}}, self.arch)

    def add(self, plan):
        """What sudo orcaos add does with APT: resolve once, fetch, then the final dry run."""
        resolved = packages.resolve(plan, arch=self.arch)
        self.cache(packages.missing_archives(resolved))
        return packages.apt_preflight(plan, resolved=resolved)

    def test_a_superseded_security_build_is_a_patched_dependency(self):
        # libc6 has PATCH, but Ubuntu has replaced it with a newer build: nothing in
        # the index matches the installed source version.
        self.install("libc6", PATCH)
        self.published = self.binaries(PATCH+"1")
        plan = {"packages": {"libc6-dev": PIN}, "groups": ["core"]}
        with self.assertRaisesRegex(ValueError, "APT-PATCHED-DEPENDENCY"):
            self.add(plan)
        # The documented recovery: the security update moves libc6 to the current build.
        (self.root/"admin/status").write_text("")
        self.install("libc6", PATCH+"1")
        _, _, changes, _ = self.add(plan)
        self.assertEqual(changes, {"libc6-dev": PATCH+"1", "libc-dev-bin": PATCH+"1"})

    def test_a_held_patched_package_counts_as_installed_and_stays(self):
        self.install("libc6", PATCH, held=True)
        plan = {"packages": {"libc6-dev": PIN}, "groups": ["core"]}
        self.assertEqual(packages.patched_sources(self.arch), {("glibc", PATCH)})
        cmd, args, changes, added = self.add(plan)
        self.assertEqual(args, ["install", "libc6-dev="+PATCH])
        self.assertEqual(changes, {"libc6-dev": PATCH, "libc-dev-bin": PATCH})
        # Never a request for the pin, which would be a downgrade of the held package.
        self.assertEqual(packages.requested({"packages": {"libc6": PIN}}), [])

    def test_a_held_superseded_package_is_a_patched_dependency(self):
        self.install("libc6", PATCH, held=True)
        self.published = self.binaries(PATCH+"1")
        with self.assertRaisesRegex(ValueError, "APT-PATCHED-DEPENDENCY"):
            self.add({"packages": {"libc6-dev": PIN}, "groups": ["core"]})

    def test_a_change_to_a_held_package_is_refused(self):
        (self.root/"etc/apt.conf").write_text('APT::Get::Assume-Yes "true";\n')
        self.install("libc6", "2.43-2ubuntu2.8", held=True)
        with self.assertRaisesRegex(ValueError, "APT-HELD"):
            self.add({"packages": {"libc6": PIN}, "groups": ["core"]})

    def test_fetch_and_preflight_use_one_resolution(self):
        self.install("libc6", PATCH)
        plan = {"packages": {"libc6-dev": PIN}, "groups": ["core"]}
        resolved = packages.resolve(plan, arch=self.arch)
        self.cache(packages.missing_archives(resolved))
        # Ubuntu publishes a newer build between the download and the dry run.
        self.published = self.binaries(PATCH+"1")
        _, _, changes, _ = packages.apt_preflight(plan, resolved=resolved)
        self.assertEqual(changes, {"libc6-dev": PATCH, "libc-dev-bin": PATCH})
        self.assertEqual(self.fetched, [self.arch])

    def test_an_unpatched_refusal_stays_a_simulation_failure(self):
        self.install("libc6", PIN)
        self.install("libc6-dev", "2.43-2ubuntu2.8")  # older than its pin: a downgrade or breakage, not a patch
        plan = {"packages": {"libc6-dev": PIN, "missing-package": "1"}, "groups": ["core"]}
        with self.assertRaisesRegex(ValueError, "APT-SIMULATION"):
            packages.resolve(plan, arch=self.arch)
        self.assertEqual(self.fetched, [])


class Alignment(unittest.TestCase):
    """aligned() keeps to the lock, the patched source version and newer versions."""

    def test_only_locked_binaries_of_patched_sources_newer_than_the_pin(self):
        lock = {"libc6": [PIN, "p", "a" * 64, "1"], "libc6-dev": [PIN, "p", "a" * 64, "1"],
                "sudo": ["1.9-1", "p", "a" * 64, "1"]}
        good = dict(Architecture="amd64", Filename="pool/main/g/glibc/x.deb", SHA256="b" * 64, Size="5")
        records = [dict(good, Package="libc6-dev", Version=PATCH, Source="glibc"),
                   dict(good, Package="libc6-dev", Version="2.43-2ubuntu2.8", Source="glibc"),
                   dict(good, Package="libc6-dbg", Version=PATCH, Source="glibc"),
                   dict(good, Package="sudo", Version="1.9-1ubuntu1", Source="sudo"),
                   dict(good, Package="libc6", Version=PATCH, Source=f"glibc ({PATCH})", Architecture="s390x")]

        def newer(a, b):  # enough of dpkg's order for these versions
            return a.split(".")[-1].zfill(3) > b.split(".")[-1].zfill(3)
        with mock.patch.object(packages, "read", return_value=lock), \
                mock.patch.object(packages, "patched_sources", return_value={("glibc", PATCH)}), \
                mock.patch.object(packages, "newer", newer):
            found = packages.aligned("amd64", records)
            self.assertEqual(list(found), ["libc6-dev"])
            self.assertEqual(found["libc6-dev"][0], [PATCH, "pool/main/g/glibc/x.deb", "b" * 64, "5"])
            bad = [dict(good, Package="libc6-dev", Version=PATCH, Source="glibc", Filename="pool/../x.deb")]
            with self.assertRaisesRegex(ValueError, "APT-SECURITY-INDEX"):
                packages.aligned("amd64", bad)


if __name__ == "__main__":
    unittest.main()
