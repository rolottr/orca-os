"""Short-lived Xlib client. A lost X connection must never exit the MCP server."""
import ctypes as c
import json
import re
import select
import subprocess as sp
import sys
import time

# The fifth keysym marks temporary slots even if a previous writer was killed.
MARK = 0x10004F43
SETTLE = .2


class Stopped(Exception):
    pass


class Screen:
    def __init__(self):
        self.x = x = c.CDLL("libX11.so.6")
        self.test = c.CDLL("libXtst.so.6")
        x.XOpenDisplay.restype = c.c_void_p
        x.XDefaultRootWindow.restype = c.c_ulong
        x.XKeysymToKeycode.restype = c.c_ubyte
        x.XGetKeyboardMapping.restype = c.POINTER(c.c_ulong)
        self.display = c.c_void_p(x.XOpenDisplay(None))
        if not self.display:
            raise OSError("No display")
        self.root = c.c_ulong(x.XDefaultRootWindow(self.display))

    def wait_release(self, button):
        windows = [c.c_ulong(), c.c_ulong()]
        places = [c.c_int() for _ in range(4)]
        mask = c.c_uint()
        while self.x.XQueryPointer(self.display, self.root, *map(c.byref, (*windows, *places, mask))):
            if not mask.value & (1 << (7 + button)):
                return
            time.sleep(.01)
        raise OSError("Pointer left the display")

    def shortcut(self, keys):
        # xdotool can infer Alt from duplicate function-key symbols.
        def code(match):
            symbol = self.x.XStringToKeysym(match[0].encode("ascii"))
            number = self.x.XKeysymToKeycode(self.display, symbol)
            if not number:
                raise ValueError("Unmapped shortcut")
            return str(number)
        return re.sub(r"\b(?:F\d+|KP_(?:Add|Divide|Multiply|Subtract))\b", code, keys)

    def watch_escape(self):
        escape = self.x.XKeysymToKeycode(self.display, 0xFF1B)
        if not escape:
            raise OSError("No Escape key")
        # Grab just Escape with any modifiers, asynchronously, for this client only.
        self.x.XGrabKey(self.display, escape, 1 << 15, self.root, 0, 1, 1)
        self.x.XSync(self.display, 0)

    def check(self):
        event = (c.c_long * 24)()
        if select.select([0], [], [], 0)[0] or self.x.XCheckTypedEvent(self.display, 2, c.byref(event)):
            raise Stopped

    def slots(self):
        low, high, width = c.c_int(), c.c_int(), c.c_int()
        self.x.XDisplayKeycodes(self.display, c.byref(low), c.byref(high))
        count = high.value-low.value+1
        table = self.x.XGetKeyboardMapping(self.display, low.value, count, c.byref(width))
        if not table:
            raise OSError("Cannot read keyboard mapping")
        try:
            rows = {low.value+i: table[i*width.value:(i+1)*width.value] for i in range(count)}
            return ([code for code, row in rows.items() if row[4:5] == [MARK]],
                    [code for code, row in rows.items() if not any(row)])
        finally:
            self.x.XFree(table)

    def assign(self, code, char):
        symbol = ord(char) if char else 0
        if symbol > 255:
            symbol |= 0x01000000
        row = (c.c_ulong * 5)(symbol, symbol, symbol, symbol, MARK if char else 0)
        self.x.XChangeKeyboardMapping(self.display, code, len(row), row, 1)

    def settle(self):
        self.sync()
        time.sleep(SETTLE)

    def sync(self):
        self.x.XSync(self.display, 0)

    def press(self, code):
        self.test.XTestFakeKeyEvent(self.display, code, 1, 0)
        self.test.XTestFakeKeyEvent(self.display, code, 0, 6)
        self.x.XFlush(self.display)
        time.sleep(.012)

    def ascii(self, text):
        if text in ("\r", "\t"):
            sp.run(["xdotool", "key", "Return" if text == "\r" else "Tab"], check=True, timeout=5)
        else:
            sp.run(["xdotool", "type", "--delay", "12", "--file", "-"],
                   input=text.encode("ascii"), check=True, timeout=5)


def type_text(screen, text):
    text = text.replace("\r\n", "\n").replace("\n", "\r")
    screen.watch_escape()
    borrowed, empty = screen.slots() if not text.isascii() else ([], [])
    codes = borrowed + empty
    used = len(borrowed)
    pos = 0
    try:
        while pos < len(text):
            screen.check()
            mapped = {}
            end = pos
            while end < len(text):
                char = text[end]
                if not char.isascii() and char not in mapped:
                    if len(mapped) == len(codes):
                        break
                    mapped[char] = codes[len(mapped)]
                end += 1
            if end == pos:
                raise OSError("No spare keycodes")
            if mapped:
                used = max(used, len(mapped))
                for char, code in mapped.items():
                    screen.assign(code, char)
                screen.settle()
            try:
                while pos < end:
                    screen.check()
                    char = text[pos]
                    if char in mapped:
                        screen.press(mapped[char])
                        pos += 1
                    else:
                        # Keep Return separate so a stop never submits a partial line.
                        limit = pos+1
                        if char not in "\r\t":
                            while limit < min(end, pos+12) and text[limit].isascii() and text[limit] not in "\r\t":
                                limit += 1
                        screen.ascii(text[pos:limit])
                        pos = limit
            finally:
                if mapped:
                    screen.settle()
        screen.check()
    finally:
        for code in codes[:used]:
            screen.assign(code, None)
        if used:
            screen.sync()


if __name__ == "__main__":
    try:
        display = Screen()
        if sys.argv[1] == "type":
            type_text(display, json.loads(sys.stdin.buffer.readline()))
        elif sys.argv[1] == "shortcut":
            print(display.shortcut(sys.argv[2]))
        else:
            display.wait_release(int(sys.argv[1]))
    except Stopped:
        sys.exit(2)
