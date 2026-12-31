"""Private viewer transport and a stdio bridge to the managed desktop."""
import base64
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import subprocess as sp
import sys
import tempfile

from . import (BASE, REPLACED, STORE, desktop_up, display_command, env, inventory,
               request as desktop_request, require_desktop)
from ..common import read, require


def read_ticket():
    line=bytearray()
    while len(line)<44:
        require(select.select([0],[],[],10)[0],"TICKET-TIMEOUT")
        byte=os.read(0,1)
        if not byte or byte==b"\n":
            require(byte==b"\n" and re.fullmatch(rb"[A-Za-z0-9_-]{43}",line),"TICKET")
            return bytes(line)
        line.extend(byte)
    raise ValueError("TICKET")


def relay(server, active):
    peer=server.fileno()
    routes={0:peer,peer:1}
    pending={peer:bytearray(),1:bytearray()}
    for fd in (0,1,peer):
        os.set_blocking(fd,False)
    while (routes or any(pending.values())) and active():
        readable=[src for src,dst in routes.items() if not pending[dst]]
        writable=[dst for dst in pending if pending[dst]]
        inputs,outputs,_=select.select(readable,writable,[],.5)
        for src in inputs:
            data=os.read(src,65536)
            if data:
                pending[routes[src]].extend(data)
            elif src==0:
                del routes[0]
                server.shutdown(socket.SHUT_WR)
            else:
                return
        for dst in outputs:
            if not active():
                return
            data=pending[dst]
            try:
                count=os.write(dst,data)
            except BlockingIOError:
                continue
            del data[:count]


def forward(port):
    require(port in (5920,5921,5922) and os.environ.get("SSH_CONNECTION"),"SSH-ONLY")
    token=read_ticket()
    lease,=[v for v in read(STORE).values() if 5900+v["number"]==port]
    item=inventory()[lease["handle"]]
    require(not lease["detached"] and item["connected"] and item["writable"] and
            item["incarnationId"]==lease["generation"] and item["worktreeId"]==lease["worktree"]
            and desktop_up(lease),"INACTIVE-VIEWER")
    ticket=BASE/lease["id"]/"ticket"
    def active():
        return ticket.is_file() and secrets.compare_digest(ticket.read_bytes(),token)
    require(active(),"TICKET")
    with socket.create_connection(("127.0.0.1",port),timeout=10) as server:
        require(active(),"REVOKED")
        print("READY",flush=True)
        relay(server,active)


def tools():
    for name in ("start","screenshot","exec","stop"):
        schema=dict(type="object",properties={},additionalProperties=False)
        if name=="exec":
            schema.update(properties={"argv":{"type":"array","items":{"type":"string"},"minItems":1}},
                          required=["argv"])
        yield dict(name=name,description="Managed PTY desktop "+name,inputSchema=schema)


def invoke(params, notices):
    name=params["name"]
    args=params.get("arguments",{})
    require(name in {t["name"] for t in tools()} and type(args) is dict,"TOOL")
    argv=args.get("argv",[])
    require((name=="exec" and set(args)=={"argv"} and type(argv) is list and argv and
             all(type(a) is str for a in argv)) or (name!="exec" and not args),"ARGUMENTS")
    require_desktop()
    lease = desktop_request(name)
    if lease.get("replaced") and name!="stop":
        notices.append(dict(type="text",text=REPLACED))
    if name in ("start","stop"):
        return dict(type="text",text=env(lease)["DISPLAY"]+"\n" if name=="start" else "ok")
    with tempfile.TemporaryDirectory(dir=BASE.parent) as tmp:
        path=Path(tmp)/"screenshot.png"
        if name=="screenshot":
            argv=[str(path)]
        with tempfile.TemporaryFile(dir=tmp) as result:
            sp.run(display_command(lease,name,argv),check=True,
                   stdin=sp.DEVNULL,stdout=result,stderr=sp.DEVNULL,timeout=420)
            result.seek(0)
            if name=="screenshot":
                require(0<path.stat().st_size<=8<<20,"IMAGE-LIMIT")
                return dict(type="image",mimeType="image/png",data=base64.b64encode(path.read_bytes()).decode())
            return dict(type="text",text=result.read(65536).decode(errors="replace") or "ok")


def mcp():
    while True:
        line=sys.stdin.buffer.readline(65537)
        if not line or len(line)>65536:
            return
        response={"jsonrpc":"2.0","id":None}
        notices = []
        try:
            request=json.loads(line)
            if "id" not in request:
                continue
            response["id"]=request["id"]
            method=request["method"]
            if method=="initialize":
                result=dict(protocolVersion="2025-06-18",capabilities={"tools":{}},
                            serverInfo={"name":"orcaos-desktop","version":"1"})
            elif method=="ping":
                result={}
            elif method=="tools/list":
                result=dict(tools=list(tools()))
            elif method=="tools/call":
                item = invoke(request["params"],notices)
                result=dict(content=[*notices,item])
            else:
                raise ValueError("METHOD")
            response["result"]=result
        except (ValueError,TypeError,KeyError,OSError,sp.SubprocessError):
            message = "Invalid or refused desktop operation"
            if notices:
                message = REPLACED+" "+message
            response["error"]={"code":-32602,"message":message}
        print(json.dumps(response),flush=True)
