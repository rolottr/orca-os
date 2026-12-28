"""Invoked only by the instance-bound, read-only NoCloud seed."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys

def need(ok):
    if not ok:
        raise SystemExit("BOOTSTRAP-REFUSED")


seed = Path("/mnt/orcaos")
info = json.loads((seed/"instance.json").read_text())
dest = Path("/opt/orcaos/rescue")
etc = Path("/etc/orcaos")
state = Path("/var/lib/orcaos")
need(os.getuid() == 0 and sp.check_output(["systemd-detect-virt","--vm"], text=True).strip() in ("qemu","kvm","apple")
     and not Path("/etc/t3os").exists() and not etc.exists() and
     info["instance"] == Path("/var/lib/cloud/data/instance-id").read_text().strip() and
     info["arch"] == sp.check_output(["dpkg", "--print-architecture"], stdin=sp.DEVNULL, text=True).strip() and
     'VERSION_ID="26.04"' in Path("/etc/os-release").read_text() and
     Path("/sys/class/block/vdb/ro").read_text().strip() == "1" and
     Path("/sys/class/block/vdc/ro").read_text().strip() == "1")
src = Path("/run/payload")
need(hashlib.sha256((src/"manifest.json").read_bytes()).hexdigest() == info["manifest"])
for name, digest in json.loads((src/"manifest.json").read_text()).items():
    need(hashlib.sha256((src/name).read_bytes()).hexdigest() == digest)
sys.path.insert(0, str(src))
from orcaos.packages import copy_cache
from orcaos.profile import hardware, resolve

need(not state.exists() and not dest.exists())
try:
    hardware(resolve(json.loads((seed/"profile.json").read_text()), info["arch"]))
except ValueError as error:
    if str(error) in ("HW-SSE42-REQUIRED", "HW-X86-V3-REQUIRED", "HW-ARM64-DOTPROD-LSE-REQUIRED"):
        print("ORCAOS PRECHECK", str(error), "UNACTIVATED", flush=True)
        sp.run(["systemctl", "poweroff", "--no-block"], check=True)
    raise

generators = Path("/etc/systemd/system-generators")
generators.mkdir(exist_ok=True)
(generators/"systemd-ssh-generator").symlink_to("/dev/null")
sp.run(["systemctl", "stop", "sshd-*.socket"], check=True)
sp.run(["systemctl", "mask", "--now", "ssh.service", "ssh.socket"], check=True)
sp.run(["systemctl", "daemon-reload"], check=True)
shutil.copytree(src, dest)
for file in ("guest/launch", "guest/browser", "bin/orcaos"):
    (dest/file).chmod(0o755)
Path("/usr/local/bin/orcaos").symlink_to(dest/"bin/orcaos")
info["machine"] = Path("/etc/machine-id").read_text().strip()
etc.mkdir()
state.mkdir()
(etc/"instance.json").write_text(json.dumps(info))
sp.run(["chmod", "755", "/opt/orcaos", dest, state, etc], check=True)
(etc/"initial.json").write_bytes((seed/"profile.json").read_bytes())
sp.run(["mount", "-o", "ro,nosuid,nodev,noexec", "/dev/vdc", "/media"], check=True)
print("ORCAOS caching", flush=True)
copy_cache(Path("/media"), state/"cache", info["arch"])
sp.run(["umount", "/media"], check=True)
for path in (dest, state/"cache"):
    sp.run(["chmod", "-R", "u+rwX,go+rX,go-w", path], check=True)
Path("/etc/cloud/cloud-init.disabled").touch()
console = info["console"]
drop = Path("/etc/systemd/system")/("serial-getty@"+console+".service.d")
drop.mkdir(parents=True, exist_ok=True)
(drop/"orcaos.conf").write_text("[Service]\nExecStart=\nExecStart=-/sbin/agetty --autologin "+
                              info["user"]+" --noclear %I linux\n")
sp.run(["systemctl", "daemon-reload"], check=True)
try:
    from orcaos.guest import check_sudo_rules
    check_sudo_rules()
    candidate = Path("/etc/sudoers.d/99-orcaos.new")
    candidate.write_text(info["user"]+" ALL=(ALL:ALL) NOPASSWD: ALL\n")
    candidate.chmod(0o440)
    sp.run(["visudo", "-cf", candidate], check=True, stdout=sp.DEVNULL)
    candidate.replace(candidate.with_suffix(""))
    sp.run(["visudo", "-c"], check=True, stdout=sp.DEVNULL)
    with Path("/run/orcaos-apply.log").open("xb") as log:
        os.fchmod(log.fileno(),0o600)
        with sp.Popen(["/usr/local/bin/orcaos", "apply", "--profile", str(etc/"initial.json")],
                      stdout=log, stderr=sp.STDOUT) as result:
            while True:
                try:
                    result.wait(timeout=45)
                    break
                except sp.TimeoutExpired:
                    print("ORCAOS APPLY IN PROGRESS",flush=True)
    if result.returncode:
        print("ORCAOS APPLY FAILED (see /run/orcaos-apply.log)", flush=True)
        raise SystemExit(1)
    from orcaos.network import ready
    ready(info["user"])
finally:
    sp.run(["systemctl", "restart", "serial-getty@"+console+".service"], check=True)
