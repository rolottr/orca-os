"""Orca Server output goes to a private, size-limited, redacted log (finding 22)."""
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest
from unittest import mock

from tests.support import load_script

server = load_script("server", folder="guest")


class Redact(unittest.TestCase):
    def clean(self, text):
        return server.redact(text.encode()).decode()

    def test_secrets_are_removed(self):
        samples = {
            "auth ok token=abc123def456": "abc123def456",
            'config {"accessToken": "s3cr3t-value"}': "s3cr3t-value",
            "Authorization: Bearer abc.def.ghi": "abc.def.ghi",
            "password=hunter2 next": "hunter2",
            "open https://relay.example/pair?code=XYZ123&id=7 now": "XYZ123",
            "fetch https://user:pw@host.example/x": "user:pw",
            "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl": "eyJhbGciOiJIUzI1NiJ9",
            "account person@example.com signed in": "person@example.com",
            "key material QWxhZGRpbjpvcGVuIHNlc2FtZQ0123456789abcdef": "QWxhZGRpbjpvcGVuIHNlc2FtZQ0123456789abcdef",
            "pairingCode: 4471-9920": "4471-9920",
            # Review finding 18: forms that survived before.
            "password='CANARY1'": "CANARY1",
            "Cookie: a=foo; b=CANARY2": "CANARY2",
            'password="foo CANARY3"': "CANARY3",
            "open https://example.invalid/#code=CANARY4": "CANARY4",
            "open https://example.invalid/pair/CANARY5 now": "CANARY5",
            "Set-Cookie: sid=CANARY6; Path=/; HttpOnly": "CANARY6",
            "Authorization: Token CANARY7 extra": "CANARY7",
            "x-api-key: CANARY8": "CANARY8",
            "{'secret': 'two words CANARY9'}": "CANARY9",
        }
        for line, secret in samples.items():
            self.assertNotIn(secret, self.clean(line), line)

    def test_escaped_quotes_and_nested_json_never_end_a_secret_early(self):
        samples = (
            r'{"password":"foo\"CANARY1"}',
            r'{"body":"{\"password\":\"CANARY2\",\"user\":\"bob\"}"}',
            r'{"outer":"{\"inner\":\"{\\\"token\\\":\\\"CANARY3\\\"}\"}"}',
            r"{'secret': 'it\'s CANARY4'}",
            r'apiKey=\"CANARY5\" next',
            r'{"password":"CANARY6 \\\" still the password\\\\","user":"bob"}',
            r'{"accessToken":"unterminated CANARY7',
        )
        for line in samples:
            self.assertNotIn("CANARY", self.clean(line), line)
        # The structure around a removed value stays readable.
        self.assertEqual(self.clean(r'{"body":"{\"password\":\"x\",\"user\":\"bob\"}"}'),
                         r'{"body":"{\"password\":\"[redacted]\",\"user\":\"bob\"}"}')
        # A value that ends with an escaped backslash ends at its real closing quote.
        self.assertEqual(self.clean(r'{"password":"a\\","user":"bob"}'), r'{"password":"[redacted]","user":"bob"}')

    def test_nested_json_with_an_escaped_quote_at_any_depth(self):
        """A secret holding a quote, serialized into JSON strings once, twice and three times."""
        import json
        for secret in ('first"CANARY', 'first\\"CANARY', 'CANARY ends in a backslash\\', 'a\\\\"b"CANARY'):
            line = json.dumps({"password": secret, "user": "bob"})
            for depth in range(4):
                with self.subTest(secret=secret, depth=depth):
                    clean = self.clean(line)
                    self.assertNotIn("CANARY", clean)
                    # The user field after the secret is kept, so the value ended where it should.
                    self.assertIn("bob", clean)
                line = json.dumps({"body": line})
        # Cut inside a nested value: the rest of the line goes.
        line = json.dumps({"body": json.dumps({"password": 'first"CANARY and more'})})
        cut = line[:line.index("CANARY")+10]
        self.assertIn("CANARY", cut)
        self.assertNotIn("CANARY", self.clean(cut))

    def test_addresses_are_removed_except_loopback(self):
        out = self.clean("peer 192.168.1.20 via 10.0.2.15 and 100.64.0.7 and fd7a:115c:a1e0::1 and 2001:db8::5")
        for value in ("192.168.1.20", "10.0.2.15", "100.64.0.7", "fd7a:115c:a1e0::1", "2001:db8::5"):
            self.assertNotIn(value, out)
        self.assertEqual(out.count("[address]"), 5)
        kept = "listening on 127.0.0.1:6768 and [::1]:6768 and 0.0.0.0 at 12:34:56 mac 02:00:00:00:00:01"
        self.assertEqual(self.clean(kept), kept)

    def test_useful_text_is_kept(self):
        for line in ("orcad: failed to start: EADDRINUSE 127.0.0.1:6768",
                     "exit code: 1 after 3 tokens",
                     "loaded /opt/orcaos/current/bin/orca-ide/0123456789abcdef0123456789abcdef/x.js",
                     "orca-ide 1.4.314 ready",
                     "GET /api/status 200 in 12 ms",
                     "pairing started, waiting for the phone"):
            self.assertEqual(self.clean(line), line)


class Writer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.path = self.home/"state"/"orcaos"/"server.log"

    def run_lines(self, data, limit=server.LIMIT):
        log = server.Log(self.path, limit=limit, base=self.home)
        with mock.patch.object(server.syslog, "syslog") as syslog:
            server.diagnose(io.BytesIO(data), log)
        return syslog

    def test_private_file_and_folder(self):
        old = os.umask(0o022)
        try:
            syslog = self.run_lines(b"orcad: failed to start: EADDRINUSE\nsecond token=abc\n")
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        lines = self.path.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].endswith("orcad: failed to start: EADDRINUSE"))
        self.assertTrue(lines[1].endswith("second token=[redacted]"))
        categories = sorted(call.args[1] for call in syslog.call_args_list)
        self.assertEqual(categories, ["ORCAOS SERVER address-in-use", "ORCAOS SERVER startup-failed"])

    def test_rotates_once_and_stays_bounded(self):
        self.run_lines(b"".join(b"line %05d %s\n" % (n, b"x"*80) for n in range(400)), limit=8192)
        older = self.path.with_name("server.log.1")
        self.assertLessEqual(self.path.stat().st_size, 8192)
        self.assertLessEqual(older.stat().st_size, 8192)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["server.log", "server.log.1"])
        self.assertIn("line 00399", self.path.read_text())

    def test_long_line_is_cut_without_a_partial_secret(self):
        secret = b"A1"*40
        self.run_lines(b"x "*(server.LINE//2-10)+secret+b"\nnext\n")
        text = self.path.read_text()
        self.assertNotIn("A1A1", text)
        self.assertIn("[cut]", text)
        self.assertTrue(text.splitlines()[1].endswith("next"))

    def test_key_blocks_are_hidden_across_lines_and_read_boundaries(self):
        begin = b"-----BEGIN OPENSSH PRIVATE KEY-----"
        end = begin.replace(b"BEGIN", b"END")
        self.run_lines(b"before\n" + b"x"*(server.LINE-8) + begin + b"\nCANARY\n" + end +
                       b"\nafter\n" + begin + b"CANARY" + end + b"\nvisible\n" + begin + b"\nCANARY\n")
        text = self.path.read_text()
        self.assertNotIn("CANARY", text)
        self.assertNotIn("PRIVATE KEY", text)
        for word in ("before", "after", "visible"):
            self.assertIn(word, text)

    def test_a_secret_cut_inside_its_quotes_is_removed_to_the_cut(self):
        # The line is longer than LINE. The kept part ends inside the quoted value.
        line = b"x "*(server.LINE//2-20) + b'{"password":"CANARY1 two words ' + b"y"*200 + b' CANARY2"}\nnext\n'
        self.run_lines(line)
        text = self.path.read_text()
        self.assertNotIn("CANARY", text)
        self.assertIn('"password":"[redacted]', text)
        self.assertTrue(text.splitlines()[1].endswith("next"))

    def test_nested_json_with_an_escaped_quote_reaches_the_log_redacted(self):
        import json
        nested = json.dumps({"body": json.dumps({"body": json.dumps({"password": 'first"CANARY1'})})})
        cut = b"x "*(server.LINE//2-20) + json.dumps({"body": json.dumps({"token": 'a"CANARY2 '+"y"*300})}).encode()
        self.run_lines(nested.encode()+b"\n"+cut+b"\nnext\n")
        text = self.path.read_text()
        self.assertNotIn("CANARY", text)
        self.assertEqual(len(text.splitlines()), 3)
        self.assertTrue(text.splitlines()[2].endswith("next"))

    def test_symlink_is_refused_and_output_still_drains(self):
        self.path.parent.mkdir(parents=True)
        target = self.path.parent/"elsewhere"
        self.path.symlink_to(target)
        stream = io.BytesIO(b"one\n"*1000)
        server.diagnose(stream, server.Log(self.path, base=self.home))
        self.assertFalse(target.exists())
        self.assertEqual(stream.read(), b"")

    def drained(self, path=None, base=None):
        stream = io.BytesIO(b"one token=abc\n"*1000)
        server.diagnose(stream, server.Log(path or self.path, base=base or self.home))
        self.assertEqual(stream.read(), b"")

    def test_special_files_hard_links_and_linked_folders_are_never_written(self):
        # Review finding 18: a FIFO blocked the writer, and links in the folder path were followed.
        self.path.parent.mkdir(parents=True)
        os.mkfifo(self.path)
        started = time.monotonic()
        self.drained()
        self.assertLess(time.monotonic()-started, 5)
        self.path.unlink()
        outside = self.home/"outside"
        outside.write_text("keep\n")
        os.link(outside, self.path)
        self.drained()
        self.assertEqual(outside.read_text(), "keep\n")
        self.path.unlink()
        # A linked parent folder: the log would land outside the private folder.
        elsewhere = self.home/"elsewhere"
        elsewhere.mkdir()
        os.rmdir(self.path.parent)
        self.path.parent.symlink_to(elsewhere)
        self.drained()
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_an_existing_open_folder_is_made_private(self):
        self.path.parent.mkdir(parents=True, mode=0o755)
        os.chmod(self.path.parent, 0o755)
        self.path.write_text("")
        os.chmod(self.path, 0o644)
        self.run_lines(b"hello\n")
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertIn("hello", self.path.read_text())

    def test_a_failing_syslog_or_writer_keeps_draining(self):
        stream = io.BytesIO(b"orcad: failed to start: x\n"*100)

        class Broken:
            def write(self, data):
                raise RuntimeError("broken")
        with mock.patch.object(server.syslog, "syslog", side_effect=OSError):
            server.diagnose(stream, Broken())
        self.assertEqual(stream.read(), b"")


class Entry(unittest.TestCase):
    """guest/server as the service runs it: wrap a program, keep its exit status,
    log its output privately (review finding 18)."""

    def test_wraps_the_program_and_logs_redacted_output(self):
        import subprocess as sp
        import sys
        with tempfile.TemporaryDirectory() as home:
            script = ("printf 'start\\npassword=\"two CANARY\"\\nCookie: a=1; b=CANARY\\n' >&2; "
                      "printf '%s\\n' \"$NESTED\" >&2; exit 3")
            nested = json.dumps({"body": json.dumps({"password": 'first"CANARY'})})
            code = sp.run([sys.executable, "-B", str(Path(server.__file__)), "/bin/sh", "-c", script],
                          env=dict(os.environ, HOME=home, NESTED=nested), timeout=30).returncode
            self.assertEqual(code, 3)
            log = Path(home)/".local/state/orcaos/server.log"
            for _ in range(100):
                if log.exists() and "body" in log.read_text():
                    break
                time.sleep(0.05)
            text = log.read_text()
            self.assertIn("start", text)
            self.assertNotIn("CANARY", text)
            self.assertEqual(stat.S_IMODE(log.parent.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
