"""Read the operator key from local cloud-init media without running cloud-init."""
import json
import os
from pathlib import Path
import stat
import tempfile

from orcaos.common import require, run
from .keys import firmware_key, public_key

USER_DATA = {"cidata": "user-data", "config-2": "openstack/latest/user_data"}
MISSING = ("Missing operator SSH key. Attach one NoCloud or ConfigDrive disk with "
           "one Ed25519 public key in ssh_authorized_keys and retry.")
LIMIT = 256 << 10
# The VPS writer ISO saves the key the operator confirmed on its console here.
LOCAL = Path("/etc/orcaos/operator.pub")


def cloud_key(text):
    if text.startswith("#cloud-config"):
        _, _, text = text.partition("\n")
    require(text.strip(), MISSING)
    if text.lstrip().startswith("{"):
        config = json.loads(text)
    else:
        import yaml  # Supplied by Ubuntu's cloud-init package in the guest.
        try:
            config = yaml.safe_load(text)
        except yaml.YAMLError:
            raise ValueError("Invalid cloud-init user-data. Check ssh_authorized_keys.") from None
    keys = config.get("ssh_authorized_keys") if isinstance(config, dict) else None
    require(isinstance(keys, list) and len(keys) == 1 and isinstance(keys[0], str), MISSING)
    return public_key(keys[0])


def seed_key():
    run("udevadm", "settle", "--timeout=30")
    devices = json.loads(run("lsblk", "-Jlp", "-o", "PATH,LABEL,FSTYPE"))["blockdevices"]
    seeds = [d for d in devices if (d.get("label") or "").lower() in USER_DATA
             and d["fstype"] in ("iso9660", "vfat")]
    require(len(seeds) == 1, MISSING)
    disk = seeds[0]
    with tempfile.TemporaryDirectory(dir="/run") as folder:
        run("mount", "-t", disk["fstype"], "-o", "ro,nodev,nosuid,noexec,nosymfollow", disk["path"], folder)
        try:
            path = Path(folder)/USER_DATA[disk["label"].lower()]
            require(path.is_file() and path.stat().st_size <= LIMIT, MISSING)
            return cloud_key(path.read_text(encoding="utf-8"))
        finally:
            run("umount", folder)


def local_key():
    meta = LOCAL.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and meta.st_size <= 8192 and
            not meta.st_mode & 0o022, "Invalid /etc/orcaos/operator.pub. Write one Ed25519 public key again.")
    return public_key(LOCAL.read_text(encoding="utf-8"))


def operator_key(info):
    key = firmware_key()
    if key is not None:
        return key
    key = local_key() if os.path.lexists(LOCAL) else seed_key()
    info["generic"] = True
    return key
