"""Build the private preinstalled disk in an unprivileged native tool container."""
import argparse
import os
from pathlib import Path
import re
import select
import shutil
import subprocess as sp
import time

from orcaos.common import ROOT, read, require, run, sha
from orcaos.packages import hashes, verify
from orcaos.profile import resolve
from .acquire import acquire, fetch
from .distribute import ARCH, build_disk, download

INPUTS = ROOT.parent/"inputs"
CACHE = INPUTS/"cache"/ARCH
PHASES = {
    b"PREFLIGHT": ("checking the appliance and blank target", 300),
    b"COPY": ("copying the unbooted disk", 1200),
    b"PARTITION": ("growing the target partition", 600),
    b"RESIZE": ("checking and expanding the filesystem", 1600),
    b"MOUNT": ("checking the boot partitions", 600),
    b"CACHE": ("copying and verifying the archives", 1200),
    b"PREINSTALL": ("checking the offline installation plan", 600),
    b"APT-PREFLIGHT": ("indexing and simulating locked packages", 1800),
    b"APT-INSTALL": ("installing locked packages", 2100),
    b"VENDOR": ("staging verified vendor tools", 1800),
    b"AUDIT": ("checking the target for enrollment state", 900),
    b"FINAL-CHECK": ("checking and syncing the unmounted disk", 1200),
}


def collect(plan):
    cloud = INPUTS/"cloud"
    if not all((cloud/name).is_file() for name in
               ("SHA256SUMS", "SHA256SUMS.gpg", "ubuntu-26.04-minimal-cloudimg-amd64.img")):
        download(INPUTS, cloud_only=True)
    acquire(ROOT/"locks"/ARCH, CACHE, staging=INPUTS/"parts")
    if "tailscale" in plan["groups"]:
        pin = plan["vendor"]["tailscale"]
        fetch(INPUTS/"tailscale", pin["url"], pin["sha256"], pin["size"])


def watch(proc, target):
    start = phase_start = time.monotonic()
    phase, limit = "booting the appliance", 900
    seen = set()
    sealed = False
    tail = b""
    report_at = start + 120
    previous_size = 0
    while True:
        now = time.monotonic()
        deadline = min(phase_start + limit, start + 10800)
        require(now < deadline, f"FACTORY-TIMEOUT while {phase} after {int(now-phase_start)}s")
        if now >= report_at:
            size = target.stat().st_size >> 20
            if size > previous_size:
                print(f"OrcaOS factory {phase} ({int(now-phase_start)}s, target {size} MiB)", flush=True)
                previous_size = size
            report_at = now + 120
        if not select.select([proc.stdout], [], [], min(deadline, report_at)-now)[0]:
            continue
        chunk = os.read(proc.stdout.fileno(), 16384)
        if not chunk:
            break
        lines = (tail+chunk).split(b"\n")
        tail = lines.pop()[:256]
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"ORCAOS FACTORY FAILED") or b"Failed to start orcaos-firstboot.service" in line:
                match = re.fullmatch(rb"ORCAOS FACTORY FAILED ([A-Z0-9][A-Z0-9.-]{0,63})", line)
                reason = match[1].decode("ascii") if match else "SERVICE"
                raise ValueError(f"FACTORY-FAILED while {phase} ({reason})")
            if sealed:
                continue
            if line == b"ORCAOS FACTORY SEALED":
                sealed = True
                phase, limit = "waiting for appliance shutdown", 120
            elif line.startswith(b"ORCAOS FACTORY PHASE "):
                key = line.removeprefix(b"ORCAOS FACTORY PHASE ")
                if key not in PHASES or key in seen:
                    continue
                seen.add(key)
                phase, limit = PHASES[key]
            else:
                continue
            phase_start = time.monotonic()
            print(f"OrcaOS factory {phase} (+{int(phase_start-start)}s, limit {limit}s)", flush=True)
    try:
        code = proc.wait(timeout=5)
    except sp.TimeoutExpired:
        raise ValueError(f"FACTORY-SERIAL-CLOSED while {phase}") from None
    require(code == 0 and sealed, f"FACTORY-FAILED while {phase} (QEMU exit {code}, sealed={sealed})")
    print("ORCAOS FACTORY SEALED", flush=True)


def run_appliance(command, work):
    with sp.Popen(command, cwd=work, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT) as proc:
        try:
            watch(proc, work/"target.qcow2")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except sp.TimeoutExpired:
                    proc.kill()


def appliance(work, offset, output, plan):
    expected = hashes(ARCH)
    require(set(p.name for p in CACHE.iterdir()) == set(expected), "FACTORY-CACHE")
    for digest, size in expected.items():
        verify(CACHE/digest, digest, size)
    files = ["/base.raw=amd64.raw", "/cache="+str(CACHE)]
    if "tailscale" in plan["groups"]:
        pin = plan["vendor"]["tailscale"]
        verify(INPUTS/"tailscale", pin["sha256"], pin["size"])
        files.append("/tailscale="+str(INPUTS/"tailscale"))
    # Freeze the unbooted, signed-source disk before changing the disposable appliance.
    run("xorriso", "-as", "mkisofs", "-quiet", "-iso-level", "3", "-R", "-V", "ORCAOS",
        "-o", "inputs.iso", "-graft-points", *files, cwd=work, timeout=1800)
    service = "/etc/systemd/system/orcaos-firstboot.service"
    (work/"factory.service").write_text("""[Unit]
After=local-fs.target systemd-udev-trigger.service
FailureAction=poweroff-force
SuccessAction=poweroff-force
[Service]
Type=oneshot
TimeoutStartSec=0
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS0
ExecStart=/usr/bin/python3 -I /opt/orcaos/factory.py
""")
    commands = f"rm {service}\nwrite factory.service {service}\nwrite {ROOT}/vm/factory_guest.py /opt/orcaos/factory.py\n"
    edit = sp.run(["debugfs", "-w", "-f", "-", "root"], cwd=work, input=commands, capture_output=True,
                  text=True, check=True)
    require(not edit.stderr.splitlines()[1:], "FACTORY-INJECTION "+edit.stderr)
    run("dd", "if=root", "of=amd64.raw", "bs=4M", f"seek={offset}B", "conv=notrunc", cwd=work, timeout=1800)
    firmware = Path("/usr/share/OVMF")
    shutil.copyfile(firmware/"OVMF_VARS_4M.fd", work/"efi")
    run("qemu-img", "create", "-f", "qcow2", "target.qcow2", "64G", cwd=work)
    command = ["qemu-system-x86_64", "-machine", "q35", "-accel", "tcg", "-cpu", "max",
               "-smbios", "type=1,serial=orcaos-factory", "-smp", "2", "-m", "4096", "-nodefaults", "-no-reboot", "-nic", "none",
               "-display", "none", "-monitor", "none", "-serial", "stdio", "-device", "virtio-rng-pci",
               "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={firmware}/OVMF_CODE_4M.fd",
               "-drive", "if=pflash,unit=1,format=raw,file=efi",
               "-drive", "if=none,id=os,format=raw,file=amd64.raw",
               "-device", "virtio-blk-pci,drive=os,bootindex=1",
               "-drive", "if=none,id=target,format=qcow2,file=target.qcow2",
               "-device", "virtio-blk-pci,drive=target,serial=orcaos-blank",
               "-drive", "if=none,id=inputs,format=raw,file=inputs.iso,readonly=on",
               "-device", "virtio-blk-pci,drive=inputs,serial=orcaos-inputs"]
    print("OrcaOS starting disconnected QEMU factory", flush=True)
    try:
        run_appliance(command, work)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    print("OrcaOS checking and compressing the sealed disk", flush=True)
    run("qemu-img", "check", "-f", "qcow2", "target.qcow2", cwd=work)
    run("qemu-img", "convert", "-f", "qcow2", "-O", "qcow2", "-c", "-o", "compression_type=zstd",
        "target.qcow2", output,
        cwd=work, timeout=3600)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("collect", "build"))
    action = parser.parse_args().action
    require(os.geteuid() and Path("/.dockerenv").exists(), "NONROOT-CONTAINER")
    os.umask(0o077)
    profile = read(INPUTS/"selected.json")
    plan = resolve(profile, ARCH)
    if action == "collect":
        return collect(plan)
    revision = (ROOT/"REVISION").read_text().strip()
    output = ROOT.parent/"out/base.qcow2"
    require(not os.path.lexists(output) and not output.parent.stat().st_mode & 0o077, "PRIVATE-OUTPUT")
    build_disk(INPUTS/"cloud", output, profile, "orca", revision, factory=appliance)
    print(sha(output), output.name, sep="  ", flush=True)


if __name__ == "__main__":
    main()
