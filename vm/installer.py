"""Boot thin amd64 or arm64 media with its verified cache, or resume the installed guest."""
import os
from pathlib import Path
import shutil
import sys
import tempfile

from orcaos.common import atomic, read, require, sha
from orcaos.packages import hashes
from .acquire import acquire, ROOT
from .distribute import ARCH, cache_image
from .launch import main, regular


def prepare_cache(state, arch=ARCH):
    cache = state/"cache.iso"
    receipt = state/"cache.json"
    locks = ROOT/"locks"/arch
    pins = {name: sha(locks/name) for name in ("apt.json", "vendor.json")}
    if any(path.exists() or path.is_symlink() for path in (cache, receipt)):
        message = "Invalid installer cache. Restore the matching cache.iso and cache.json or supply --cache."
        require(cache.is_file() and receipt.is_file(), message)
        require(read(regular(receipt)) == dict(locks=pins, iso=sha(regular(cache))), message)
        return cache

    if sys.platform == "linux" and not shutil.which("xorriso"):
        raise ValueError("Install xorriso before preparing the installer cache, or supply --cache.")
    inputs = state/"inputs"
    print("Preparing the private installer cache", flush=True)
    acquire(locks, inputs, staging=state/"staging")
    with tempfile.TemporaryDirectory(dir=state) as work:
        target = Path(work)/"cache.iso"
        cache_image(inputs, target, arch=arch)
        atomic(Path(work)/"cache.json", dict(locks=pins, iso=sha(target)), 0o600)
        os.link(target, cache)
        os.link(Path(work)/"cache.json", receipt)
    # cache_image checked this exact set. Never recursively remove a user directory.
    for digest in hashes(arch):
        (inputs/digest).unlink()
    inputs.rmdir()
    return cache


def drives(args):
    arch = args.arch or ARCH
    result = ["-drive", "if=none,id=target,format=qcow2,file=disk.qcow2",
              "-device", "virtio-blk-pci,drive=target,serial=orcaos-0,bootindex=2"]
    if args.media:
        media = regular(args.media)
        cache = regular(args.cache or prepare_cache(args.state, arch=arch))
        result += ["-drive", f"if=none,id=cache,format=raw,readonly=on,file={cache}",
                   "-device", "virtio-blk-pci,drive=cache,serial=orcaos-1",
                   "-drive", f"if=none,id=boot,format=raw,readonly=on,file={media}"]
        if args.usb:
            result += ["-device", "qemu-xhci", "-device", "usb-storage,drive=boot,removable=on,bootindex=1"]
        else:
            result += ["-device", "virtio-scsi-pci", "-device", "scsi-cd,drive=boot,bootindex=1"]
    return result


if __name__ == "__main__":
    sys.exit(main(drives))
