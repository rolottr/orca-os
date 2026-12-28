import json
from pathlib import Path
import shutil
import socket
import time
from orcaos.common import ROOT, require
from orcaos.network import MANAGEMENT_MAC, MANAGEMENT_SUBNET, MANAGEMENT_ADDRESS


def cpu_model(cfg):
    # Ubuntu 2173906: the pinned AAVMF cannot initialize max. Both media
    # paths booted on Neoverse N1. Guest ISA and ELF checks remain mandatory.
    if cfg["arch"]=="arm64" and cfg["cpu"]=="max":
        return "neoverse-n1"
    return cfg["cpu"]


def command(vm, cfg):
    arch = cfg["arch"]
    machine, target = ("q35", "x86_64") if arch == "amd64" else ("virt", "aarch64")
    code, vars_file = [Path("/usr/share")/p for p in json.loads((ROOT/"vm/firmware.lock").read_text())[arch]]
    if cfg.get("secure"):
        require(arch=="amd64","SECURE-BOOT-X86")
        machine="q35,smm=on"
        code=code.with_name("OVMF_CODE_4M.secboot.fd")
        vars_file=vars_file.with_name("OVMF_VARS_4M.ms.fd")
    size = code.stat().st_size + vars_file.stat().st_size
    require(size == (4 if arch == "amd64" else 128) << 20, "FIRMWARE-SIZE")
    if not (vm/"efi").exists():
        shutil.copyfile(vars_file, vm/"efi")
    require((vm/"efi").stat().st_size == vars_file.stat().st_size, "VARS-SIZE")
    args = ["qemu-system-"+target, "-machine", machine, "-accel", "tcg", "-cpu", cpu_model(cfg),
            "-smp", str(cfg["cores"]), "-m", str(cfg["ram"])+"G", "-nodefaults",
            "-display", "none", "-serial", "stdio", "-qmp", "unix:control,server=on,wait=off",
            "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={code}",
            "-drive", "if=pflash,format=raw,unit=1,file=efi", "-device", "virtio-rng-pci"]
    if cfg.get("secure"):
        args += ["-global","driver=cfi.pflash01,property=secure,value=on"]
    if cfg.get("wrong_rtc"):
        args += ["-rtc", "base=2020-01-01T00:00:00,clock=vm"]
    else:
        args += ["-rtc", "base=utc,clock=host"]
    uplink = "user,model=virtio-net-pci,ipv6=off"
    if "mac" in cfg:
        uplink += ",mac="+cfg["mac"]
    args += ["-nic", uplink]
    if cfg.get("ssh"):
        args += ["-nic", f"user,model=virtio-net-pci,mac={MANAGEMENT_MAC},restrict=on,ipv6=off,"
                 f"net={MANAGEMENT_SUBNET},hostfwd=tcp:127.0.0.1:{cfg['ssh']}-{MANAGEMENT_ADDRESS}:22"]
    for i, path in enumerate(cfg["drives"]):
        ro = ",readonly=on" if path.endswith(".iso") else ""
        args += ["-drive", f"file={path},if=none,id=d{i},format=raw{ro}"]
        if path=="other.iso":
            args += ["-device","virtio-scsi-pci,id=extra","-device",f"scsi-cd,bus=extra.0,drive=d{i}"]
        elif path == "optical.iso":
            args += ["-device", "virtio-scsi-pci", "-device", f"scsi-cd,drive=d{i},bootindex=1"]
        elif path == "usb.iso":
            args += ["-device", "qemu-xhci", "-device", f"usb-storage,drive=d{i},removable=on,bootindex=1"]
        else:
            args += ["-device", f"virtio-blk-pci,drive=d{i},serial=orcaos-{i},bootindex={i+2}"]
    return args


def stop(vm):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect(str(vm/"control"))
        with sock.makefile("rb") as stream:
            require("QMP" in json.loads(stream.readline(8192)), "QMP")
            for cmd in ("qmp_capabilities", "system_powerdown"):
                sock.sendall(json.dumps({"execute":cmd,"id":cmd}).encode()+b"\n")
                for _ in range(32):
                    response=json.loads(stream.readline(8192))
                    if "event" in response:
                        continue
                    require(response.get("id")==cmd and "return" in response,"QMP-STOP")
                    break
                else:
                    raise ValueError("QMP-EVENT-LIMIT")
