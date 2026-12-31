import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

with mock.patch.object(Path, "read_text", return_value="guest-boot"):
    from orcaos import desktop
    from orcaos.desktop import adapter


class DesktopRecovery(unittest.TestCase):
    def test_only_shortcuts_for_missing_programs_are_removed(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root/"rc.xml"
            source.write_text('<openbox_config xmlns="urn:openbox"><keyboard>'
                              '<keybind key="Print"><action><command>scrot</command></action></keybind>'
                              '<keybind key="A-Print"><action><command>custom</command></action></keybind>'
                              '<keybind key="W-e"><action><command>kfmclient openProfile</command></action></keybind>'
                              '</keyboard></openbox_config>')
            with mock.patch.object(desktop.shutil, "which", side_effect=lambda name:name=="kfmclient"):
                env = desktop.openbox_env(root, source)
            self.assertEqual(env["XDG_CONFIG_DIRS"].split(":")[0], str(root))
            keys = ET.parse(root/"openbox/rc.xml").findall(".//{*}keybind")
            self.assertEqual([key.get("key") for key in keys], ["A-Print", "W-e"])
            self.assertIn("scrot", source.read_text())

    def test_slow_broker_reconnects_without_replaying_an_action(self):
        with mock.patch.object(desktop, "run"), mock.patch.object(desktop.socket, "socket") as socket, \
                mock.patch.object(desktop.time, "sleep"):
            client = socket.return_value.__enter__.return_value
            client.connect.side_effect = [FileNotFoundError(), ConnectionRefusedError(), None]
            client.recv.side_effect = ConnectionResetError()
            with self.assertRaises(ConnectionResetError):
                desktop.request("exec")
            client.sendall.assert_called_once_with(b"exec")

    def test_mcp_announces_a_replacement_and_keeps_the_display_result(self):
        lease = dict(id="desk",number=20,generation="a",worktree="b")
        terms = {"term":dict(incarnationId="a",worktreeId="b",connected=True)}
        with mock.patch.multiple(desktop, inventory=lambda:terms, desktop_up=lambda item:False,
                                 stop=mock.Mock(), start=mock.Mock()):
            desktop.observe({"term":lease}, 30)
        request = dict(id=1,method="tools/call",params=dict(name="start"))
        stdin = mock.Mock(buffer=io.BytesIO(json.dumps(request).encode()+b"\n"))
        with mock.patch.multiple(adapter, require_desktop=mock.Mock(), desktop_request=lambda action:lease), \
                mock.patch.object(adapter.sys, "stdin", stdin), mock.patch.object(adapter.sys, "stdout", io.StringIO()) as out:
            adapter.mcp()
        content = json.loads(out.getvalue())["result"]["content"]
        self.assertEqual([item["text"] for item in content], [desktop.REPLACED, ":20\n"])
