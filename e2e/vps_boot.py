"""Install OrcaOS from the VPS ISO onto a blank 20 GiB disk under QEMU, driven on the serial console.

It chooses the serial install entry, confirms the disk, types an Ed25519 key made for the run,
lets the restart with the ISO still attached boot the disk through the menu's default entry and
waits for OrcaOS first boot. With --until ready it also waits for ORCAOS READY and runs
orcaos doctor --json over SSH. The release workflow runs it under KVM.

usage: vps_boot.py bios|uefi ISO WORKDIR [--until first-boot|ready] [--github NAME] [--accel tcg|kvm]
"""
import argparse
import os
import re
import select
import subprocess as sp
import sys
import threading
import time

p = argparse.ArgumentParser()
p.add_argument("firmware", choices=("bios", "uefi"))
p.add_argument("iso")
p.add_argument("work")
p.add_argument("--until", choices=("first-boot", "ready"), default="first-boot")
p.add_argument("--github")
p.add_argument("--accel", default="tcg")
p.add_argument("--hours", type=float, default=3)
p.add_argument("--logs")
args = p.parse_args()
work = args.work
os.makedirs(work, exist_ok=True)
logs = args.logs or work
os.makedirs(logs, exist_ok=True)
log = open(os.path.join(logs, f"console-{args.firmware}.log"), "ab", buffering=0)
events = open(os.path.join(logs, f"events-{args.firmware}.log"), "a", buffering=1)
start = time.monotonic()


def event(text):
    line = f"[{time.strftime('%H:%M:%S')} +{int(time.monotonic()-start)}s] {text}"
    print(line, flush=True)
    events.write(line+"\n")


key = os.path.join(work, "testkey")
if not os.path.exists(key):
    sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "orcaos-vps-boot-test", "-f", key], check=True)
public = open(key+".pub").read().split()
public = public[0]+" "+public[1]
disk = os.path.join(work, f"disk-{args.firmware}.raw")
if os.path.exists(disk):
    os.unlink(disk)
sp.run(["qemu-img", "create", "-q", "-f", "raw", disk, "20G"], check=True)
ram = os.path.join(work, f"ram-{args.firmware}.bin")
machine = "q35,memory-backend=ram"
command = ["qemu-system-x86_64", "-machine", machine, "-accel", args.accel,
           "-cpu", "max" if args.accel == "tcg" else "host", "-smp", "2", "-m", "8G",
           "-object", f"memory-backend-file,id=ram,size=8G,mem-path={ram},share=on",
           "-nodefaults", "-display", "none", "-monitor", "none", "-serial", "stdio",
           "-drive", f"if=none,id=cd,format=raw,readonly=on,file={args.iso}",
           "-device", "ide-cd,drive=cd,bus=ide.0,bootindex=1",
           "-drive", f"if=none,id=disk,format=raw,file={disk}",
           "-device", "virtio-blk-pci,drive=disk,bootindex=2",
           "-nic", "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:2222-:22",
           "-device", "virtio-rng-pci"]
if args.firmware == "uefi":
    vars_file = os.path.join(work, "efivars.fd")
    sp.run(["cp", "/usr/share/OVMF/OVMF_VARS_4M.fd", vars_file], check=True)
    command += ["-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
                "-drive", f"if=pflash,format=raw,file={vars_file}"]
event("QEMU: "+" ".join(command))
proc = sp.Popen(command, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.STDOUT)
buffer = ""
deadline = start+args.hours*3600


def send(text, label=None):
    event("TYPED: "+(label or text.rstrip()))
    proc.stdin.write(text.encode())
    proc.stdin.flush()


def expect(pattern, timeout, what):
    """Wait for pattern in the console text after the last match. Returns the match."""
    global buffer
    limit = min(time.monotonic()+timeout, deadline)
    while True:
        found = re.search(pattern, buffer)
        if found:
            event(f"SEEN {what}: {found.group(0)[:160]!r}")
            buffer = buffer[found.end():]
            return found
        if time.monotonic() > limit:
            raise SystemExit(f"TIMEOUT waiting for {what} ({pattern})")
        ready = select.select([proc.stdout], [], [], 1)[0]
        if ready:
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                raise SystemExit(f"QEMU EXITED waiting for {what}")
            log.write(chunk)
            buffer += chunk.decode("utf-8", "replace")
            buffer = buffer[-200000:]


try:
    expect(r"Install OrcaOS on this VPS \(serial", 600, "GRUB menu")
    time.sleep(2)
    send("\x1b[B", "down arrow")
    expect(r"\*Install OrcaOS on this VPS \(screen", 60, "highlight on the screen entry")
    time.sleep(1)
    send("\x1b[B", "down arrow")
    expect(r"\*Install OrcaOS on this VPS \(serial", 60, "highlight on the serial entry")
    time.sleep(1)
    send("\r", "Enter on Install OrcaOS on this VPS (serial console)")
    expect(r"ORCAOS WRITER STARTED \S+", 1200, "writer start")
    expect(r"ORCAOS WRITER CHECKS", 900, "writer checks")
    expect(r"ORCAOS WRITER DISKS", 600, "disk list")
    disks = expect(r"([\s\S]*?)Everything on the disk", 300, "disk list end")
    event("DISK LIST: "+" | ".join(l.strip() for l in disks.group(1).splitlines() if l.strip()))
    expect(r"for example: \w+ ERASE\), or press Enter alone to stop:", 120, "erase prompt")
    send("vda ERASE\n")
    expect(r"ORCAOS WRITER CONFIRMED vda \w+", 60, "confirmation")
    expect(r"ORCAOS WRITER WRITTEN [0-9a-f]{64}", 7200, "write with matching digest")
    expect(r"or a whole ssh-ed25519 key line:", 600, "key prompt")
    if args.github:
        send(args.github+"\n")
        result = expect(r"(Type the number of your key|the download failed|no Ed25519 key)", 600, "GitHub keys")
        event("GITHUB RESULT: "+result.group(0))
        if "number" in result.group(0):
            send("\n", "Enter alone (do not choose the GitHub key)")
        expect(r"or a whole ssh-ed25519 key line:", 300, "key prompt again")
    send(public+"\n", "the test key line "+public[:24]+"...")
    expect(r"Type the number of your key", 300, "fingerprint confirmation")
    send("1\n")
    expect(r"ORCAOS WRITER KEY SHA256:\S+", 300, "key written")
    expect(r"ORCAOS WRITER DONE", 600, "writer done")
    expect(r"Install OrcaOS on this VPS \(serial", 900, "GRUB menu after restart (ISO still attached)")
    event("NOT TYPING: waiting for the default entry")
    expect(r"Linux version \S+", 900, "installed disk booting its kernel")
    expect(r"OrcaOS (downloading|activating)", 5400, "OrcaOS first boot on the serial console")
    if args.until == "ready":
        end = expect(r"ORCAOS (READY|INTERNET UNAVAILABLE[^\r\n]*|SETUP FAILED[^\r\n]*)", deadline-time.monotonic(),
                     "end of setup")
        if end.group(1) != "READY":
            raise SystemExit("SETUP DID NOT REACH ORCAOS READY: "+end.group(0))
        expect(r"SHA256:\S+", 120, "host key fingerprint")

        def drain():
            # Keep reading the console so QEMU never blocks on it, and keep it in the log.
            for chunk in iter(lambda: os.read(proc.stdout.fileno(), 65536), b""):
                log.write(chunk)

        threading.Thread(target=drain, daemon=True).start()
        time.sleep(20)
        ssh = ["ssh", "-p", "2222", "-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
               "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={work}/known_hosts",
               "orca@127.0.0.1"]
        scan = sp.run(["ssh-keyscan", "-p", "2222", "-t", "ed25519", "127.0.0.1"], capture_output=True, text=True)
        event("KEYSCAN: "+scan.stdout.strip())
        doctor = sp.run(ssh+["orcaos doctor --json"], capture_output=True, text=True, timeout=1800)
        open(os.path.join(logs, "doctor.json"), "w").write(doctor.stdout)
        event(f"DOCTOR EXIT {doctor.returncode}; stderr: {doctor.stderr.strip()[-500:]}")
        sp.run(ssh+["sudo poweroff"], capture_output=True, timeout=120)
        proc.wait(timeout=600)
        if doctor.returncode:
            raise SystemExit(f"orcaos doctor --json exited {doctor.returncode}")
    event("DONE")
finally:
    if proc.poll() is None:
        proc.kill()
    log.close()
