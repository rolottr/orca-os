"""Error codes come with a plain sentence and a next step (finding 21)."""
import io
from pathlib import Path
import re
import unittest
from unittest import mock

from orcaos import console, errors

ROOT = Path(__file__).resolve().parents[1]
# Modules whose codes reach people through orcaos, first boot, Tailscale,
# snapshots and bin/orcaos-vm. Each of their codes needs its own entry.
USER_FACING = ("orcaos/cli.py", "orcaos/channel.py", "orcaos/recovery.py", "orcaos/transaction.py", "orcaos/packages.py",
               "orcaos/checkpoint.py", "orcaos/profile.py", "orcaos/common.py", "orcaos/access.py",
               "orcaos/modules/__init__.py", "orcaos/modules/tailscale.py", "vm/firstboot.py",
               "vm/acquire.py", "vm/run.py")
CODE = r"\"([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*)\""
RAISED = re.compile(r"(?:require\([^\n]*,|raise ValueError\()\s*"+CODE+r"\)|^\s+"+CODE+r"\)$", re.M)
LITERAL = re.compile(CODE)


def raised(path):
    return {"".join(found) for found in RAISED.findall((ROOT/path).read_text())}


def shipped():
    for folder in ("orcaos", "vm", "stick"):
        for path in (ROOT/folder).rglob("*.py"):
            if not path.name.startswith("test_"):
                yield path.relative_to(ROOT)


class Explain(unittest.TestCase):
    def test_user_facing_codes_have_their_own_entry(self):
        missing = {f"{path}: {name}" for path in USER_FACING for name in raised(path)
                   if name not in errors.MESSAGES}
        self.assertEqual(missing, set())

    def test_every_entry_is_a_code_the_code_uses(self):
        used = set()
        for path in [*shipped(), *(ROOT/"bin").iterdir()]:
            if path.name != "errors.py":
                used |= set(LITERAL.findall((ROOT/path).read_text()))
        self.assertEqual(set(errors.MESSAGES)-used, set())

    def test_every_entry_reads_as_sentences(self):
        for name, (sentence, step) in errors.MESSAGES.items():
            for value in (sentence, step):
                self.assertTrue(value[:1].isupper() and value.endswith("."), (name, value))
                self.assertNotRegex(value, r"\b(?:G-B\d|Q\d)\b")

    def test_unknown_codes_fall_back_by_family_then_default(self):
        self.assertEqual(errors.explain("APT-SOMETHING-NEW"), dict(errors.FAMILIES)["APT-"])
        self.assertEqual(errors.explain("BRAND-NEW-CODE"), errors.DEFAULT)

    def test_sentences_pass_through(self):
        for value in ("Run orcaos doctor.", "invalid literal for int()", "", "OK"):
            self.assertIsNone(errors.explain(value))
            self.assertEqual(errors.text(value), value)
            self.assertEqual(errors.fields(value), {})

    def test_text_keeps_the_code(self):
        message = errors.text(ValueError("STALE-PLAN"))
        self.assertTrue(message.startswith("STALE-PLAN: The OrcaOS state changed"))
        self.assertIn(" Next: Run the same command again", message)
        self.assertEqual(set(errors.fields("SPACE")), {"message", "next_step"})


class Console(unittest.TestCase):
    def test_details_and_first_message_explain_the_code(self):
        lines = console.details("checking the disk", "ROOT-DISK", ValueError("ROOT-DISK"))
        self.assertIn("Meaning: "+errors.MESSAGES["ROOT-DISK"][0], lines)
        self.assertIn("Next: "+errors.MESSAGES["ROOT-DISK"][1], lines)
        out = io.StringIO()
        with mock.patch.object(console, "record"), mock.patch("sys.stdout", out), \
                mock.patch.object(console.select, "select", return_value=([], [], [])):
            self.assertFalse(console.recover("checking the disk", "ROOT-DISK", ValueError("ROOT-DISK"),
                                             stream=io.StringIO(), wait=1))
        self.assertIn("OrcaOS ROOT-DISK: The guest did not boot from the expected first disk.", out.getvalue())


if __name__ == "__main__":
    unittest.main()
