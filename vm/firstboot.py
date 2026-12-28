"""Serial enrollment for the unbooted, single-root cloud disk only."""
import grp
import os
from pathlib import Path
import pwd
import shutil
import subprocess as sp
import sys
import time
import uuid

sys.path.insert(0, "/opt/orcaos/rescue")
from orcaos.common import ARCH, CACHE, ETC, ROOT, STATE, atomic, guard, read, require, run, username
from orcaos.packages import copy_cache
from orcaos.network import checks, ready, wait_dhcp
from orcaos.profile import ON_DEMAND, hardware, resolve
from orcaos.transaction import apply
from vm.acquire import acquire


def enroll(info):
    user = username(info["user"])
    require(run("findmnt", "-n", "-o", "SOURCE", "/") == "/dev/vda1", "ROOT-DISK")
    if int(Path("/sys/class/block/vda1/size").read_text()) * 512 < 32 << 30:
        run("growpart", "/dev/vda", "1")
    run("resize2fs", "/dev/vda1")
    machine = Path("/etc/machine-id").read_text().strip()
    marker = ETC/"enrolling.json"
    owner = dict(user=user, machine=machine)
    if not marker.exists():
        # useradd rejects both an existing name and an occupied UID.
        run("useradd", "-u", "1000", "-m", "-s", "/bin/bash", "-G", "sudo", user)
        atomic(marker, owner, 0o600)
    require(read(marker) == owner and pwd.getpwnam(user).pw_uid == 1000 and
            user in grp.getgrnam("sudo").gr_mem, "EXISTING-USER")
    status = run("passwd", "-S", user).split()[1]
    require(status in ("L", "P"), "ACCOUNT-STATE")
    if status == "L":
        print(f"OrcaOS local setup. Choose a password for {user}, the guest administrator.", flush=True)
        sp.run(["passwd", user], check=True)
    key = Path("/etc/ssh/ssh_host_ed25519_key")
    if not key.exists():
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key)
    instance = "orcaos-" + uuid.uuid4().hex
    meta = Path("/var/lib/cloud/data")
    meta.mkdir(parents=True, exist_ok=True)
    atomic(meta/"instance-id", instance)
    atomic(ETC/"instance.json", dict(info, instance=instance, machine=machine))
    marker.unlink()


def download(user, incoming, plan):
    require(wait_dhcp(), "ORCAOS INTERNET UNAVAILABLE dhcp")
    deadline = time.monotonic()+60
    while True:
        failed = [key for key, value in checks(user).items() if value != "ok"]
        if not failed:
            break
        require(time.monotonic() < deadline, "ORCAOS INTERNET UNAVAILABLE "+" ".join(failed))
        time.sleep(2)
    try:
        acquire(ROOT/"locks"/ARCH, incoming, staging=STATE/"staging",
                skip_vendors=ON_DEMAND - plan["vendor"].keys())
    except sp.CalledProcessError as error:
        if error.returncode in (5, 6, 7, 28, 35, 56, 60):
            raise ValueError(f"ORCAOS INTERNET UNAVAILABLE curl exit {error.returncode}") from None
        raise ValueError(f"Locked download failed, curl exit {error.returncode}") from None


def main():
    require(os.getuid() == 0 and sys.stdin.isatty() and ARCH == "amd64" and
            Path("/sys/firmware/efi").is_dir() and run("systemd-detect-virt", "--vm") in ("kvm", "qemu")
            and not Path("/etc/t3os").exists(), "GUEST-ONLY")
    info = read(ETC/"distribution.json")
    plan = resolve(info["profile"])
    hardware(plan)
    STATE.mkdir(exist_ok=True)
    if not (ETC/"instance.json").exists():
        enroll(info)
    user = guard()
    if not CACHE.exists():
        incoming = STATE/"incoming"
        if Path("/sys/class/block/vdb").exists():
            require(Path("/sys/class/block/vdb/ro").read_text().strip() == "1", "READONLY-CACHE")
            run("mount", "-t", "iso9660", "-o", "ro,nosuid,nodev,noexec", "/dev/vdb", "/media")
            try:
                print("OrcaOS verifying private cache", flush=True)
                supplied = STATE/"supplied"
                if supplied.exists():
                    shutil.rmtree(supplied)
                copy_cache(Path("/media"), supplied, ARCH)
                supplied.rename(CACHE)
                if incoming.exists():
                    shutil.rmtree(incoming)
            finally:
                run("umount", "/media")
        else:
            print("OrcaOS downloading and verifying locked packages and tools. "
                  "Reboot this guest to retry an interrupted download.", flush=True)
            download(user, incoming, plan)
            incoming.rename(CACHE)
    CACHE.chmod(0o755)
    apply(info["profile"], resume=(STATE/"pending").exists())
    (ETC/"configured").touch()
    ready(user)


if __name__ == "__main__":
    main()
