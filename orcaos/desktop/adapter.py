"""Private viewer transport and a stdio bridge to the managed desktop."""
import base64
from concurrent.futures import ThreadPoolExecutor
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
import threading

from . import (BASE, REPLACED, STORE, controls, desktop_up, display_command, env, inventory,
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
    for name,(description,fields) in controls.TOOLS.items():
        schema = dict(type="object",properties=fields,additionalProperties=False,
                      required=[key for key,field in fields.items() if "default" not in field])
        yield dict(name=name,description=description,inputSchema=schema)


def invoke(params, notices, cancelled=None):
    name=params["name"]
    args=params.get("arguments",{})
    require(name in {t["name"] for t in tools()} and type(args) is dict,"TOOL")
    if name in controls.TOOLS:
        args = controls.arguments(name,args)
    else:
        argv=args.get("argv",[])
        require((name=="exec" and set(args)=={"argv"} and type(argv) is list and argv and
                 all(type(a) is str for a in argv)) or (name!="exec" and not args),"ARGUMENTS")
    require_desktop()
    lease = desktop_request("input" if name in controls.TOOLS else name)
    if lease.get("replaced") and name!="stop":
        notices.append(dict(type="text",text=REPLACED))
    if name in controls.TOOLS:
        return dict(type="text",text=controls.perform(lease,name,args,cancelled))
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


def reply(request, cancelled):
    response = {"jsonrpc":"2.0","id":request.get("id")}
    notices = []
    try:
        method=request.get("method")
        if method=="initialize":
            result=dict(protocolVersion="2025-06-18",capabilities={"tools":{}},
                        serverInfo={"name":"orcaos-desktop","version":"1"})
        elif method=="ping":
            result={}
        elif method=="tools/list":
            result=dict(tools=list(tools()))
        elif method=="tools/call":
            if cancelled.is_set():
                raise controls.Refused("Input cancelled.")
            item = invoke(request["params"],notices,cancelled)
            result=dict(content=[*notices,item])
        else:
            raise ValueError("METHOD")
        response["result"]=result
    except controls.Refused as error:
        response["result"]=dict(isError=True,content=[*notices,dict(type="text",text=str(error))])
    except (ValueError,TypeError,KeyError,OSError,sp.SubprocessError):
        message = "Invalid or refused desktop operation"
        if notices:
            message = REPLACED+" "+message
        response["error"]={"code":-32602,"message":message}
    return response


def mcp():
    pending = {}
    lock = threading.Lock()

    def respond(request, event):
        response = reply(request, event)
        with lock:
            pending.pop(request["id"],None)
            print(json.dumps(response),flush=True)

    # Keep command order while the reader remains free to interrupt typing.
    with ThreadPoolExecutor(max_workers=1) as queue:
        while True:
            line=sys.stdin.buffer.readline(65537)
            if not line or len(line)>65536:
                return
            try:
                request=json.loads(line)
                require(type(request) is dict,"REQUEST")
                params = request.get("params",{})
                require(type(params) is dict,"PARAMS")
                if request.get("method")=="notifications/cancelled":
                    with lock:
                        cancel = False
                        for rid,event in pending.items():
                            cancel = cancel or rid==params.get("requestId")
                            if cancel:
                                event.set()
                    continue
                if "id" not in request:
                    continue
                require(type(request["id"]) in (str,int),"ID")
                event = threading.Event()
                name = params.get("name") if request.get("method")=="tools/call" else None
                args = params.get("arguments",{})
                if name in ("stop","cancel") and args=={}:
                    with lock:
                        for active in pending.values():
                            active.set()
                if name=="cancel" or (name=="key" and type(args) is dict and
                                      str(args.get("keys")).lower()=="escape"):
                    respond(request,event)
                    continue
                if name in controls.TOOLS:
                    with lock:
                        pending[request["id"]] = event
                queue.submit(respond,request,event)
            except (TypeError,ValueError):
                with lock:
                    print(json.dumps(reply({},threading.Event())),flush=True)
