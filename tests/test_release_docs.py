"""The release instructions match the code: one version, exact checksum lookups
and the same tool list in both export allowlists (review finding 8)."""
from pathlib import Path
import re
import shutil
import subprocess as sp
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT/"README.md", *sorted((ROOT/"docs").glob("*.md"))]


def allowlist(path, start):
    """The space-separated allowlist string that starts with `start` in a file."""
    text = path.read_text()
    found = re.search(r'\((\s*"'+re.escape(start)+r'.*?)\)', text, re.S)
    return set(" ".join(re.findall(r'"([^"]*)"', found[1])).split())


class Version(unittest.TestCase):
    def test_every_release_link_names_the_version_being_released(self):
        version = (ROOT/"release/VERSION").read_text()
        self.assertRegex(version, r"\A[0-9]+\.[0-9]+\.[0-9]+[a-z]?\n\Z")
        version = version.strip()
        uses = []
        for path in DOCS:
            text = path.read_text()
            uses += [(path.name, kind, found) for kind, pattern in (
                ("link", r"github\.com/rolottr/orca-os/releases/tag/([^)\s]+)"),
                ("download", r"github\.com/rolottr/orca-os/releases/download/([^/\s]+)/"),
                ("branch", r"--branch ([^\s]+)"),
                ("label", r"Download OrcaOS ([^\s\]]+)"),
                ("link text", r"\[([0-9][^\s\]]*) (?:release|Alpha downloads)\]"),
                ("raw", r"raw\.githubusercontent\.com/rolottr/orca-os/([^/]+)/"),
            ) for found in re.findall(pattern, text)]
        kinds = {kind for _, kind, _ in uses}
        self.assertTrue({"link", "branch", "label", "link text"} <= kinds, uses)
        wrong = [use for use in uses if use[2] not in (version, "TAG")]
        self.assertEqual(wrong, [], f"release/VERSION is {version}")

    def test_the_readme_kit_check_selects_only_the_exact_file(self):
        readme = (ROOT/"README.md").read_text()
        command = next(line for line in readme.splitlines()
                       if line.startswith("awk ") and "SHA256SUMS" in line and "<rev12>" in line)
        lookup = command.split(" | ")[0].replace("<rev12>", "0123456789ab")
        kit = "orcaos-0123456789ab-amd64.builder.tar.gz"
        sums = "".join(f"{c*64}  {name}\n" for c, name in (
            ("a", "x"+kit), ("b", kit+".part-aa"), ("c", kit), ("d", "orcaos-0123456789ab-amd64.qcow2")))
        if not shutil.which("awk"):
            self.skipTest("awk is not installed")
        result = sp.run(["sh", "-c", lookup.replace("SHA256SUMS", "/dev/stdin")], input=sums,
                        capture_output=True, text=True)
        self.assertEqual(result.stdout, "c"*64+"  "+kit+"\n", result.stderr)
        self.assertNotIn('grep -F "  orcaos', readme)


class Allowlists(unittest.TestCase):
    def test_export_and_qualification_list_every_tool(self):
        export = allowlist(ROOT/"tools/export", "LICENSE")
        qualification = allowlist(ROOT/"docs/qualification.md", "LICENSE")
        self.assertEqual(export, qualification)
        tools = {"tools/"+p.name for p in (ROOT/"tools").iterdir() if p.is_file() and not p.name.startswith(".")}
        self.assertEqual({entry for entry in export if entry.startswith("tools/")}, tools)


class ReleaseWorkflow(unittest.TestCase):
    def test_release_workflow_trigger_permissions_pins_and_draft_safety(self):
        workflow = ROOT/".github/workflows/release.yml"
        if not workflow.is_file():
            self.skipTest(".github/workflows/release.yml is not in the exported kit")
        text = workflow.read_text()
        # Triggered only by workflow_dispatch, never push/pull_request/tag.
        on_block = text[text.index("\non:\n"):text.index("\npermissions:\n")]
        self.assertIn("workflow_dispatch:", on_block)
        for forbidden in ("push:", "pull_request:", "pull_request_target:", "tags:"):
            self.assertNotIn(forbidden, on_block)
        # Top-level permissions are read-only; write permissions appear only on draft-release.
        perms = re.findall(r"^\s*contents:\s*(\w+)", text, re.M)
        self.assertEqual(perms, ["read", "write"])
        before_draft = text[:text.index("\n  draft-release:\n")]
        self.assertNotIn("contents: write", before_draft)
        self.assertNotIn("attestations: write", before_draft)
        # Every third-party action is pinned by full 40-hex commit SHA.
        uses = re.findall(r"uses:\s*([^\s#]+)", text)
        self.assertGreaterEqual(len(uses), 5)
        for ref in uses:
            self.assertRegex(ref, r"@[0-9a-f]{40}\Z", ref)
        # Draft prerelease only, with provenance attestation, tag-existence guard,
        # and verified upload list checked against vm.release and uploaded assets.
        self.assertIn("actions/attest-build-provenance@", text)
        self.assertIn("--draft", text)
        self.assertIn("--prerelease", text)
        self.assertIn("git/ref/tags/", text)
        stage = text[text.index("\n  stage:"):text.index("\n  smoke-boot:")]
        self.assertLess(stage.index('tools/update-manifest" "$originals/orcaos-tools.json"'),
                        stage.index("release.published("))
        self.assertLess(stage.index("release.published("), stage.index("tools/release-files"))
        self.assertIn("release.release_uploads(", text)
        self.assertIn("verified-files.txt", text)
        self.assertIn("uploaded-files.txt", text)


if __name__ == "__main__":
    unittest.main()
