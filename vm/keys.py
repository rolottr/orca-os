"""Per-VM operator identity and the private QEMU link."""
import base64
import os
from pathlib import Path
import re
import stat
import subprocess as sp

UPLINK_MAC = "52:54:00:12:34:56"
MANAGEMENT_MAC = "52:54:00:00:00:22"
MANAGEMENT_ADDRESS = "10.0.3.15"
MANAGEMENT_GATEWAY = "10.0.3.2"


def public_key(text):
    # Accept a single OpenSSH Ed25519 public key, never options or multiple lines.
    match = re.fullmatch(r"ssh-ed25519[ \t]+([A-Za-z0-9+/]{68})(?:[ \t]+[^\r\n\0]*)?\r?\n?", text)
    if not match or not base64.b64decode(match[1]).startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
        raise ValueError("Supply one OpenSSH Ed25519 public key")
    return "ssh-ed25519 "+match[1]


def read_public(path):
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_size > 8192:
        raise ValueError("Expected a regular SSH public key file")
    return public_key(path.read_text())


def identity(folder):
    path = folder/"identity"
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.getuid()
            or meta.st_mode & 0o077):
        raise ValueError("Restore the private SSH identity with mode 0600")
    result = sp.check_output(["ssh-keygen", "-y", "-P", "", "-f", path], text=True, stdin=sp.DEVNULL)
    if public_key(result) != read_public(folder/"identity.pub"):
        raise ValueError("SSH key mismatch. Restore the original keypair")
    return path


def create_identity(folder, public=None):
    path = folder/"identity"
    if os.path.lexists(path) or os.path.lexists(folder/"identity.pub"):
        raise ValueError("Refusing to overwrite an SSH identity")
    if public is None:
        sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-C", "", "-N", "", "-f", path],
               stdin=sp.DEVNULL, check=True)
        identity(folder)
    else:
        with (folder/"identity.pub").open("x") as file:
            file.write(public_key(public)+"\n")
    return read_public(folder/"identity.pub")


def qemu_network(port, mac=UPLINK_MAC, public=None):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Invalid SSH port")
    args = ["-nic", "user,model=virtio-net-pci,ipv6=off,mac="+mac,
            "-nic", f"user,model=virtio-net-pci,mac={MANAGEMENT_MAC},restrict=on,ipv6=off,"
            f"net=10.0.3.0/24,hostfwd=tcp:127.0.0.1:{port}-{MANAGEMENT_ADDRESS}:22"]
    if public:
        # Keep the trust input independent of installer, cache and target disk order.
        args += ["-smbios", "type=1,serial=orcaos:"+public_key(public).split()[1]]
    return args


def firmware_key():
    try:
        serial = Path("/sys/class/dmi/id/product_serial").read_text().strip()
    except FileNotFoundError:
        return None
    if not serial.startswith("orcaos:"):
        return None
    return public_key("ssh-ed25519 "+serial.removeprefix("orcaos:"))
