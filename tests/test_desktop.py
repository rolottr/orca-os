import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

with mock.patch.object(Path, "read_text", return_value="guest-boot"):
    from orcaos import desktop
    from orcaos.desktop import adapter, controls, x11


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
            config = ET.parse(root/"openbox/rc.xml")
            self.assertEqual(config.findtext(".//{*}rebindOnMappingNotify"), "no")
            keys = config.findall(".//{*}keybind")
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


class Keyboard(unittest.TestCase):
    def test_unicode_reuses_interrupted_slots_and_releases_them_after_typing(self):
        screen = mock.Mock()
        screen.slots.return_value = ([8,97],[])
        x11.type_text(screen,"éЖa🚀\r\n\nz")
        self.assertEqual(screen.assign.call_args_list, [
            mock.call(8,"é"), mock.call(97,"Ж"), mock.call(8,"🚀"),
            mock.call(8,None), mock.call(97,None)])
        self.assertEqual(screen.press.call_args_list,[mock.call(8),mock.call(97),mock.call(8)])
        self.assertEqual(screen.ascii.call_args_list,[mock.call("a"),mock.call("\r"),mock.call("\r"),mock.call("z")])

    def test_x11_encoding_marks_only_temporary_slots(self):
        screen = object.__new__(x11.Screen)
        screen.x, screen.display = mock.Mock(), None
        for char, symbol in [("é",233),("Ж",0x01000416),("🚀",0x0101F680),(None,0)]:
            screen.assign(42,char)
            row = screen.x.XChangeKeyboardMapping.call_args.args[3]
            self.assertEqual(list(row),[symbol]*4+[x11.MARK if char else 0])

    def test_escape_between_chunks_cannot_submit_a_partial_line(self):
        screen = mock.Mock()
        screen.slots.return_value = ([8],[])
        def stop(text):
            screen.check.side_effect = x11.Stopped
        screen.ascii.side_effect = stop
        with self.assertRaises(x11.Stopped):
            x11.type_text(screen,"édo something\n")
        screen.ascii.assert_called_once_with("do something")
        self.assertEqual(screen.assign.call_args_list[-1],mock.call(8,None))
        self.assertEqual(screen.settle.call_count,2)


class NativeInput(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.directory = base/"desk"
        self.directory.mkdir()
        (self.directory/"auth").touch()
        self.target = self.directory/"input-target"
        self.target.write_text("first")
        self.paths = [base/"socket",base/"lock"]
        for path in self.paths:
            path.touch()
        self.lease = dict(id="desk",number=20,xfiles=[desktop.fingerprint(p) for p in self.paths])
        patch = mock.patch.multiple(controls, BASE=base, xfiles=lambda n:self.paths)
        patch.start()
        self.addCleanup(patch.stop)

    def test_display_reuse_and_stale_target_refuse_input_before_any_x_tool(self):
        with mock.patch.object(controls.sp,"run") as run:
            with self.assertRaises(controls.Refused):
                controls.perform(self.lease,"key",dict(target="old",keys="Return"))
            self.paths[0].rename(self.directory/"old")
            self.paths[0].touch()
            with self.assertRaises(controls.Refused):
                controls.perform(self.lease,"click",dict(target="first",x=2,y=3))
            run.assert_not_called()

    def test_display_loss_stops_the_writer_and_invalidates_the_next_key(self):
        def replace(environment,text,check):
            self.paths[1].unlink()
            check()
        with mock.patch.object(controls,"type_text",replace), self.assertRaises(controls.Refused):
            controls.perform(self.lease,"type_text",dict(target="first",text="first\nsecond"))
        self.assertNotEqual(self.target.read_text(),"first")

    def test_cancel_invalidates_a_waiting_key_and_click(self):
        def cancel(environment,text,check):
            controls.perform(self.lease,"cancel",{})
            check()
        with mock.patch.object(controls,"type_text",cancel), mock.patch.object(controls.sp,"run") as run:
            with self.assertRaises(controls.Refused):
                controls.perform(self.lease,"type_text",dict(target="first",text="a\n"))
            for name in ("click","key"):
                with self.assertRaises(controls.Refused):
                    controls.perform(self.lease,name,dict(target="first"))
            run.assert_not_called()

    def test_drag_validates_coordinates_and_releases_on_failure(self):
        with self.assertRaises(ValueError):
            controls.arguments("drag",["first","0","1","-1","9"],cli=True)
        args = controls.arguments("drag",["first","10","4","0","0"],cli=True)
        run = mock.Mock(side_effect=[subprocess.CalledProcessError(1,"xdotool"),""])
        with self.assertRaises(subprocess.CalledProcessError):
            controls.pointer(run,"drag",args)
        self.assertNotIn("-1",run.call_args_list[0].args)
        run.assert_called_with("xdotool","mouseup","1",release=True)

    def test_windows_outputs_one_row_per_window(self):
        run = mock.Mock(side_effect=["window id # 0x31","a\nb",
                        "  Absolute upper-left X:  -1\n  Absolute upper-left Y:  2\n  Width: 32\n  Height: 20"])
        self.assertEqual(controls.windows(run),"0x31 -1 2 32 20 a b")

    def test_mcp_cancel_is_read_while_typing_and_skips_queued_return(self):
        started = threading.Event()
        def fake(lease,name,args,cancelled):
            started.set()
            if cancelled.wait(3):
                raise controls.Refused("Stopped")
            return "finished"
        def messages():
            yield dict(id=1,method="tools/call",params=dict(name="type_text",arguments=dict(target="first",text="a")))
            self.assertTrue(started.wait(3))
            yield dict(id=2,method="tools/call",params=dict(name="key",arguments=dict(target="first",keys="Return")))
            yield dict(method="notifications/cancelled",params=dict(requestId=1))
        lines = iter(json.dumps(message).encode()+b"\n" for message in messages())
        stdin = mock.Mock()
        stdin.buffer.readline.side_effect = lambda limit:next(lines,b"")
        with mock.patch.multiple(adapter,require_desktop=mock.Mock(),desktop_request=lambda action:self.lease), \
                mock.patch.object(controls,"perform",side_effect=fake) as perform, \
                mock.patch.object(adapter.sys,"stdin",stdin), mock.patch.object(adapter.sys,"stdout",io.StringIO()) as out:
            adapter.mcp()
        self.assertEqual(perform.call_count,1)
        self.assertEqual([json.loads(line)["result"]["isError"] for line in out.getvalue().splitlines()],[True,True])
