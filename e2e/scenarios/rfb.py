"""Verify one synthetic desktop pixel through a private, authenticated RFB 3.8 stream."""
import ctypes as c
import os
import select
import struct
import time

from core import check

HELLO=b"RFB 003.008\n"


def paint(color):
    x=c.CDLL("libX11.so.6")
    x.XOpenDisplay.restype=c.c_void_p
    display=c.c_void_p(x.XOpenDisplay(None))
    check(display.value,"X-OPEN")
    try:
        x.XDefaultRootWindow.restype=c.c_ulong
        root=c.c_ulong(x.XDefaultRootWindow(display))
        x.XSetWindowBackground(display,root,c.c_ulong(color))
        x.XClearWindow(display,root)
        x.XSync(display,0)
    finally:
        x.XCloseDisplay(display)


def answer(password,challenge):
    # TigerVNC uses reversed bit order in each VncAuth key byte.
    check(len(password)==8 and len(challenge)==16,"VNC-FRAME")
    key=bytes(int(f"{byte:08b}"[::-1],2) for byte in password)
    lib=c.CDLL("libcrypto.so.3")
    for name in ("OSSL_PROVIDER_load","EVP_CIPHER_fetch","EVP_CIPHER_CTX_new"):
        getattr(lib,name).restype=c.c_void_p
    legacy=c.c_void_p(lib.OSSL_PROVIDER_load(None,b"legacy"))
    check(legacy.value,"VNC-PROVIDER")
    cipher=c.c_void_p(lib.EVP_CIPHER_fetch(None,b"DES-ECB",None))
    ctx=c.c_void_p(lib.EVP_CIPHER_CTX_new())
    try:
        check(cipher.value and ctx.value and
              lib.EVP_EncryptInit_ex(ctx,cipher,None,key,None)==1,"VNC-INIT")
        out=c.create_string_buffer(24)
        size=c.c_int()
        check(lib.EVP_EncryptUpdate(ctx,out,c.byref(size),challenge,16)==1 and
              size.value==16,"VNC-RESPONSE")
        return out.raw[:16]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)
        lib.EVP_CIPHER_free(cipher)
        lib.OSSL_PROVIDER_unload(legacy)


def verify(proc,ticket,password,color):
    deadline=time.monotonic()+90
    def receive(size):
        data=bytearray()
        while len(data)<size:
            check(select.select([proc.stdout],[],[],max(0,deadline-time.monotonic()))[0],"RFB-TIMEOUT")
            part=os.read(proc.stdout.fileno(),size-len(data))
            check(part,"RFB-EOF")
            data.extend(part)
        return bytes(data)
    def send(frame):
        check(os.write(proc.stdin.fileno(),frame)==len(frame),"RFB-WRITE")
    send(ticket+b"\n"+HELLO)
    check(receive(6)==b"READY\n" and receive(12)==HELLO,"RFB-BANNER")
    check(receive(1)==b"\x01" and receive(1)==b"\x02","VNC-AUTH-ONLY")
    send(b"\x02")
    send(answer(password,receive(16)))
    check(receive(4)==bytes(4),"VNC-AUTH")
    send(b"\x01")
    width,height,size=struct.unpack(">HH16xI",receive(24))
    check((width,height)==(1440,900) and size<=4096,"RFB-DISPLAY")
    receive(size)
    send(struct.pack(">BxxxBBBBHHHBBBxxx",0,32,24,0,1,255,255,255,16,8,0))
    send(struct.pack(">BxHi",2,1,0))
    send(struct.pack(">BBHHHH",3,0,40,40,1,1))
    check(struct.unpack(">BxH",receive(4))==(0,1),"RFB-UPDATE")
    check(struct.unpack(">HHHHi",receive(12))==(40,40,1,1,0),"RFB-RECTANGLE")
    check(int.from_bytes(receive(4)[:3],"little")==color,"RFB-PIXEL")
