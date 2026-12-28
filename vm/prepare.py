"""Run in the unprivileged acquisition container, never in the offline test container."""
import argparse
import json
import os
from pathlib import Path
import tempfile
from .acquire import acquire, fetch, ROOT, digest
from .image import prepare
from .payload import iso

parser = argparse.ArgumentParser()
parser.add_argument("arch",choices=("arm64","amd64"))
parser.add_argument("scratch",type=Path)
args = parser.parse_args()
os.umask(0o077)
if os.geteuid()==0 or not Path("/.dockerenv").exists():
    parser.error("Use a non-root disposable acquisition container")
dest = args.scratch/"images"
dest.mkdir(mode=0o700,parents=True,exist_ok=True)
prepare(args.arch,dest)
update=json.loads((ROOT/"e2e/pnpm-forward.json").read_text())
fetch(dest/"qualification-pnpm.tgz",update["url"],update["sha256"],update["size"])
cache=args.scratch/"cache"/args.arch
acquire(ROOT/"locks"/args.arch,cache)
target=dest/(args.arch+".iso")
with tempfile.TemporaryDirectory(dir=dest) as work:
    image=Path(work)/"data.iso"
    iso(cache,image,"ORCAOS")
    image.chmod(0o400)
    image.replace(target)
(target.with_suffix(".iso.sha256")).write_text(digest(target)+"\n")
print("Prepared",args.arch,digest(target))
