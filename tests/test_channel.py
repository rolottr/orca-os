"""Tool update channel: manifest generation, parsing, verification, guest commands and recovery."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess as sp
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock

from orcaos import artifact, channel, cli, common, profile, recovery, transaction
from vm import acquire, payload, release

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def new_key(path):
    sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "fixture", "-f", str(path)],
           check=True, stdin=sp.DEVNULL)
    return path


def allowed_file(path, *keys):
    lines = ["# fixture"]
    for key in keys:
        pub = " ".join(key.with_suffix(".pub").read_text().split()[:2])
        lines.append(f'orcaos-release namespaces="orcaos-release" {pub}')
    path.write_text("\n".join(lines) + "\n")
    return path


def sign_sums(sums_bytes, key):
    with tempfile.TemporaryDirectory() as work:
        sums = Path(work)/"SHA256SUMS"
        sums.write_bytes(sums_bytes)
        sp.run(["ssh-keygen", "-Y", "sign", "-q", "-f", str(key), "-n", release.NAMESPACE, str(sums)],
               stdin=sp.DEVNULL, check=True)
        return (Path(work)/"SHA256SUMS.sig").read_bytes()


def fake_tar_gz(entry_path, content):
    """Build a small deterministic .tar.gz containing one executable file."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        info = tarfile.TarInfo(entry_path)
        info.size = len(content)
        info.mode = 0o755
        archive.addfile(info, io.BytesIO(content))
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest(), hashlib.sha256(content).hexdigest()


def make_pin(name, version, arch, *, content=None, url=None, entry=None):
    cpu = "x64" if arch == "amd64" else "arm64"
    default_entries = {
        "agy": "antigravity",
        "bun": f"bun-linux-{'x64' if arch == 'amd64' else 'aarch64'}/bun",
        "claude": "package/claude",
        "codex": f"package/vendor/{'x86_64' if arch == 'amd64' else 'aarch64'}-unknown-linux-musl/bin/codex",
        "grok": "grok",
        "node": f"node-v{version}-linux-{cpu}/bin/node",
        "opencode2": "package/bin/opencode",
        "orca-ide": f"orca-server-{version}-linux-{cpu}/bin/orca-ide",
        "pnpm": "package/bin/pnpm.cjs",
        "uv": f"uv-{'x86_64' if arch == 'amd64' else 'aarch64'}-unknown-linux-gnu/uv",
    }
    entry = entry or default_entries[name]
    body = content if content is not None else f"#!/bin/sh\necho {name} {version}\n".encode()
    archive_entry = "package/bin/grok.br" if name == "grok" else entry
    archive_bytes, archive_sha, exe_sha = fake_tar_gz(archive_entry, body)
    return {
        "entry": entry,
        "executable": exe_sha,
        "sha256": archive_sha,
        "size": len(archive_bytes),
        "url": url or f"https://downloads.example.test/{name}/{arch}/{version}.tar.gz",
        "verification": "test-fixture",
        "version": version,
    }, archive_bytes


class ManifestGeneration(unittest.TestCase):
    def test_generated_manifest_matches_repo_pins_and_is_reproducible(self):
        one = channel.serialize_manifest(channel.build_manifest(ROOT, revision=COMMIT, release_version="0.0.2a"))
        two = channel.serialize_manifest(channel.build_manifest(ROOT, revision=COMMIT, release_version="0.0.2a"))
        self.assertEqual(one, two)
        parsed = channel.parse_manifest(one)
        self.assertEqual(parsed["schema"], 1)
        self.assertEqual(parsed["release"], "0.0.2a")
        self.assertEqual(parsed["commit"], COMMIT)
        expected_tools = ("agy", "bun", "claude", "codex", "grok", "node", "opencode2", "orca-ide", "pnpm", "uv")
        self.assertEqual(channel.CHANNEL_TOOLS, expected_tools)
        for arch in ("amd64", "arm64"):
            locks = json.loads((ROOT/"locks"/arch/"vendor.json").read_text())
            self.assertEqual(tuple(sorted(parsed["architectures"][arch])), expected_tools)
            for tool in expected_tools:
                self.assertEqual(parsed["architectures"][arch][tool], locks[tool])

    def test_cli_tool_writes_and_verifies_manifest(self):
        with tempfile.TemporaryDirectory() as work:
            out = Path(work)/channel.MANIFEST_NAME
            run = sp.run([sys.executable, "-B", str(ROOT/"tools/update-manifest"), str(out)],
                         capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(out.is_file())
            # Refuses to overwrite without --force.
            again = sp.run([sys.executable, "-B", str(ROOT/"tools/update-manifest"), str(out)],
                           capture_output=True, text=True)
            self.assertNotEqual(again.returncode, 0)
            verify = sp.run([sys.executable, "-B", str(ROOT/"tools/update-manifest"), "--verify", str(out)],
                            capture_output=True, text=True)
            self.assertEqual(verify.returncode, 0, verify.stderr)
            self.assertIn("OK "+channel.MANIFEST_NAME, verify.stdout)
            # Tampered manifest fails --verify.
            out.write_text('{"schema": 2}\n')
            bad = sp.run([sys.executable, "-B", str(ROOT/"tools/update-manifest"), "--verify", str(out)],
                         capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)


class ManifestParsingAndVersions(unittest.TestCase):
    def setUp(self):
        self.base = channel.build_manifest(ROOT, revision=COMMIT, release_version="0.0.2")

    def dump(self, obj):
        return (json.dumps(obj, sort_keys=True) + "\n").encode()

    def test_version_comparison_uses_numeric_semver(self):
        self.assertTrue(channel.is_newer("1.10.0", "1.9.0"))
        self.assertTrue(channel.is_newer("2.0.0", "1.99.99"))
        self.assertTrue(channel.is_newer("0.14.1", "0.14.0"))
        self.assertFalse(channel.is_newer("1.4.314", "1.4.314"))
        self.assertFalse(channel.is_newer("1.4.313", "1.4.314"))
        self.assertFalse(channel.is_newer("1.9.0", "1.10.0"))
        for bad in ("1.2", "v1.2.3", "1.02.3", "1.2.3-rc1", "", 123):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "CHANNEL-MANIFEST"):
                channel.parse_version(bad)

    def test_rejects_malformed_manifests(self):
        cases = {
            "empty": b"",
            "oversize": b" " * (channel.MAX_MANIFEST_BYTES + 1),
            "bad json": b"{not json",
            "duplicate key": b'{"schema":1,"schema":1,"release":"1","commit":"' + COMMIT.encode() + b'","architectures":{}}',
            "float field": self.dump({**self.base, "schema": 1.0}),
            "wrong schema": self.dump({**self.base, "schema": 2}),
            "bad commit": self.dump({**self.base, "commit": "xyz"}),
            "missing arch": self.dump({**self.base, "architectures": {"amd64": self.base["architectures"]["amd64"]}}),
            "extra top key": self.dump({**self.base, "extra": True}),
        }
        for label, raw in cases.items():
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "CHANNEL-MANIFEST"):
                channel.parse_manifest(raw)

    def test_rejects_bad_tool_entries(self):
        def mutated(**changes):
            doc = json.loads(json.dumps(self.base))
            doc["architectures"]["amd64"]["claude"].update(changes)
            return self.dump(doc)

        for label, changes in (
            ("http url", {"url": "http://example.test/claude.tgz"}),
            ("url with credentials", {"url": "https://user:pass@example.test/claude.tgz"}),
            ("url with space", {"url": "https://example.test/a b.tgz"}),
            ("bad sha256", {"sha256": "abc"}),
            ("bad executable", {"executable": "G" * 64}),
            ("zero size", {"size": 0}),
            ("bool size", {"size": True}),
            ("bad version", {"version": "2.1.358-beta.1"}),
            ("traversal entry", {"entry": "../claude"}),
            ("empty verification", {"verification": "   "}),
        ):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "CHANNEL-MANIFEST"):
                channel.parse_manifest(mutated(**changes), arch="amd64")

        # Versioned entry rules for orca-ide and node.
        for tool, bad_entry in (("orca-ide", "orca-server-0.0.1-linux-x64/bin/orca-ide"),
                                ("node", "node-v0.0.1-linux-x64/bin/node")):
            doc = json.loads(json.dumps(self.base))
            doc["architectures"]["amd64"][tool]["entry"] = bad_entry
            with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, "CHANNEL-MANIFEST"):
                channel.parse_manifest(self.dump(doc), arch="amd64")

    def test_unknown_future_tool_in_manifest_is_ignored_for_forward_compat(self):
        doc = json.loads(json.dumps(self.base))
        doc["architectures"]["amd64"]["future-tool"] = {"version": "1.0.0"}
        parsed = channel.parse_manifest(self.dump(doc), arch="amd64")
        self.assertIn("future-tool", parsed["architectures"]["amd64"])

    def test_plan_updates_respects_profile_and_forbids_downgrades_or_entry_changes(self):
        minimal = json.loads((ROOT/"profiles/minimal.json").read_text())
        state = {"generation": "a"*32, "plan": profile.resolve(minimal, "amd64"), "overrides": {}}
        doc = json.loads(json.dumps(self.base))
        # Newer claude and orca-ide (in minimal), newer bun (developer-only -> skipped), older codex (skipped).
        doc["architectures"]["amd64"]["claude"]["version"] = "2.1.400"
        doc["architectures"]["amd64"]["orca-ide"]["version"] = "1.4.400"
        doc["architectures"]["amd64"]["orca-ide"]["entry"] = "orca-server-1.4.400-linux-x64/bin/orca-ide"
        doc["architectures"]["amd64"]["bun"]["version"] = "1.6.0"
        doc["architectures"]["amd64"]["codex"]["version"] = "0.170.0"
        changes, overrides = channel.plan_updates(state, doc, arch="amd64")
        self.assertEqual(sorted(changes), ["claude", "orca-ide"])
        self.assertEqual(changes["claude"]["to"], "2.1.400")
        self.assertEqual(changes["orca-ide"]["to"], "1.4.400")
        self.assertEqual(sorted(overrides), ["claude", "orca-ide"])
        # Fixed-entry tool changing entry path is rejected.
        doc["architectures"]["amd64"]["claude"]["entry"] = "package/other-bin"
        with self.assertRaisesRegex(ValueError, "CHANNEL-MANIFEST"):
            channel.plan_updates(state, doc, arch="amd64")


class ChannelFetchAndVerification(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.key = new_key(self.root/"release-key")
        self.other_key = new_key(self.root/"other-key")
        self.allowed = allowed_file(self.root/"allowed_signers", self.key)
        self.empty = allowed_file(self.root/"empty_signers")
        self.manifest = channel.build_manifest(ROOT, revision=COMMIT, release_version="0.0.2a")
        self.manifest_bytes = channel.serialize_manifest(self.manifest)
        self.manifest_sha = hashlib.sha256(self.manifest_bytes).hexdigest()
        self.sums_bytes = f"{self.manifest_sha}  {channel.MANIFEST_NAME}\n".encode()
        self.sig_bytes = sign_sums(self.sums_bytes, self.key)

    def fetcher(self, responses):
        seen = []

        def get(url, limit):
            seen.append(url)
            if url not in responses:
                raise FileNotFoundError(url)
            value = responses[url]
            if isinstance(value, Exception):
                raise value
            return value
        return get, seen

    def test_github_channel_skips_drafts_and_uses_latest_prerelease(self):
        base = "https://github.com/rolottr/orca-os/releases/download/0.0.2a/"
        api_reply = json.dumps([
            {"tag_name": "0.0.3a-draft", "draft": True, "prerelease": True, "assets": []},
            {"tag_name": "0.0.2a", "draft": False, "prerelease": True, "assets": [
                {"name": channel.MANIFEST_NAME, "state": "uploaded",
                 "browser_download_url": base + channel.MANIFEST_NAME},
                {"name": "SHA256SUMS", "state": "uploaded", "browser_download_url": base + "SHA256SUMS"},
                {"name": "SHA256SUMS.sig", "state": "uploaded", "browser_download_url": base + "SHA256SUMS.sig"},
            ]},
            {"tag_name": "0.0.1b", "draft": False, "prerelease": True, "assets": []},
        ]).encode()
        get, seen = self.fetcher({
            channel.DEFAULT_CHANNEL + "?per_page=10": api_reply,
            base + channel.MANIFEST_NAME: self.manifest_bytes,
            base + "SHA256SUMS": self.sums_bytes,
            base + "SHA256SUMS.sig": self.sig_bytes,
        })
        result = channel.fetch_manifest(channel.DEFAULT_CHANNEL, arch="amd64", allowed=self.allowed, fetcher=get)
        self.assertTrue(result["signed"])
        self.assertEqual(result["release"], "0.0.2a")
        self.assertEqual(result["sha256"], self.manifest_sha)
        self.assertIn(base + "SHA256SUMS.sig", seen)

    def test_failed_release_or_tag_lookup_skips_downloads(self):
        base = "https://github.com/rolottr/orca-os/releases/download/0.0.2a/"
        cases = {
            "http 404": FileNotFoundError("api"),
            "empty list": b"[]",
            "drafts only": json.dumps([{"tag_name": "0.0.2a", "draft": True, "assets": []}]).encode(),
            "empty tag": json.dumps([
                {"tag_name": "", "draft": False, "assets": [
                    {"name": channel.MANIFEST_NAME, "state": "uploaded",
                     "browser_download_url": base + channel.MANIFEST_NAME},
                    {"name": "SHA256SUMS", "state": "uploaded", "browser_download_url": base + "SHA256SUMS"},
                ]},
            ]).encode(),
            "missing manifest asset": json.dumps([
                {"tag_name": "0.0.1b", "draft": False, "prerelease": True, "assets": [
                    {"name": "SHA256SUMS", "state": "uploaded", "browser_download_url": base + "SHA256SUMS"},
                ]},
            ]).encode(),
        }
        for label, api_reply in cases.items():
            with self.subTest(label=label):
                get, seen = self.fetcher({channel.DEFAULT_CHANNEL + "?per_page=10": api_reply})
                with self.assertRaisesRegex(ValueError, "CHANNEL-(?:FETCH|NO-MANIFEST)"):
                    channel.fetch_manifest(channel.DEFAULT_CHANNEL, arch="amd64", allowed=self.empty, fetcher=get)
                # Only the release API lookup ran; neither SHA256SUMS nor manifest was downloaded.
                self.assertEqual(seen, [channel.DEFAULT_CHANNEL + "?per_page=10"])

    def test_private_mirror_directory_and_direct_manifest_urls(self):
        mirror = "https://mirror.internal.example/orcaos/current"
        files = {
            f"{mirror}/{channel.MANIFEST_NAME}": self.manifest_bytes,
            f"{mirror}/SHA256SUMS": self.sums_bytes,
            f"{mirror}/SHA256SUMS.sig": self.sig_bytes,
        }
        for url in (mirror, mirror + "/", f"{mirror}/{channel.MANIFEST_NAME}"):
            with self.subTest(url=url):
                get, _ = self.fetcher(files)
                result = channel.fetch_manifest(url, arch="arm64", allowed=self.allowed, fetcher=get)
                self.assertTrue(result["signed"])
                self.assertEqual(result["sha256"], self.manifest_sha)

    def test_unsigned_release_verifies_checksum_and_reports_unsigned(self):
        mirror = "https://mirror.internal.example/orcaos"
        get, _ = self.fetcher({
            f"{mirror}/{channel.MANIFEST_NAME}": self.manifest_bytes,
            f"{mirror}/SHA256SUMS": self.sums_bytes,
        })
        result = channel.fetch_manifest(mirror, arch="amd64", allowed=self.empty, fetcher=get)
        self.assertFalse(result["signed"])
        self.assertEqual(result["sha256"], self.manifest_sha)

    def test_verification_failure_paths(self):
        mirror = "https://mirror.internal.example/orcaos"
        base = {
            f"{mirror}/{channel.MANIFEST_NAME}": self.manifest_bytes,
            f"{mirror}/SHA256SUMS": self.sums_bytes,
            f"{mirror}/SHA256SUMS.sig": self.sig_bytes,
        }
        # 1. Missing signature when a release key is trusted -> refused (never falls back to unsigned).
        missing_sig = {k: v for k, v in base.items() if not k.endswith(".sig")}
        with self.assertRaisesRegex(ValueError, "CHANNEL-SIGNATURE"):
            channel.fetch_manifest(mirror, arch="amd64", allowed=self.allowed, fetcher=self.fetcher(missing_sig)[0])

        # 2. Signed with wrong key -> refused.
        wrong_sig = {**base, f"{mirror}/SHA256SUMS.sig": sign_sums(self.sums_bytes, self.other_key)}
        with self.assertRaisesRegex(ValueError, "CHANNEL-SIGNATURE"):
            channel.fetch_manifest(mirror, arch="amd64", allowed=self.allowed, fetcher=self.fetcher(wrong_sig)[0])

        # 3. Tampered SHA256SUMS -> signature fails.
        tampered_sums = {**base, f"{mirror}/SHA256SUMS": self.sums_bytes + b"\n"}
        with self.assertRaisesRegex(ValueError, "CHANNEL-SIGNATURE"):
            channel.fetch_manifest(mirror, arch="amd64", allowed=self.allowed, fetcher=self.fetcher(tampered_sums)[0])

        # 4. Tampered manifest bytes -> digest mismatch even with valid SHA256SUMS.sig.
        tampered_manifest = {**base, f"{mirror}/{channel.MANIFEST_NAME}": self.manifest_bytes + b" "}
        with self.assertRaisesRegex(ValueError, "CHANNEL-DIGEST"):
            channel.fetch_manifest(mirror, arch="amd64", allowed=self.allowed,
                                   fetcher=self.fetcher(tampered_manifest)[0])

        # 5. SHA256SUMS does not list orcaos-tools.json -> CHANNEL-DIGEST.
        other_sums = f"{'0'*64}  orcaos-0123456789ab-amd64.qcow2\n".encode()
        no_entry = {**base, f"{mirror}/SHA256SUMS": other_sums}
        with self.assertRaisesRegex(ValueError, "CHANNEL-DIGEST"):
            channel.fetch_manifest(mirror, arch="amd64", allowed=self.empty, fetcher=self.fetcher(no_entry)[0])

        # 6. Explicit --sha256 pin mismatch -> CHANNEL-DIGEST.
        with self.assertRaisesRegex(ValueError, "CHANNEL-DIGEST"):
            channel.fetch_manifest(mirror, arch="amd64", allowed=self.empty,
                                   expected_sha256="f" * 64, fetcher=self.fetcher(base)[0])

    def test_channel_setting_persistence_and_validation(self):
        cfg = self.root/"etc/channel.json"
        with mock.patch.object(channel, "CHANNEL_FILE", cfg):
            self.assertEqual(channel.channel_url(), (channel.DEFAULT_CHANNEL, "default"))
            channel.set_channel("https://mirror.example.test/orcaos/")
            self.assertEqual(channel.channel_url(), ("https://mirror.example.test/orcaos/", "configured"))
            self.assertEqual(channel.channel_url("https://override.example.test/"),
                             ("https://override.example.test/", "override"))
            channel.reset_channel()
            self.assertEqual(channel.channel_url(), (channel.DEFAULT_CHANNEL, "default"))
            for bad in ("http://mirror.example.test/", "https://user@mirror.example.test/",
                        "file:///etc/passwd", "https://mirror.example.test/a b"):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "CHANNEL-URL"):
                    channel.set_channel(bad)


_REAL_POPEN = sp.Popen


class _FakeBrotli:
    """Host-independent stand-in for `timeout 180 brotli -d -c` in artifact.stage."""

    def __init__(self, args, stdin=None, stdout=None):
        self.stdout = io.BytesIO(stdin.read())

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stdout.close()

    def wait(self, timeout=None):
        return 0


def _popen_with_fake_brotli(args, *a, **kw):
    if isinstance(args, (list, tuple)) and "brotli" in args:
        return _FakeBrotli(args, stdin=kw.get("stdin"), stdout=kw.get("stdout"))
    return _REAL_POPEN(args, *a, **kw)


class GuestToolUpdatesAndRecovery(unittest.TestCase):
    """End-to-end guest update flow with faked downloads, real transaction.apply,
    real staging, real writer lock, failure rollback and interrupted-update recovery."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.etc = self.root/"etc"
        self.state = self.root/"state"
        self.cache = self.state/"cache"
        self.opt = self.root/"opt"
        self.rescue = self.opt/"rescue"
        for folder in (self.etc, self.state, self.cache, self.opt, self.rescue/"guest"):
            folder.mkdir(parents=True)
        (self.rescue/"release").mkdir()
        (self.rescue/"release/VERSION").write_text((ROOT/"release/VERSION").read_text())
        (self.rescue/"guest/launch").write_text("#!/bin/sh\n")
        (self.rescue/"guest/launch").chmod(0o755)
        self.key = new_key(self.root/"release-key")
        self.allowed = allowed_file(self.root/"allowed_signers", self.key)
        self.arch = "amd64"
        self.profile = json.loads((ROOT/"profiles/minimal.json").read_text())

        # Build initial pins for all core tools and populate cache + initial generation.
        self.catalog = json.loads((ROOT/"locks"/self.arch/"vendor.json").read_text())
        self.blobs = {}
        for name in profile.CORE:
            pin, data = make_pin(name, self.catalog[name]["version"], self.arch)
            self.catalog[name] = pin
            self.blobs[pin["url"]] = data
            (self.cache/pin["sha256"]).write_bytes(data)

        self.initial_gen = "1" * 32
        self.initial_plan = self._resolve(self.profile, overrides={})
        self.initial_state = {
            "generation": self.initial_gen,
            "plan": self.initial_plan,
            "packages": {},
            "owned": [],
            "retained_shared": [],
            "overrides": {},
            "retained": "shared dependencies remain installed",
        }
        (self.etc/"profile.json").write_text(json.dumps(self.profile))
        (self.etc/"instance.json").write_text(json.dumps({"commit": COMMIT, "arch": self.arch, "user": "orca",
                                                          "machine": "m1", "instance": "i1", "public": "ssh-ed25519 K"}))
        (self.state/"state.json").write_text(json.dumps(self.initial_state))
        (self.state/(self.initial_gen+".json")).write_text(json.dumps(self.initial_state))
        (self.state/"journal").write_text("")
        self.home = self.root/"home/orca"
        (self.home/".claude").mkdir(parents=True)
        self.cred_file = self.home/".claude/credentials.json"
        self.cred_file.write_text('{"token":"keep-me"}\n')
        with mock.patch.multiple(artifact, ARCH=self.arch, CACHE=self.cache, ROOT=self.rescue,
                                 verify_elf=lambda user, path: None), \
                mock.patch.object(artifact.sp, "Popen", _popen_with_fake_brotli):
            artifact.stage("orca", self.initial_plan, self.opt/self.initial_gen)
        (self.opt/"current").symlink_to(self.opt/self.initial_gen)

        self.downloads = []
        self.skills_refreshes = 0
        self.restarts = []
        self.idle_calls = 0
        self.version_override = {}
        self.health_fail_for = set()
        self.dpkg_audit = ""
        self.mirror = "https://mirror.example.test/orcaos"
        self.channel_files = {}

        # Patch guest boundaries while keeping real transaction.apply, artifact.stage,
        # recovery.update/rollback, channel verification, and common.writer lock!
        self.patches = [
            mock.patch.multiple(common, STATE=self.state, ETC=self.etc, OPT=self.opt, CACHE=self.cache,
                                ARCH=self.arch, updating=lambda: False),
            mock.patch.multiple(channel, CHANNEL_FILE=self.etc/"channel.json", ARCH=self.arch),
            mock.patch.multiple(artifact, ARCH=self.arch, CACHE=self.cache, ROOT=self.rescue,
                                verify_elf=lambda user, path: None),
            mock.patch.object(artifact.sp, "Popen", _popen_with_fake_brotli),
            mock.patch.multiple(transaction, ARCH=self.arch, STATE=self.state, ETC=self.etc, OPT=self.opt,
                                CACHE=self.cache, ROOT=self.rescue, PENDING=self.state/"pending",
                                CURRENT=self.state/"state.json", guard=lambda: "orca",
                                resolve=self._resolve, hardware=lambda plan: None,
                                idle=self._idle, inventory=lambda: ["ii sudo 1.0"],
                                wait_dhcp=lambda: True, run=self._run, as_user=self._as_user,
                                manager=self._manager, health=self._health,
                                reconcile=lambda user, before, after: None,
                                install_skills=self._install_skills),
            mock.patch.multiple(recovery, STATE=self.state, OPT=self.opt, PENDING=self.state/"pending",
                                guard=lambda: "orca", resolve=self._resolve, idle=lambda user: None,
                                inventory=lambda: ["ii sudo 1.0"], run=self._run,
                                installed_versions=lambda pkgs: []),
            mock.patch.multiple(cli, STATE=self.state, ETC=self.etc, OPT=self.opt, ROOT=self.rescue,
                                ARCH=self.arch, guard=lambda: "orca"),
            mock.patch.object(acquire, "transfer", self._fake_curl_transfer),
            mock.patch.object(release, "SIGNERS", self.allowed),
            mock.patch.object(channel, "curl_get", self._fake_channel_get),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _resolve(self, p, overrides=None):
        if overrides is None:
            overrides = json.loads((self.state/"state.json").read_text()).get("overrides", {})
        with mock.patch.object(profile, "vendors", lambda arch=self.arch, ov=None: {**self.catalog, **(ov or {})}):
            return profile.resolve(p, self.arch, overrides=overrides)

    def _idle(self, user):
        self.idle_calls += 1

    def _run(self, *args, **kw):
        if args[:2] == ("dpkg", "--audit"):
            return self.dpkg_audit
        return ""

    def _manager(self, user, *args, **kw):
        self.restarts.append((args, (self.opt/"current").resolve().name))
        return ""

    def _health(self, user, **kw):
        active = (self.opt/"current").resolve().name
        if active in self.health_fail_for:
            raise ValueError("RPC-UNREACHABLE")

    def _install_skills(self, user, attempts=2):
        self.skills_refreshes += 1
        return True

    def _as_user(self, user, *args, **kw):
        tool = args[0]
        if tool in self.version_override:
            return self.version_override[tool]
        active = (self.opt/"current").resolve()
        script = active/"bin"/tool
        if script.is_symlink() and script.readlink() == self.rescue/"guest/launch":
            target = (active/tool/"native").resolve()
        else:
            target = script.resolve()
        return target.read_text()

    def _fake_curl_transfer(self, command, stop):
        url = command[-1]
        out = Path(command[command.index("-o") + 1])
        self.downloads.append(url)
        if url not in self.blobs:
            raise sp.CalledProcessError(22, command)
        value = self.blobs[url]
        if isinstance(value, Exception):
            raise value
        out.write_bytes(value)

    def _fake_channel_get(self, url, limit, *, timeout=60, retries=2, headers=()):
        if url not in self.channel_files:
            raise FileNotFoundError(url)
        value = self.channel_files[url]
        if isinstance(value, Exception):
            raise value
        return value

    def publish_manifest(self, updates_by_tool, *, release_version="0.0.2", signed=True, reversible=False):
        """Publish a channel manifest on self.mirror with updated pins for updates_by_tool."""
        manifest = channel.build_manifest(ROOT, revision=COMMIT, release_version=release_version)
        for name in profile.CORE:
            manifest["architectures"][self.arch][name] = dict(self.catalog[name])
        for name, (new_version, extra) in updates_by_tool.items():
            pin, data = make_pin(name, new_version, self.arch, **(extra or {}))
            manifest["architectures"][self.arch][name] = pin
            self.blobs[pin["url"]] = data
        if reversible:
            target = manifest["architectures"][self.arch]["orca-ide"]["executable"]
            manifest["server_rollback"] = {target: [self.catalog["orca-ide"]["executable"]]}
        raw = channel.serialize_manifest(manifest)
        digest = hashlib.sha256(raw).hexdigest()
        sums = f"{digest}  {channel.MANIFEST_NAME}\n".encode()
        self.channel_files = {
            f"{self.mirror}/{channel.MANIFEST_NAME}": raw,
            f"{self.mirror}/SHA256SUMS": sums,
        }
        if signed:
            self.channel_files[f"{self.mirror}/SHA256SUMS.sig"] = sign_sums(sums, self.key)
        channel.set_channel(self.mirror)
        return manifest, digest

    def run_cli(self, *args):
        out = io.StringIO()
        err = io.StringIO()
        code = 0
        with mock.patch.object(sys, "argv", ["orcaos", *args]), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            try:
                cli.main()
            except SystemExit as stop:
                code = stop.code if isinstance(stop.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def json_result(self, stdout):
        # In-process StringIO skips result_only()'s fd dup2, so transaction
        # record() markers appear before the final JSON document.
        lines = [line for line in stdout.splitlines() if not line.startswith("ORCAOS ")]
        return json.loads("\n".join(lines))

    def test_check_needs_no_sudo_and_changes_nothing(self):
        self.publish_manifest({"claude": ("2.1.400", None), "orca-ide": ("1.4.400", None)})
        with mock.patch.object(cli, "guard", side_effect=AssertionError("check must not require root")), \
                mock.patch.object(recovery, "guard", side_effect=AssertionError("check must not require root")):
            code, out, _ = self.run_cli("update", "check")
            self.assertEqual(code, 0, out)
            self.assertIn("claude: 2.1.358 -> 2.1.400", out)
            self.assertIn("orca-ide: 1.4.314 -> 1.4.400", out)
            self.assertIn("sudo orcaos update tools", out)
            code, jout, _ = self.run_cli("update", "check", "--json")
            self.assertEqual(code, 0, jout)
            data = json.loads(jout)
            self.assertFalse(data["up_to_date"])
            self.assertEqual(sorted(data["updates"]), ["claude", "orca-ide"])
        self.assertEqual((self.opt/"current").resolve(), self.opt/self.initial_gen)
        self.assertEqual(self.downloads, [])

    def test_server_rollback_requires_a_reviewed_pair(self):
        self.publish_manifest({"orca-ide": ("1.4.400", None)})
        code, out, err = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 0, out + err)
        result = self.json_result(out)
        self.assertTrue(result["checkpoint_required"])
        with self.assertRaisesRegex(ValueError, "CHECKPOINT-REQUIRED"):
            recovery.rollback(self.initial_gen)
        self.assertEqual((self.opt/"current").resolve(), self.opt/result["generation"])

    def test_update_tools_downloads_verifies_activates_and_supports_rollback(self):
        self.publish_manifest({"claude": ("2.1.400", None), "orca-ide": ("1.4.400", None)}, reversible=True)
        code, out, err = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 0, out + err)
        result = self.json_result(out)
        self.assertTrue(result["applied"])
        self.assertEqual(sorted(result["updates"]), ["claude", "orca-ide"])
        new_gen = result["generation"]
        self.assertNotEqual(new_gen, self.initial_gen)
        self.assertEqual(result["previous_generation"], self.initial_gen)
        self.assertEqual((self.opt/"current").resolve(), self.opt/new_gen)
        self.assertEqual(self.skills_refreshes, 1)
        self.assertEqual(len(self.downloads), 2)
        self.assertFalse((self.state/"pending").exists())

        # Running update tools again is a no-op.
        self.downloads.clear()
        code, out2, _ = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 0, out2)
        self.assertFalse(json.loads(out2)["applied"])
        self.assertTrue(json.loads(out2)["up_to_date"])
        self.assertEqual(self.downloads, [])

        # Rollback back to initial generation works even though orca-ide changed.
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            rolled = recovery.rollback(self.initial_gen)
        self.assertEqual(rolled["generation"], self.initial_gen)
        self.assertEqual((self.opt/"current").resolve(), self.opt/self.initial_gen)
        self.assertEqual(self.skills_refreshes, 2)

    def test_client_only_update_does_not_stop_open_sessions_and_says_so(self):
        self.publish_manifest({"claude": ("2.1.400", None)})
        old_claude = (self.opt/self.initial_gen/"claude/package/claude").read_bytes()
        code, out, err = self.run_cli("update", "tools")
        self.assertEqual(code, 0, out + err)
        # No idle check and no server restart, so open client sessions keep running.
        self.assertEqual(self.idle_calls, 0)
        self.assertEqual(self.restarts, [])
        self.assertEqual(self.skills_refreshes, 0)
        self.assertIn("not stopped", out)
        self.assertIn("start a new session", out)
        # Previous generation stays intact on disk while current points at the new version.
        self.assertEqual((self.opt/self.initial_gen/"claude/package/claude").read_bytes(), old_claude)
        self.assertIn("2.1.400", (self.opt/"current/claude/package/claude").read_text())
        self.assertEqual(self.cred_file.read_text(), '{"token":"keep-me"}\n')

    def test_download_failure_keeps_tools_and_credentials_and_runs_no_installer(self):
        manifest, _ = self.publish_manifest({"claude": ("2.1.400", None)})
        bad_url = manifest["architectures"][self.arch]["claude"]["url"]
        old_claude = (self.opt/"current/claude/package/claude").read_bytes()
        self.blobs[bad_url] = b"corrupted archive bytes"
        with mock.patch.object(transaction, "stage", side_effect=AssertionError("stage must not run")):
            code, out, _ = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 1)
        self.assertIn("ARTIFACT-DIGEST", json.loads(out)["error"])
        self.assertEqual((self.opt/"current").resolve(), self.opt/self.initial_gen)
        self.assertEqual((self.opt/"current/claude/package/claude").read_bytes(), old_claude)
        self.assertEqual(self.cred_file.read_text(), '{"token":"keep-me"}\n')
        self.assertEqual(self.restarts, [])
        self.assertEqual(self.skills_refreshes, 0)
        self.assertFalse((self.state/"pending").exists())
        self.assertEqual(json.loads((self.state/"state.json").read_text())["generation"], self.initial_gen)

    def test_connect_accepts_updated_orca_ide(self):
        self.publish_manifest({"orca-ide": ("1.4.400", None)})
        code, out, err = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.idle_calls, 1)
        self.assertEqual(len(self.restarts), 1)
        data_dir = self.home/".local/share/orcaos/orca"
        data_dir.mkdir(mode=0o700, parents=True)
        user = types.SimpleNamespace(pw_uid=os.getuid(), pw_name="orca", pw_dir=str(self.home))
        machine = self.root/"machine-id"
        machine.write_text("m1\n")
        fake_path = lambda p: machine if p == "/etc/machine-id" else Path(p)
        with mock.patch.object(cli, "private_operator", return_value=({"arch": self.arch, "machine": "m1", "instance": "i1"}, user)), \
                mock.patch.object(cli, "vendors", lambda arch=self.arch, ov=None: {**self.catalog, **(ov or {})}), \
                mock.patch.object(cli, "Path", fake_path), \
                mock.patch.object(Path, "stat", lambda self_p: types.SimpleNamespace(
                    st_uid=0 if "orca-ide" in str(self_p) else user.pw_uid,
                    st_mode=(stat.S_IFREG | 0o755) if "orca-ide" in str(self_p) else (stat.S_IFDIR | 0o700))):
            cli_path, _ = cli.connect_guest()
        self.assertIn("orca-server-1.4.400-linux-x64/bin/orca-ide", str(cli_path))

    def test_version_check_failure_restores_previous_generation(self):
        self.publish_manifest({"claude": ("2.1.400", None)})
        self.version_override["claude"] = "claude 2.1.999"
        code, out, _ = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(self.json_result(out)["error"], "UPDATE-VERSION")
        self.assertEqual((self.opt/"current").resolve(), self.opt/self.initial_gen)
        self.assertFalse((self.state/"pending").exists())
        self.assertEqual(json.loads((self.state/"state.json").read_text())["generation"], self.initial_gen)

    def test_interrupted_download_reuses_verified_cache_and_cleans_stale_parts(self):
        manifest, _ = self.publish_manifest({"claude": ("2.1.400", None), "codex": ("0.190.0", None)})
        claude_pin = manifest["architectures"][self.arch]["claude"]
        codex_pin = manifest["architectures"][self.arch]["codex"]
        good_codex = self.blobs[codex_pin["url"]]
        # Simulate first run succeeding on claude and failing mid-transfer on codex,
        # leaving a stale .part file in staging.
        self.blobs[codex_pin["url"]] = sp.CalledProcessError(28, ["curl"])
        staging = self.state/"staging"
        staging.mkdir(mode=0o700, exist_ok=True)
        stale = staging/f".orcaos-{codex_pin['sha256']}-stale123.part"
        stale.write_bytes(b"partial")

        code, out, _ = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 1, out)
        self.assertTrue((self.cache/claude_pin["sha256"]).is_file())
        self.assertFalse((self.cache/codex_pin["sha256"]).exists())
        self.assertEqual((self.opt/"current").resolve(), self.opt/self.initial_gen)
        self.assertFalse((self.state/"pending").exists())

        # Retry: claude is already verified in cache (not re-downloaded), stale .part is removed, codex completes.
        self.blobs[codex_pin["url"]] = good_codex
        self.downloads.clear()
        code, out2, err2 = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 0, out2 + err2)
        self.assertTrue(self.json_result(out2)["applied"])
        self.assertEqual(self.downloads, [codex_pin["url"]])
        self.assertFalse(stale.exists())
        self.assertEqual(json.loads((self.state/"state.json").read_text())["plan"]["vendor"]["codex"]["version"],
                         "0.190.0")

    def test_interrupted_pending_tool_update_recovers_on_rerun(self):
        manifest, _ = self.publish_manifest({"claude": ("2.1.400", None)})
        claude_pin = manifest["architectures"][self.arch]["claude"]
        (self.cache/claude_pin["sha256"]).write_bytes(self.blobs[claude_pin["url"]])
        pending_overrides = {"claude": claude_pin}
        pending_plan = self._resolve(self.profile, overrides=pending_overrides)
        (self.state/"pending").write_text(json.dumps({
            "plan": pending_plan,
            "overrides": pending_overrides,
            "baseline": ["ii sudo 1.0"],
            "generation": "9" * 32,
        }))
        code, out, _ = self.run_cli("update", "tools", "--dry-run", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"], "RESUME-OR-ROLLBACK")
        self.assertTrue((self.state/"pending").exists())
        # Re-running `sudo orcaos update tools` resumes the interrupted tool update cleanly.
        code, out, err = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 0, out + err)
        data = self.json_result(out)
        self.assertTrue(data["resumed"])
        self.assertTrue(data["up_to_date"])
        self.assertFalse((self.state/"pending").exists())
        saved = json.loads((self.state/"state.json").read_text())
        self.assertEqual(saved["plan"]["vendor"]["claude"]["version"], "2.1.400")

    def test_release_with_unchanged_packages_is_not_a_tool_resume(self):
        pending = {"plan": self.initial_plan, "release": {"commit": "a"*40}}
        (self.state/"pending").write_text(json.dumps(pending))
        code, out, _ = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"], "RESUME-OR-ROLLBACK")
        self.assertTrue((self.state/"pending").exists())

    def test_unrelated_pending_profile_change_is_refused(self):
        self.publish_manifest({"claude": ("2.1.400", None)})
        other_profile = {**self.profile, "languages": ["go"]}
        (self.state/"pending").write_text(json.dumps({
            "plan": self._resolve(other_profile, overrides={}),
            "overrides": {},
            "baseline": ["ii sudo 1.0"],
            "generation": "8" * 32,
        }))
        code, out, _ = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"], "RESUME-OR-ROLLBACK")
        self.assertTrue((self.state/"pending").exists())

    def test_writer_lock_refuses_concurrent_tool_update(self):
        self.publish_manifest({"claude": ("2.1.400", None)})
        holder = sp.Popen(
            [sys.executable, "-I", "-c", "import fcntl, sys, time; f = open(sys.argv[1], 'a'); "
             "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); time.sleep(60)",
             str(self.state/"writer")], stdout=sp.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        holder.stdout.close()
        code, out, _ = self.run_cli("update", "tools", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"], "WRITER-BUSY")
        self.assertEqual(self.downloads, [])

    def test_doctor_line_is_one_line_and_never_raises(self):
        self.publish_manifest({"claude": ("2.1.400", None), "codex": ("0.190.0", None)})
        line = channel.doctor_line(self.initial_state, arch=self.arch)
        self.assertNotIn("\n", line)
        self.assertIn("2 tool updates available", line)
        self.assertIn("claude 2.1.358->2.1.400", line)
        self.assertIn("sudo orcaos update tools", line)

        # Up to date.
        self.publish_manifest({})
        line = channel.doctor_line(self.initial_state, arch=self.arch)
        self.assertEqual(line, "up to date (release 0.0.2)")

        # Unreachable channel never fails doctor.
        self.channel_files = {}
        line = channel.doctor_line(self.initial_state, arch=self.arch)
        self.assertTrue(line.startswith("unavailable ("))
        self.assertNotIn("\n", line)

        # Doctor's own report keeps healthy=True and does not put tool_updates into checks.
        from orcaos import doctor as docmod
        self.publish_manifest({"claude": ("2.1.400", None)})
        with mock.patch.object(docmod, "channel", channel):
            # Verify doctor_line is wired into orcaos.doctor outside checks.
            source = (ROOT/"orcaos/doctor.py").read_text()
            self.assertIn('report["tool_updates"]', source)
            self.assertNotIn('checks["tool_updates"]', source)

    def test_autoupdaters_stay_disabled_and_payload_includes_channel_files(self):
        launch = (ROOT/"guest/launch").read_text()
        for var in ("DISABLE_AUTOUPDATER", "OPENCODE_DISABLE_AUTOUPDATE", "BUN_INSTALL_DISABLE_AUTO_UPDATE"):
            self.assertIn(var, launch)
        for entry in ("orcaos/channel.py", "vm/release.py", "release/allowed_signers"):
            self.assertIn(entry, payload.PAYLOAD)


if __name__ == "__main__":
    unittest.main()
