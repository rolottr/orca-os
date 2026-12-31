"""Native input for a broker-authorized desktop lease."""
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import sys
import tempfile
import time

from . import BASE, env, fingerprint, xfiles
from ..common import atomic, require

HELPER = str(Path(__file__).with_name("x11.py"))
BUTTONS = {"left": "1", "middle": "2", "right": "3"}
TARGET = dict(type="string", description="Current target from windows")
COORD = dict(type="integer", minimum=0, maximum=32767)
TOOLS = {
    "windows": ("List the target and window rows (id, x, y, width, height, title).", {}),
    "type_text": ("Type into the focused window. A newline presses Return.",
                  dict(target=TARGET, text=dict(type="string", minLength=1, maxLength=16384))),
    "key": ("Press one shortcut or a sequence such as ctrl+a BackSpace. Escape interrupts typing.",
            dict(target=TARGET, keys=dict(type="string", minLength=1, maxLength=256))),
    "move": ("Move the pointer.", dict(target=TARGET, x=COORD, y=COORD)),
    "click": ("Click at a position.", dict(target=TARGET, x=COORD, y=COORD,
              button=dict(type="string", enum=list(BUTTONS), default="left"),
              count=dict(type="integer", minimum=1, maximum=3, default=1))),
    "drag": ("Drag the left button between two positions.",
             dict(target=TARGET, x1=COORD, y1=COORD, x2=COORD, y2=COORD)),
    "cancel": ("Stop typing and discard queued input. Call windows for the new target.", {}),
}


class Refused(ValueError):
    pass


def arguments(name, values, cli=False):
    fields = TOOLS[name][1]
    usage = "orcaos desktop "+name+" "+" ".join(
        "["+key+"]" if "default" in field else key for key, field in fields.items())
    if cli:
        require(len(values)<=len(fields), usage)
        values = dict(zip(fields, values))
    require(type(values) is dict and values.keys() <= fields.keys(), usage)
    args = {}
    for key, field in fields.items():
        value = values.get(key, field.get("default"))
        if field["type"]=="integer":
            if cli and isinstance(value,str):
                require(value.isdecimal(), usage)
                value = int(value)
            require(type(value) is int and field["minimum"] <= value <= field["maximum"], usage)
        else:
            require(type(value) is str and 1 <= len(value) <= field.get("maxLength",64), usage)
            require("enum" not in field or value in field["enum"], usage)
        args[key] = value
    if name=="key":
        require(re.fullmatch(r"[a-zA-Z0-9_]+(?:[+ ][a-zA-Z0-9_]+)*",args["keys"]), usage)
    if name=="type_text":
        require(not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]",args["text"]), usage)
    return args


def same_display(lease):
    try:
        if [fingerprint(p) for p in xfiles(lease["number"])] == lease["xfiles"]:
            return
    except (OSError,ValueError):
        pass
    raise Refused("Display lost or replaced. Run windows again.")


def windows(run):
    rows = []
    clients = run("xprop","-root","_NET_CLIENT_LIST")
    for wid in re.findall(r"0x[0-9a-fA-F]+", clients):
        try:
            title = run("xdotool","getwindowname",wid)
            info = run("xwininfo","-id",wid)
        except sp.CalledProcessError:
            continue  # Closed during the scan.
        geometry = re.findall(r"^  (?:Absolute upper-left [XY]|Width|Height): +(-?\d+)$",info,re.M)
        if len(geometry)>=4:
            title = "".join(char if char.isprintable() else " " for char in title)
            rows.append(" ".join([wid,*geometry[-4:],title]))
    return "\n".join(rows) or "no windows"


def pointer(run, name, args):
    if name=="drag":
        x, y, end, bottom = (args[key] for key in ("x1","y1","x2","y2"))
        steps = ["mousemove",str(x),str(y),"mousedown","1","sleep","0.02"]
        for a,b in [((x+end)//2,(y+bottom)//2),(abs(end-2),bottom),(abs(end-1),bottom),(end,bottom)]:
            steps.extend(["mousemove",str(a),str(b),"sleep","0.02"])
        try:
            run("xdotool",*steps,"mouseup","1")
        except (OSError,sp.SubprocessError,KeyboardInterrupt):
            run("xdotool","mouseup","1",release=True)
            raise
        button = "1"
    else:
        steps = ["mousemove",str(args["x"]),str(args["y"])]
        if name=="move":
            run("xdotool",*steps)
            return
        button = BUTTONS[args["button"]]
        run("xdotool",*steps,"click","--repeat",str(args["count"]),button)
    run(sys.executable,"-I",HELPER,button)


def type_text(environment, text, check):
    # The helper watches EOF between chunks. Keeping Xlib in a child contains
    # its fatal I/O error when the X server exits.
    with sp.Popen([sys.executable,"-I",HELPER,"type"], env=environment, stdin=sp.PIPE,
                  stdout=sp.DEVNULL,stderr=sp.DEVNULL) as child:
        try:
            child.stdin.write(json.dumps(text).encode()+b"\n")
            child.stdin.flush()
            while child.poll() is None:
                check()
                time.sleep(.025)
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=6)
            except sp.TimeoutExpired:
                child.kill()
        if child.returncode==2:
            raise Refused("Typing stopped by Escape. Run windows again.")
        require(child.returncode==0,"TYPING-FAILED")


def perform(lease, name, args, cancelled=None):
    directory = BASE/lease["id"]
    marker = directory/"input-target"
    same_display(lease)
    current = marker.read_text()
    if name!="cancel" and name!="windows" and args["target"]!=current:
        raise Refused("Display replaced or input stopped. Run windows again.")
    if name=="cancel" or (name=="key" and args["keys"].lower()=="escape"):
        current = secrets.token_hex(12)
        atomic(marker,current,0o600)
        if name=="cancel":
            return "Input stopped. Run windows again."

    def check():
        same_display(lease)
        if (cancelled and cancelled.is_set()) or marker.read_text()!=current:
            raise Refused("Input stopped. Run windows again.")

    with (directory/"input.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=directory) as tmp:
        fcntl.flock(lock,fcntl.LOCK_EX)
        # Bind every X client to this generation's cookie, even if the display
        # number and the lease path are reused between a check and an exec.
        auth = Path(tmp)/"auth"
        auth.write_bytes((directory/"auth").read_bytes())
        environment = dict(os.environ, **env(lease))
        environment.update(XAUTHORITY=str(auth), LC_ALL="C.UTF-8")

        def run(*cmd, release=False):
            if not release:
                check()
            result = sp.run(cmd, env=environment, capture_output=True, stdin=sp.DEVNULL,
                            text=True, errors="replace", timeout=15, check=True)
            require("No such key name" not in result.stderr, "UNKNOWN-KEY")
            return result.stdout.strip()

        check()
        if name=="windows":
            return "target "+current+"\n"+windows(run)
        if name=="type_text":
            try:
                type_text(environment,args["text"],check)
            except (OSError,ValueError,sp.SubprocessError,KeyboardInterrupt):
                if marker.exists() and marker.read_text()==current:
                    atomic(marker,secrets.token_hex(12),0o600)
                raise
        elif name=="key":
            keys = args["keys"]
            if "F" in keys or "KP_" in keys:
                keys = run(sys.executable,"-I",HELPER,"shortcut",keys)
            for chord in keys.split():
                run("xdotool","key","--","Escape" if chord.lower()=="escape" else chord)
        else:
            pointer(run,name,args)
        check()
        if name=="key" and args["keys"].lower()=="escape":
            return "ok. Escape also reset the input target. Run windows again."
        return "ok"
