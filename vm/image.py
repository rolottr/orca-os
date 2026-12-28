from pathlib import Path
import json
import os
import subprocess as sp
import tempfile

from .acquire import digest, fetch, ROOT


def prepare(arch, cache):
    lock = json.loads((ROOT/"locks/images.json").read_text())
    name = f"ubuntu-26.04-minimal-cloudimg-{arch}.img"
    cache.mkdir(parents=True, mode=0o700, exist_ok=True)
    src = cache/name
    fetch(src, lock["base"]+name, lock[arch], 1 << 30)
    for f in ("SHA256SUMS", "SHA256SUMS.gpg"):
        if not (cache/f).exists():
            sp.run(["curl", "-qfsSL", "--proto", "=https", "-o", cache/f, lock["base"]+f], check=True)
    keys = "/usr/share/keyrings/ubuntu-cloudimage-keyring.gpg"
    sp.run(["gpgv", "--keyring", keys, cache/"SHA256SUMS.gpg", cache/"SHA256SUMS"], check=True)
    if lock[arch]+" *"+name not in (cache/"SHA256SUMS").read_text().splitlines():
        raise ValueError("IMAGE-SIGNATURE")
    info = json.loads(sp.check_output(["qemu-img", "info", "-f", "qcow2", "--output=json", src]))
    if "backing-filename" in info or info["virtual-size"] > 16 << 30 or len(info["children"]) != 1:
        raise ValueError("IMAGE-LAYOUT")
    raw = cache/(arch+".raw")
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        target = Path(tmp)/"disk"
        sp.run(["qemu-img", "convert", "-f", "qcow2", "-O", "raw", src, target], check=True)
        target.chmod(0o400)
        os.replace(target, raw)
    (cache/(arch+".sha256")).write_text(digest(raw)+"\n")


if __name__ == "__main__":
    import sys
    prepare(sys.argv[1], Path(sys.argv[2]))
