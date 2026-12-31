"""Shared helpers: a scripted fake Docker CLI and a loader for the bin/ scripts."""
import base64
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
import textwrap

ROOT = Path(__file__).resolve().parents[1]


def load_script(name, folder="bin"):
    """Import a bin/ or tools/ script (no .py suffix) as a module without running main()."""
    path = ROOT/folder/name
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def docker_archive(label, tag=None, extra=None):
    """A gzipped docker save archive (OCI layout) whose index blob proves its image ID.

    Return (archive bytes, image ID, index blob). Register the blob with
    FakeDocker.register so docker save can write the same image again."""
    import gzip
    import io
    import tarfile
    blob = json.dumps({"orcaos test image": label}).encode()
    image = "sha256:"+hashlib.sha256(blob).hexdigest()
    entry = {"digest": image}
    if tag:
        entry["annotations"] = {"io.containerd.image.name": "docker.io/library/"+tag,
                                "org.opencontainers.image.ref.name": tag.partition(":")[2]}
    files = [("index.json", json.dumps({"manifests": [entry]}).encode()), ("blobs/sha256/"+image[7:], blob)]
    if extra:
        files.append(("manifest.json", json.dumps([{"RepoTags": [tag, extra]}]).encode()))
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return gzip.compress(out.getvalue(), mtime=0), image, blob


FIXTURES = ROOT/"tests/fixtures"


def efi_vars():
    """A fresh OVMF_VARS_4M.fd, as vm/launch.py copies it for a new guest (Ubuntu 26.04 ovmf)."""
    import gzip
    return gzip.decompress((FIXTURES/"OVMF_VARS_4M.fd.gz").read_bytes())


def overlay(backing="/opt/base.qcow2"):
    """A real QCOW2 overlay that names backing as its base, with two written clusters.

    Made by Ubuntu 26.04's qemu-img create -f qcow2 -F qcow2 -b /opt/base.qcow2 and
    qemu-io. qemu-img check reports no errors on it."""
    import gzip
    return set_backing(gzip.decompress((FIXTURES/"overlay.qcow2.gz").read_bytes()), backing)


def set_backing(disk, backing):
    """Rename an overlay's base in its header only, like qemu-img rebase -u."""
    import struct
    offset, size = struct.unpack_from(">QI", disk, 8)
    name = os.fsencode(backing)
    disk = bytearray(disk)
    disk[offset:offset+max(size, len(name))] = name.ljust(max(size, len(name)), b"\0")
    struct.pack_into(">I", disk, 16, len(name))
    return bytes(disk)


def host_key(folder):
    """Return a real OpenSSH Ed25519 public key line."""
    key = Path(folder)/"hostkey"
    sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(key)],
           check=True, stdin=sp.DEVNULL)
    return " ".join(key.with_suffix(".pub").read_text().split()[:2])


FAKE_DOCKER = r'''
import base64, hashlib, io, json, sys, os, re, tarfile, time
state_path = os.environ["FAKE_DOCKER_STATE"]
state = json.load(open(state_path))
args = sys.argv[1:]
while args and args[0] in ("--config", "--host"):
    args = args[2:]
state["calls"].append(args)

def save():
    json.dump(state, open(state_path, "w"))

def done(text="", code=0, error=""):
    save()
    if text:
        print(text)
    if error:
        print(error, file=sys.stderr)
    sys.exit(code)

def tar_bytes(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for name, data in files:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type, info.mode = tarfile.DIRTYPE, 0o700
                archive.addfile(info)
            else:
                info.size, info.mode = len(data), 0o600
                archive.addfile(info, io.BytesIO(data))
    return out.getvalue()

def new_volume(name, labels):
    state["volumes"][name] = {"Name": name, "Driver": "local", "Options": None, "Labels": labels,
                              "CreatedAt": "%.6f" % time.time()}

if args[:2] == ["volume", "ls"]:
    label = args[-1].removeprefix("label=")
    key, _, value = label.partition("=")
    done("\n".join(v for v, meta in state["volumes"].items() if meta["Labels"].get(key) == value))
if args[0] == "load" and args[-1].endswith("image.tar"):
    # An image saved by ID comes back under the same ID.
    with tarfile.open(args[-1]) as archive:
        image = json.load(archive.extractfile("index.json"))["manifests"][0]["digest"]
    state["images"].setdefault(image, image)
    done("Loaded image ID: "+image)
if args[0] == "load":
    # A release archive: docker save output, gzipped. Its OCI index names the image ID.
    try:
        with tarfile.open(args[-1]) as archive:
            image = json.load(archive.extractfile("index.json"))["manifests"][0]["digest"]
    except (tarfile.TarError, KeyError, ValueError):
        done(code=1, error="Error response from daemon: unexpected EOF")
    tag = state["archive_tag"]
    if "displaced" in state:
        print("The image "+tag+" already exists, renaming the old one with ID "+state["displaced"]+" to empty string")
    state["images"][tag] = image
    done("Loaded image: "+tag)
if args[:2] == ["image", "inspect"]:
    if args[2] == "--format":
        ref = args[4]
        image = state["images"].get(ref, ref if ref in state["images"].values() else None)
        if image is None:
            done(code=1, error="Error: No such image: " + ref)
        # Like Docker, answer exactly the fields the format asks for.
        os_, arch = state["platform"].split("/")
        done(args[3].replace("{{.Id}}", image).replace("{{.Os}}", os_).replace("{{.Architecture}}", arch))
    ref = args[2]
    image = state["images"].get(ref, ref if ref in state["images"].values() else None)
    if image is None:
        done(code=1, error="Error: No such image: " + ref)
    os_, arch = state["platform"].split("/")
    done(json.dumps([{"Id": image, "Os": os_, "Architecture": arch,
                      "Config": {"Labels": state.get("labels", {}).get(image, {})}}]))
if args[:2] == ["image", "tag"]:
    state["images"][args[3]] = args[2]
    done()
if args[:2] == ["image", "rm"]:
    # Like Docker: removing a tag leaves the image under its other names.
    if args[2] not in state["images"]:
        done(code=1, error="Error response from daemon: No such image: " + args[2])
    done("Untagged: " + state["images"].pop(args[2]))
if args[:2] == ["version", "--format"]:
    done(state["platform"])
if args[0] == "info":
    done(state.get("resources", str(64 << 30)+" 8"))
if args[:2] == ["volume", "create"]:
    # Like Docker, an existing volume of the same name is returned unchanged.
    if args[-1] not in state["volumes"]:
        new_volume(args[-1], dict(a.split("=", 1) for a in args[2:-1] if a != "--label"))
    done(args[-1])
if args[:2] == ["volume", "inspect"]:
    if args[2] not in state["volumes"]:
        done(code=1, error="Error response from daemon: get %s: no such volume" % args[2])
    done(json.dumps([state["volumes"][args[2]]]))
if args[:2] == ["volume", "rm"]:
    state["volumes"].pop(args[2], None)
    state.setdefault("contents", {}).pop(args[2], None)
    done(args[2])
if args[:2] == ["container", "inspect"]:
    if args[2] not in state.setdefault("containers", {}):
        done(code=1)
    done(json.dumps([state["containers"][args[2]]]))
if args[0] == "create":
    name = args[args.index("--name")+1]
    volume, target, mode = args[args.index("-v")+1].split(":")
    labels = dict(args[i+1].split("=", 1) for i, a in enumerate(args) if a == "--label")
    state.setdefault("containers", {})[name] = {
        "Name": "/"+name, "Image": args[-1], "Config": {"Image": args[-1], "Labels": labels},
        "Mounts": [{"Type": "volume", "Name": volume, "Destination": target, "RW": mode != "ro"}]}
    done("container-"+name)
if args[0] == "save":
    # An OCI layout as docker save writes with the containerd image store: the
    # image ID is the digest of the top index blob.
    out, image = args[args.index("-o")+1], args[-1]
    blob = base64.b64decode(state.get("blobs", {}).get(image, ""))
    index = json.dumps({"schemaVersion": 2, "manifests": [{"digest": image}]}).encode()
    with open(out, "wb") as stream:
        stream.write(tar_bytes([("index.json", index), ("blobs/sha256/"+image.split(":")[1], blob)]))
    done()
if args[0] == "ps":
    name = args[-1].removeprefix("name=^/").removesuffix("$")
    done(name if name in state.get("running", []) else "")
if args[0] == "run" and "--entrypoint" in args and args[args.index("--entrypoint")+1] == "tar":
    volume = next(a for a in args if a.endswith(":/state") or a.endswith(":/state:ro")).split(":")[0]
    contents = state.setdefault("contents", {})
    if volume not in state["volumes"]:
        # docker run -v NAME creates a missing volume, empty and without labels.
        new_volume(volume, {})
    if "-cSf" in args:
        data = base64.b64decode(contents.get(volume, ""))
        if not data and args[-1] != ".":
            done(code=2, error="tar: %s: Cannot stat: No such file or directory" % args[-1])
        sys.stdout.flush()
        sys.stdout.buffer.write(data or tar_bytes([]))
        done()
    contents[volume] = base64.b64encode(sys.stdin.buffer.read()).decode()
    if state.get("fail_import"):
        done(code=2)
    done()
if args[0] == "run":
    joined = " ".join(args)
    if "--entrypoint=/usr/bin/python3" in args and "/dev/kvm" in args[-1]:
        # bin/orcaos-start probes KVM on an x86-64 Linux host that has /dev/kvm. This
        # engine answers like one that cannot open it, unless a test sets "kvm".
        state.setdefault("kvm_probes", []).append(args)
        if state.get("kvm") and "--device=/dev/kvm" in args:
            done(state["kvm"])
        done(code=1, error="Traceback (most recent call last):\nPermissionError: [Errno 13] Permission denied: '/dev/kvm'")
    if "--entrypoint=/usr/bin/grep" in args:
        done(f"MemTotal: {(64 << 30) >> 10} kB\nMemAvailable: {(60 << 30) >> 10} kB")
    match = re.search(r"ORCAOS_GUEST=prepare:(\S+)", joined)
    if match:
        # Like vm/launch.py: the guest folder in the volume, named by the VM's UUID and key.
        volume = next(a for a in args if a.endswith(":/state")).split(":")[0]
        public = next(a for a in args if a.startswith("ORCAOS_PUBLIC_KEY=")).split("=", 1)[1]
        state.setdefault("contents", {})[volume] = base64.b64encode(tar_bytes([
            ("guest", None), ("guest/uuid", match[1].encode()), ("guest/base", b"0"*64+b"\n/opt/base.qcow2\n"),
            ("guest/efi", base64.b64decode(state["efi"])), ("guest/disk.qcow2", base64.b64decode(state["disk"])),
            ("guest/identity.pub", public.encode()+b"\n")])).decode()
        done("ORCAOS INITIALIZED "+match[1])
    state["runs"].append(args)
    save()
    print("OrcaOS starting", flush=True)
    print("ORCAOS READY", flush=True)
    print("ORCAOS SSH orca "+state["host_key"], flush=True)
    sys.exit(0)
done("unexpected "+" ".join(args), 2)
'''


class FakeDocker:
    """A file-backed stand-in for the docker CLI with the commands bin/orcaos-start uses."""

    def __init__(self, folder, platform="linux/amd64", host_key="", archive_tag=""):
        self.folder = Path(folder)
        self.script = self.folder/"docker.py"
        self.script.write_text(FAKE_DOCKER)
        self.state = self.folder/"docker.json"
        self.state.write_text(json.dumps(dict(calls=[], runs=[], images={}, volumes={}, platform=platform,
                                              host_key=host_key, archive_tag=archive_tag,
                                              disk=base64.b64encode(overlay()).decode(),
                                              efi=base64.b64encode(efi_vars()).decode())))
        os.environ["FAKE_DOCKER_STATE"] = str(self.state)
        self.command = [sys.executable, str(self.script)]

    def data(self):
        return json.loads(self.state.read_text())

    def edit(self, change):
        data = self.data()
        change(data)
        self.state.write_text(json.dumps(data))

    def register(self, content):
        """An image whose ID is the digest of content, which docker save writes as its index blob."""
        image = "sha256:"+hashlib.sha256(content).hexdigest()
        self.edit(lambda data: data.setdefault("blobs", {}).__setitem__(image, base64.b64encode(content).decode()))
        return image


FAKE_SSH = """import json, os, sys
with open(os.environ["FAKE_SSH_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
"""

FAKE_QEMU_LAUNCHER = """import os, sys
from pathlib import Path
args = sys.argv[1:]
state = Path(args[args.index("--state") + 1])
guest = state/"guest"
if not guest.exists():
    # Like vm/launch.py on a first start: a private folder with the VM's firmware
    # variables, UUID, base identity, overlay disk and SSH identity.
    import hashlib
    from vm.keys import create_identity
    from tests.support import efi_vars, overlay
    base = Path(args[args.index("--base") + 1])
    state.mkdir(mode=0o700, exist_ok=True)
    guest.mkdir(mode=0o700)
    (guest/"efi").write_bytes(efi_vars())
    (guest/"uuid").write_text("4c0f3a54-6d3e-4b1e-9c55-1f0d8b0c2a11")
    (guest/"base").write_text(hashlib.sha256(base.read_bytes()).hexdigest() + "\\n" + str(base) + "\\n")
    (guest/"disk.qcow2").write_bytes(overlay(str(base)))
    create_identity(guest)
with open(state/"launches", "a") as log:
    log.write(" ".join(args) + "\\n")
print("OrcaOS starting", flush=True)
print("ORCAOS READY", flush=True)
print("ORCAOS SSH orca " + os.environ["FAKE_HOST_KEY"], flush=True)
"""

# Runs the real starter as __main__ after replacing only the host's QEMU:
# the Linux, QEMU and firmware check, the memory check and vm/launch.py.
QCOW2_PRELUDE = """from vm import downloads
downloads.host_ready = lambda *a, **k: None
downloads.check_host = lambda cores, memory, hint="": None
downloads.run_direct.__defaults__ = (downloads.Path(sys.argv.pop(1)),)
"""

# Logs its arguments. rebase -u changes only the overlay's header, as qemu-img does.
FAKE_QEMU_IMG = """import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["FAKE_QEMU_IMG_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["rebase", "-u"]:
    from tests.support import set_backing
    disk = Path(args[-1])
    disk.write_bytes(set_backing(disk.read_bytes(), args[args.index("-b") + 1]))
"""


def without_release_key(test, folder):
    """For in-process tests: trust no release key, whatever this checkout's
    release/allowed_signers holds, so an unsigned SHA256SUMS is accepted."""
    from unittest import mock
    from vm import release
    path = Path(folder)/"no_release_key"
    path.write_text("# no release key\n")
    patcher = mock.patch.object(release, "SIGNERS", path)
    patcher.start()
    test.addCleanup(patcher.stop)


NO_RELEASE_KEY = """from pathlib import Path
from vm import release
release.SIGNERS = Path({allowed!r})
"""


class Starter:
    """Run bin/orcaos-start (or another kit script) on a private terminal with fake docker and ssh.

    Only programs outside the kit are faked. The script's own parser, main()
    and error handling run unchanged.
    """

    def __init__(self, folder, platform="linux/amd64", archive_tag=""):
        self.folder = Path(folder)
        self.home = self.folder/"home"
        self.home.mkdir(mode=0o700)
        self.bin = self.folder/"fakebin"
        self.bin.mkdir()
        self.docker = FakeDocker(self.folder, platform=platform, host_key=host_key(self.folder),
                                 archive_tag=archive_tag)
        self.host_key = self.docker.data()["host_key"]
        for name, source in (("docker", FAKE_DOCKER), ("ssh", FAKE_SSH), ("qemu-img", FAKE_QEMU_IMG)):
            script = self.bin/name
            script.write_text("#!"+sys.executable+"\n"+source)
            script.chmod(0o755)
        self.launcher = self.folder/"launch.py"
        # The starter runs vm/launch.py with python3 -I, so name the kit root here.
        self.launcher.write_text(f"import sys\nsys.path.insert(0, {str(ROOT)!r})\n"+FAKE_QEMU_LAUNCHER)
        self.ssh_log = self.folder/"ssh.log"
        self.no_key = self.folder/"no_release_key"
        self.no_key.write_text("# no release key\n")
        keygen = shutil.which("ssh-keygen")
        self.env = dict(PATH=os.pathsep.join([str(self.bin), str(Path(keygen).parent), "/usr/bin", "/bin"]),
                        HOME=str(self.home), FAKE_DOCKER_STATE=str(self.docker.state),
                        FAKE_SSH_LOG=str(self.ssh_log), FAKE_HOST_KEY=self.host_key,
                        FAKE_QEMU_IMG_LOG=str(self.folder/"qemu-img.log"),
                        DOCKER_HOST="unix:///fake/docker.sock", LANG="C.UTF-8")

    def run(self, *args, qcow2=False, script="bin/orcaos-start", timeout=60, prelude=""):
        """Return (exit status, combined output).

        prelude is Python run first in the same process, for example to make
        writes fail. The script then runs as __main__ with its own arguments.
        The release key file is always an explicit one with no key, so the
        tests behave the same whether or not this checkout trusts a release
        key. A prelude may name another, see tests/test_release.py.
        """
        import pty
        import select
        import time
        first = self.folder/"prelude.py"
        first.write_text("import runpy, sys\n" + NO_RELEASE_KEY.format(allowed=str(self.no_key)) +
                         (QCOW2_PRELUDE if qcow2 else "") + textwrap.dedent(prelude) +
                         f"\nsys.argv[0] = {str(ROOT/script)!r}\n"
                         f"runpy.run_path({str(ROOT/script)!r}, run_name='__main__')\n")
        command = [sys.executable, "-B", str(first), *([str(self.launcher)] if qcow2 else []), *args]
        master, slave = pty.openpty()
        proc = sp.Popen(command, stdin=slave, stdout=slave, stderr=slave, cwd=str(self.folder),
                        env=dict(self.env, PYTHONPATH=str(ROOT)), start_new_session=True)
        os.close(slave)
        chunks = []
        deadline = time.monotonic() + timeout
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError("starter timed out: " + b"".join(chunks).decode(errors="replace"))
                if select.select([master], [], [], min(left, 0.5))[0]:
                    try:
                        data = os.read(master, 65536)
                    except OSError:
                        data = b""
                    if not data:
                        break
                    chunks.append(data)
                elif proc.poll() is not None:
                    break
            code = proc.wait(timeout=max(1, deadline - time.monotonic()))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)
        return code, b"".join(chunks).decode(errors="replace").replace("\r\n", "\n")
