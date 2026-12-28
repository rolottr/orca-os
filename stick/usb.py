"""Virtual removable storage only. No raw device path is ever accepted."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import stat

p = argparse.ArgumentParser()
p.add_argument("iso",type=Path)
p.add_argument("--scratch",type=Path,required=True)
p.add_argument("--sha256",required=True)
group=p.add_mutually_exclusive_group(required=True)
group.add_argument("--inspect",action="store_true")
group.add_argument("--dry-run",action="store_true")
group.add_argument("--image-file")
args=p.parse_args()
src=args.iso
if src.is_symlink() or not src.is_file() or src.stat().st_size < 1<<30:
    p.error("Expected a complete regular ISO")
d=args.scratch
if d.is_symlink() or not d.is_dir() or d.stat().st_uid!=os.getuid() or d.stat().st_mode & 0o077:
    p.error("Expected private scratch directory")


def checksum(stream):
    h=hashlib.sha256()
    for chunk in iter(lambda:stream.read(1<<20),b""):
        h.update(chunk)
    return h.hexdigest()


with os.fdopen(os.open(src,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode) or checksum(f)!=args.sha256:
        p.error("ISO integrity")
    print("Verified",args.sha256, f.tell(),"bytes")
    if args.image_file:
        name=args.image_file
        if not name or Path(name).name!=name or name in (".",".."):
            p.error("Provide a new filename within scratch")
        fd=os.open(d,os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            flags=os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_RDWR
            with os.fdopen(os.open(name,flags,0o600,dir_fd=fd),"w+b") as output:
                f.seek(0)
                shutil.copyfileobj(f,output,1<<20)
                output.flush()
                os.fsync(output.fileno())
                output.seek(0)
                if checksum(output)!=args.sha256:
                    p.error("Readback mismatch. Discard the result")
            os.fsync(fd)
        finally:
            os.close(fd)
        print("Virtual USB image verified")
