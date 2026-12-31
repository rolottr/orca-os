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
                ("branch", r"--branch ([^\s]+)"),
                ("label", r"Download OrcaOS ([^\s\]]+)"),
                ("link text", r"\[([0-9][^\s\]]*) (?:release|Alpha downloads)\]"),
                ("raw", r"raw\.githubusercontent\.com/rolottr/orca-os/([^/]+)/"),
            ) for found in re.findall(pattern, text)]
        kinds = {kind for _, kind, _ in uses}
        self.assertTrue({"link", "branch", "label", "link text"} <= kinds, uses)
        wrong = [use for use in uses if use[2] not in (version, "TAG")]
        self.assertEqual(wrong, [], f"release/VERSION is {version}")

    def test_older_docker_images_need_the_size_on_every_run(self):
        """A 0.0.1a Docker image runs its own launcher, which defaults to Developer
        and saves no size. Only a disk started by this kit's launcher saves it."""
        found = []
        for path in DOCS:
            for paragraph in path.read_text().split("\n\n"):
                if "0.0.1a" in paragraph and re.search(r"(record|records|carry) no\s+size", paragraph):
                    found.append(path.name)
                    self.assertIn("every run", paragraph, f"{path.name}: {paragraph}")
                    self.assertNotRegex(paragraph, r"volume then\s+keeps the size", path.name)
        self.assertGreaterEqual(len(found), 3, found)

    def test_the_release_steps_verify_before_they_boot_and_again_before_upload(self):
        text = (ROOT/"docs/releasing.md").read_text()
        checklist = text[text.index("## Release checklist"):text.index("## GitHub settings")]
        steps = {int(n): title for n, title in re.findall(r"^(\d+)\. \*\*(.+?)\*\*", checklist, re.M)}
        order = {title: n for n, title in steps.items()}
        prepare, check = order["Prepare the upload folder."], order["Check the upload folder."]
        gates, recheck = order["Boot gates."], order["Recheck before upload."]
        publish = order["Tag and publish."]
        self.assertLess(order["Build every format for both profiles."], order["Check the originals."])
        self.assertTrue(order["Check the originals."] < prepare < check < gates < recheck < publish)
        body = lambda n: checklist[checklist.index(f"\n{n}. **"):checklist.index(f"\n{n+1}. **")]
        self.assertIn("tools/verify-release --strict STAGING", body(check))
        self.assertIn("join each ISO from the staged parts", " ".join(body(check).split()))
        self.assertIn("tools/verify-release --strict STAGING", body(recheck))
        # The gates boot what step 9 joined, and name no later step.
        gate_text = " ".join(body(gates).split())
        self.assertIn("the ISO joined in step 9, installed onto a new blank virtual disk", gate_text)
        self.assertNotRegex(gate_text, r"step 1[0-9]")
        # Two lists: required for this release, and broader checks that are only claimed when run.
        required = gate_text.index("Required before tagging.")
        additional = gate_text.index("Additional qualification, when time allows.")
        self.assertLess(required, additional)
        must, may = gate_text[required:additional], gate_text[additional:]
        # Required: the six amd64 downloads, each booted once on KVM with one planned reboot.
        self.assertIn("The six amd64 downloads.** Boot each of these once on a `linux/amd64` host with KVM, "
                      "for Developer and for Minimal", must)
        downloads = re.findall(r"- the (QCOW2 disk|amd64 Docker archive|ISO joined in step 9)", must)
        self.assertEqual(downloads, ["QCOW2 disk", "amd64 Docker archive", "ISO joined in step 9"])
        self.assertIn("booted from that disk alone", must)
        self.assertIn("run `sudo reboot` once from inside the guest", must)
        # Only the starter's downloads repeat the start command; the installed ISO keeps its console.
        self.assertIn("For the QCOW2 disk and the Docker archive, reconnect with the same start command", must)
        self.assertIn("For the installed ISO, leave the `vm.installer` console running", must)
        self.assertIn("(distribution.md#private-ssh-access) command for that state folder", must)
        self.assertNotIn("reconnect with the same start command, and", must)
        for check in ("ready unattended", "Minimal 2 vCPUs and 8 GiB, Developer 4 vCPUs and 16 GiB",
                      "SSH stays closed", "accepts only the operator key", "`sudo -n id -u` prints 0",
                      "including automatic security updates", "DNS, HTTPS and time", "On Developer `npm ping`",
                      "all five CLIs and the bundled skills", "across the reboot", "stops cleanly",
                      "Docker publishes no port"):
            self.assertIn(check, must)
        # Everything broader is additional only: never required for this alpha.
        for broader in ("runner-arm64", "restore", "Q1 to Q8", "private-cache", "preinstalled", "NoCloud",
                        "linux-run", "Tailscale", "security-update", "orcaos add", "docker stop"):
            self.assertNotIn(broader, must, broader)
            self.assertIn(broader, may, broader)
        self.assertIn("claim only what was run and passed, and name what was not run", may)
        # Tagging needs the required list only, and notes that name what was not run.
        tag = " ".join(body(publish).split())
        self.assertIn("Only after every required check in step 10 and every check in steps 6, 9 and 11 passed", tag)
        self.assertIn("name explicitly what was not run: at least the two runner-arm64 Docker archives that were "
                      "not booted and the backup and restore checks, if they were not run, and every other item "
                      "of the additional list that was not run", tag)
        # The pin check proves availability only, and says how.
        pins = " ".join(body(3).split())
        self.assertIn("The pin tool checks availability only", pins)
        self.assertIn("still lists the pinned name and digest", pins)
        self.assertIn("does not verify that signature", pins)

    def test_the_readme_kit_check_selects_only_the_exact_file(self):
        readme = (ROOT/"README.md").read_text()
        command = next(line for line in readme.splitlines() if line.startswith("awk ") and "SHA256SUMS" in line)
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
