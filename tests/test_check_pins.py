"""tools/check-pins: which URLs it asks for and what counts as downloadable."""
import json
import unittest
from unittest import mock

from tests.support import ROOT, load_script

pins = load_script("check-pins", "tools")


class CheckPins(unittest.TestCase):
    def test_every_lock_entry_is_checked(self):
        work = list(pins.checks(["amd64", "arm64"], {"apt", "vendor", "tailscale", "images", "media"}))
        expected = 0
        for arch in ("amd64", "arm64"):
            expected += len(json.loads((ROOT/"locks"/arch/"apt.json").read_text()))
            expected += len(json.loads((ROOT/"locks"/arch/"vendor.json").read_text()))
            expected += 3  # Tailscale, cloud image, installer media
        self.assertEqual(len(work), expected)

    def test_apt_falls_back_to_the_dated_snapshot(self):
        asked = []

        def request(url, **_):
            asked.append(url)
            if "snapshot.ubuntu.com" not in url:
                raise pins.Missing("HTTP 404")
            return 1234, b""

        with mock.patch.object(pins, "request", request):
            pins.apt("amd64", "x", "pool/main/x/x_1_all.deb", "1234")
        self.assertEqual(len(asked), 2)
        self.assertTrue(asked[0].startswith("https://archive.ubuntu.com/ubuntu/pool/"))
        self.assertIn("snapshot.ubuntu.com/ubuntu/", asked[1])

    def test_a_different_size_at_every_source_is_reported(self):
        with mock.patch.object(pins, "request", lambda url, **_: (99, b"")):
            with self.assertRaisesRegex(pins.Missing, "size 99, locked 1234.*size 99, locked 1234"):
                pins.apt("amd64", "x", "pool/main/x/x_1_all.deb", "1234")

    def test_media_needs_its_digest_in_the_signed_sums(self):
        body = b"abc *other.iso\n"
        with mock.patch.object(pins, "request", lambda url, first=True, **_: (1, body)):
            with self.assertRaisesRegex(pins.Missing, "no longer lists"):
                pins.listed("https://example.invalid/", "x.iso", "abc")
            pins.listed("https://example.invalid/", "other.iso", "abc")

    def test_main_reports_each_missing_pin_and_fails(self):
        def request(url, **_):
            raise pins.Missing("HTTP 404")
        with mock.patch.object(pins, "request", request), \
                mock.patch("sys.stdout") as out:
            code = pins.main(["--arch", "amd64", "--only", "tailscale"])
        self.assertEqual(code, 1)
        printed = "".join(c.args[0] for c in out.write.call_args_list)
        self.assertIn("NOT DOWNLOADABLE tailscale amd64", printed)


class Reply:
    """What urllib's opener returns for a one-byte range request."""
    def __init__(self, status, headers):
        self.status, self.headers = status, headers

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SizeFromServer(unittest.TestCase):
    """tools/check-pins main() with the real request() and only the network replaced."""

    def run_main(self, headers, status=200):
        tailscale = json.loads((ROOT/"locks/tailscale.json").read_text())["amd64"]
        asked = []

        def fake_open(req, timeout):
            asked.append(req.full_url)
            return Reply(status, {k: v.format(size=tailscale["size"]) for k, v in headers.items()})
        with mock.patch.object(pins.OPEN, "open", fake_open), mock.patch("sys.stdout") as out:
            code = pins.main(["--arch", "amd64", "--only", "tailscale"])
        self.assertEqual(asked, [tailscale["url"]])
        return code, "".join(c.args[0] for c in out.write.call_args_list)

    def test_a_server_that_reports_no_size_fails(self):
        code, printed = self.run_main({})
        self.assertEqual(code, 1)
        self.assertIn("size unknown", printed)

    def test_the_locked_size_passes_and_the_summary_says_what_was_checked(self):
        for headers, status in (({"Content-Range": "bytes 0-0/{size}"}, 206), ({"Content-Length": "{size}"}, 200)):
            code, printed = self.run_main(headers, status)
            self.assertEqual(code, 0, printed)
            self.assertIn("1 of 1 pins downloadable (availability and size only", printed)

    def test_docs_do_not_claim_the_checker_authenticates(self):
        text = (ROOT/"UPDATING.md").read_text()
        self.assertIn("does not verify the signature", text)
        self.assertNotIn("signed `SHA256SUMS` still", text)


if __name__ == "__main__":
    unittest.main()
