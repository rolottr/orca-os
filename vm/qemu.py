"""Build the QEMU command for installed guests, installers and raw lab disks."""
import json
from pathlib import Path
import shutil
import socket

if __package__:
    from .keys import qemu_network, read_public, UPLINK_MAC
else:
    from keys import qemu_network, read_public, UPLINK_MAC

QMP_SOCKET = "qmp.sock"


def choose_accel(requested, usable, arch="amd64"):
    """Return the QEMU accelerator for --accel auto, kvm or tcg."""
    if requested == "kvm" and not usable:
        host = "Linux x86-64" if arch == "amd64" else "Linux ARM64"
        raise ValueError(f"--accel kvm needs a usable /dev/kvm on a {host} host. "
                         "Check that virtualization is enabled and that you can open /dev/kvm, "
                         "or drop --accel to fall back to emulation")
    if requested == "tcg" or not usable:
        return "tcg"
    return "kvm"


def cpu_model(cfg):
    # Ubuntu 2173906: the pinned AAVMF cannot initialize max. Both media
    # paths booted on Neoverse N1. Guest ISA and ELF checks remain mandatory.
    if cfg["arch"] == "arm64" and cfg["cpu"] == "max":
        return "neoverse-n1"
    return cfg["cpu"]


def machine_args(arch, accel, cpu="max", secure=False):
    if arch not in ("amd64", "arm64") or accel not in ("tcg", "kvm", "hvf"):
        raise ValueError("Invalid QEMU architecture or accelerator")
    if secure and arch != "amd64":
        raise ValueError("SECURE-BOOT-X86")
    if arch == "amd64":
        target = "x86_64"
        machine = "q35,smm=on" if secure else "q35"
    else:
        target = "aarch64"
        machine = "virt,gic-version=host" if accel == "kvm" else "virt"
    model = cpu_model(dict(arch=arch, cpu=cpu)) if accel == "tcg" else "host"
    return ["qemu-system-"+target, "-machine", machine, "-accel", accel, "-cpu", model]


def firmware(arch, secure=False):
    paths = json.loads(Path(__file__).with_name("firmware.lock").read_text())[arch]
    code, variables = (Path("/usr/share")/path for path in paths)
    if secure:
        if arch != "amd64":
            raise ValueError("SECURE-BOOT-X86")
        code = code.with_name("OVMF_CODE_4M.secboot.fd")
        variables = variables.with_name("OVMF_VARS_4M.ms.fd")
    return code, variables


def flash_drives(code):
    return ["-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={code}",
            "-drive", "if=pflash,unit=1,format=raw,file=efi"]


def disk_drives(cache=None):
    result = ["-drive", "if=virtio,format=qcow2,file=disk.qcow2"]
    if cache:
        result += ["-drive", f"if=virtio,format=raw,readonly=on,file={cache}"]
    return result


def boot_media(drive, usb):
    if usb:
        return ["-device", "qemu-xhci", "-device", f"usb-storage,drive={drive},removable=on,bootindex=1"]
    return ["-device", "virtio-scsi-pci", "-device", f"scsi-cd,drive={drive},bootindex=1"]


def installer_drives(media=None, cache=None, usb=False):
    result = ["-drive", "if=none,id=target,format=qcow2,file=disk.qcow2",
              "-device", "virtio-blk-pci,drive=target,serial=orcaos-0,bootindex=2"]
    if media:
        result += ["-drive", f"if=none,id=cache,format=raw,readonly=on,file={cache}",
                   "-device", "virtio-blk-pci,drive=cache,serial=orcaos-1",
                   "-drive", f"if=none,id=boot,format=raw,readonly=on,file={media}"]
        result += boot_media("boot", usb)
    return result


def raw_drives(paths):
    args = []
    for i, path in enumerate(paths):
        ro = ",readonly=on" if path.endswith(".iso") else ""
        args += ["-drive", f"file={path},if=none,id=d{i},format=raw{ro}"]
        if path == "other.iso":
            args += ["-device", "virtio-scsi-pci,id=extra", "-device", f"scsi-cd,bus=extra.0,drive=d{i}"]
        elif path in ("optical.iso", "usb.iso"):
            args += boot_media(f"d{i}", path == "usb.iso")
        else:
            args += ["-device", f"virtio-blk-pci,drive=d{i},serial=orcaos-{i},bootindex={i+2}"]
    return args


def build(*, arch, accel, cores, memory, code, drives, ssh, public, mac=UPLINK_MAC,
          cpu="max", secure=False, wrong_rtc=False, guest_uuid=None):
    """The supervised launcher supplies a UUID. Raw lab VMs use plain stdio and control."""
    args = machine_args(arch, accel, cpu, secure) + ["-smp", str(cores), "-m", str(memory)]
    if guest_uuid:
        args += ["-uuid", guest_uuid]
    args += ["-nodefaults", "-display", "none"]
    if guest_uuid:
        args += ["-monitor", "none", "-chardev", "stdio,id=tty,signal=off", "-serial", "chardev:tty"]
    else:
        args += ["-serial", "stdio"]
    control = QMP_SOCKET if guest_uuid else "control"
    args += ["-qmp", f"unix:{control},server=on,wait=off"]
    if ssh:
        args += qemu_network(ssh, mac, public)
    else:
        args += ["-nic", "user,model=virtio-net-pci,ipv6=off"]
    rtc = "base=2020-01-01T00:00:00,clock=vm" if wrong_rtc else "base=utc,clock=host"
    args += ["-rtc", rtc, "-device", "virtio-rng-pci"]
    if secure:
        args += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
    return args + flash_drives(code) + drives


def command(vm, cfg):
    from orcaos.common import require

    arch = cfg["arch"]
    secure = cfg.get("secure", False)
    code, vars_file = firmware(arch, secure)
    size = code.stat().st_size + vars_file.stat().st_size
    require(size == (4 if arch == "amd64" else 128) << 20, "FIRMWARE-SIZE")
    if not (vm/"efi").exists():
        shutil.copyfile(vars_file, vm/"efi")
    require((vm/"efi").stat().st_size == vars_file.stat().st_size, "VARS-SIZE")
    ssh = cfg.get("ssh")
    public = read_public(vm/"identity.pub") if ssh and "instance" not in cfg else None
    return build(arch=arch, accel="tcg", cpu=cfg["cpu"], cores=cfg["cores"], memory=str(cfg["ram"])+"G",
                 code=code, drives=raw_drives(cfg["drives"]), ssh=ssh, public=public,
                 mac=cfg.get("mac", UPLINK_MAC), secure=secure, wrong_rtc=cfg.get("wrong_rtc"))


def stop(vm):
    from orcaos.common import require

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
