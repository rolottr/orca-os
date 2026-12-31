"""Build a NoCloud key disk for an OrcaOS image imported into a hypervisor."""
import argparse
from pathlib import Path
import tempfile
import uuid

from .keys import read_public
from .payload import nocloud


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public_key", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--files", action="store_true", help="Write user-data and meta-data in a new directory")
    args = parser.parse_args()
    config = {"ssh_authorized_keys": [read_public(args.public_key)]}
    instance = "orcaos-"+uuid.uuid4().hex
    if args.files:
        args.output.mkdir(mode=0o700)
        return nocloud(args.output, None, config, instance)
    if args.output.exists() or args.output.is_symlink() or args.output.suffix != ".iso":
        parser.error("Choose a new .iso file")
    with tempfile.TemporaryDirectory() as work:
        nocloud(Path(work), args.output, config, instance)


if __name__ == "__main__":
    main()
