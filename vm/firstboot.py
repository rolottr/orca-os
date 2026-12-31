"""Key enrollment for the unbooted, single-root cloud disk only."""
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
from orcaos.common import ARCH, CACHE, ETC, GUEST_VMS, ROOT, STATE, atomic, guard, read, require, run, scaled, username
from orcaos.console import retry_or_raise
from orcaos.packages import copy_cache, required
from orcaos.preinstall import activate_preinstalled
from orcaos.network import checks, finish, wait_dhcp
from orcaos.profile import hardware, resolve
from orcaos.transaction import apply
from vm.acquire import acquire, failure
from vm.cloudinit import operator_key

STEP = "checking the virtual hardware"


def step(name):
    global STEP
    STEP = name


def account(user):
    """Return (uid or None, own group exists) for a name."""
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        uid = None
    try:
        grp.getgrnam(user)
        group = True
    except KeyError:
        group = False
    return uid, group


def uid_free():
    try:
        pwd.getpwuid(1000)
    except KeyError:
        return True
    return False


def create_operator(user, owner):
    """Create the operator with UID 1000 exactly once, even across reboots.

    The marker is written before useradd. Its presence means any account,
    group or home folder of this name was made by an earlier, interrupted
    attempt on this machine and holds no user data yet, so it is removed and
    made again. Without the marker the name, UID and home folder must be free,
    so a home folder that was already on the disk is never removed.
    """
    marker = ETC/"enrolling.json"
    home = Path("/home")/user
    if marker.exists():
        require(read(marker) == owner, "EXISTING-USER")
        uid, group = account(user)
        if uid is not None:
            # Only the account the interrupted attempt made, with the home it gave it.
            require(uid == 1000 and pwd.getpwnam(user).pw_dir == "/home/"+user, "EXISTING-USER")
            code = sp.run(["userdel", "-r", user], stdin=sp.DEVNULL).returncode
            # Exit 12 means userdel could not remove the home folder. That is
            # expected only when useradd stopped before creating it.
            if code not in (0, 12) or (code == 12 and os.path.lexists(home)):
                raise ValueError("USERDEL")
            uid, group = account(user)
        if group:
            run("groupdel", user)
        # No home existed when the marker was written, so a home folder now
        # is one an interrupted useradd made.
        if os.path.lexists(home):
            require(home.is_dir() and not home.is_symlink(), "EXISTING-HOME")
            shutil.rmtree(home)
    else:
        require(account(user) == (None, False) and uid_free(), "EXISTING-USER")
        require(not os.path.lexists(home), "EXISTING-HOME")
        atomic(marker, owner, 0o600)
    require(uid_free(), "EXISTING-USER")
    run("useradd", "-u", "1000", "-m", "-s", "/bin/bash", "-G", "sudo", user)
    require(pwd.getpwnam(user).pw_uid == 1000 and user in grp.getgrnam("sudo").gr_mem, "EXISTING-USER")
    # With an empty ~/.hushlogin, sshd skips Ubuntu's login text, including what PAM collected.
    # /etc/profile.d/orcaos.sh prints the OrcaOS lines instead.
    run("install", "-o", user, "-g", user, "-m", "644", "/dev/null",
        Path(pwd.getpwnam(user).pw_dir)/".hushlogin")


def prepare_root(info):
    root = Path("/dev/disk/by-partlabel/cloudimg-rootfs").resolve()
    require(str(root) == run("findmnt", "-n", "-o", "SOURCE", "/"), "ROOT-DISK")
    block = Path("/sys/class/block")/root.name
    require((block/"partition").read_text().strip() == "1", "ROOT-DISK")
    small = int((block/"size").read_text()) * 512 < 32 << 30
    if "preinstalled" in info:
        require(not small, "PREINSTALLED-DISK-SIZE")
    else:
        if small:
            disk = run("lsblk", "-dnro", "PKNAME", root)
            require(disk and "/" not in disk and len(disk.split()) == 1, "ROOT-DISK")
            run("growpart", "/dev/"+disk, "1")
        run("resize2fs", root)


def enroll(info):
    user = username(info["user"])
    public = operator_key(info)
    if info.get("generic"):
        info["console"] = "console"
    prepare_root(info)
    machine = Path("/etc/machine-id").read_text().strip()
    create_operator(user, dict(user=user, machine=machine, public=public))
    instance = "orcaos-" + uuid.uuid4().hex
    meta = Path("/var/lib/cloud/data")
    meta.mkdir(parents=True, exist_ok=True)
    atomic(meta/"instance-id", instance)
    atomic(ETC/"instance.json", dict(info, instance=instance, machine=machine, public=public))
    (ETC/"enrolling.json").unlink()


def download(user, incoming, plan):
    # Fetch only what this profile installs. Optional modules are fetched when added.
    step("planning the locked packages")
    archives = {entry[2] for entry in required(plan).values()}
    vendors = read(ROOT/"locks"/ARCH/"vendor.json").keys()
    step("waiting for the network")
    require(wait_dhcp(), "ORCAOS INTERNET UNAVAILABLE dhcp")
    deadline = time.monotonic()+scaled(60)
    while True:
        failed = [key for key, value in checks(user).items() if value != "ok"]
        if not failed:
            break
        require(time.monotonic() < deadline, "ORCAOS INTERNET UNAVAILABLE "+" ".join(failed))
        time.sleep(2)
    step("downloading locked packages and tools")
    try:
        acquire(ROOT/"locks"/ARCH, incoming, staging=STATE/"staging",
                skip_vendors=vendors - plan["vendor"].keys(), only=archives)
    except sp.CalledProcessError as error:
        raise ValueError(failure(error)) from error


def main():
    require(os.getuid() == 0 and sys.stdin.isatty() and ARCH in ("amd64", "arm64") and
            Path("/sys/firmware/efi").is_dir() and run("systemd-detect-virt", "--vm") in GUEST_VMS
            and not Path("/etc/t3os").exists(), "GUEST-ONLY")
    info = read(ETC/"distribution.json")
    plan = resolve(info["profile"])
    hardware(plan)
    STATE.mkdir(exist_ok=True)
    # A failure logged before this point creates the folder private. Unprivileged
    # guest commands read state.json in it, so it must stay readable.
    STATE.chmod(0o755)
    if not (ETC/"instance.json").exists():
        step("creating the operator account")
        enroll(info)
    else:
        info["generic"] = read(ETC/"instance.json").get("generic", False)
    # A reboot right after enrollment can leave its marker behind.
    (ETC/"enrolling.json").unlink(missing_ok=True)
    user = guard()
    cache_drive = not info.get("generic") and Path("/sys/class/block/vdb").exists()
    if "preinstalled" in info:
        step("activating preinstalled tools")
        require(not cache_drive, "DETACH-CACHE")
        print("OrcaOS activating preinstalled tools", flush=True)
        activate_preinstalled(info)
        step("checking network and SSH")
        return finish(user)
    require(not (ETC/"preinstalled.json").exists(), "UNEXPECTED-PREINSTALL")
    if not CACHE.exists():
        incoming = STATE/"incoming"
        if cache_drive:
            step("verifying the private cache")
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
    step("installing the selected tools")
    apply(info["profile"], resume=(STATE/"pending").exists())
    step("checking network and SSH")
    finish(user)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        reason = str(error) if type(error) is ValueError else type(error).__name__
        print("ORCAOS SETUP FAILED", f"while {STEP}:", reason, flush=True)
        retry_or_raise(STEP, reason, error)
