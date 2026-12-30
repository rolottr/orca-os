from pathlib import Path
import json
import shutil
import subprocess as sp
import sys

here = Path("/cdrom/orcaos")
target = Path("/target")
if not Path("/run/orcaos-approved").is_file() or not target.is_mount() or (target/"etc/t3os").exists():
    raise SystemExit("REFUSED")
dest = target/"opt/orcaos/rescue"
shutil.copytree(here/"payload", dest)
for file in ("bin/orcaos","guest/launch","guest/browser"):
    (dest/file).chmod(0o755)
(target/"usr/local/bin/orcaos").symlink_to("/opt/orcaos/rescue/bin/orcaos")
etc = target/"etc/orcaos"
etc.mkdir()
shutil.copyfile(here/"intent.json",etc/"intent.json")
shutil.copyfile(here/"enroll.py",dest.parent/"enroll.py")
intent = json.loads((etc/"intent.json").read_text())
cache = here/"cache" if intent["layer"] else Path("/run/orcaos-inputs")
sys.path.insert(0, str(dest))
from orcaos.packages import copy_cache
from orcaos.network import stage_network
copy_cache(cache, target/"var/lib/orcaos/cache", intent["arch"])
tty = "ttyS0" if intent["arch"]=="amd64" else "ttyAMA0"
intent["console"]=tty
(etc/"intent.json").write_text(json.dumps(intent))
for folder in (dest.parent, etc, target/"var/lib/orcaos"):
    folder.chmod(0o755)
for folder in (dest, target/"var/lib/orcaos/cache"):
    sp.run(["chmod","-R","u+rwX,go+rX,go-w",folder],check=True)
system = target/"etc/systemd/system"
(system/"orcaos-enroll.service").write_text(f"""[Unit]
Wants=network-online.target chrony.service systemd-resolved.service dbus.service systemd-logind.service systemd-user-sessions.service
After=network-online.target chrony.service systemd-resolved.service local-fs.target dbus.service systemd-logind.service systemd-user-sessions.service
OnFailure=poweroff.target
ConditionPathExists=!/etc/orcaos/setup-complete
[Service]
Type=oneshot
TimeoutStartSec=0
TTYPath=/dev/{tty}
StandardInput=tty-force
StandardOutput=tty
StandardError=tty
ExecStart=/usr/bin/python3 -I /opt/orcaos/enroll.py
[Install]
WantedBy=multi-user.target
""")
(target/"etc/cloud").mkdir(exist_ok=True)
(target/"etc/cloud/cloud-init.disabled").touch()
sp.run(["systemctl","--root",target,"enable","orcaos-enroll.service"],check=True)
grub = target/"etc/default/grub.d"
grub.mkdir(exist_ok=True)
(grub/"91-orcaos-console.cfg").write_text(f'GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX console={tty},115200"\n')
sp.run(["curtin","in-target","--target=/target","--","update-grub"],check=True)
generators = system.parent/"system-generators"
generators.mkdir(exist_ok=True)
(generators/"systemd-ssh-generator").symlink_to("/dev/null")
sp.run(["systemctl","--root",target,"mask","ssh.socket","ssh.service",f"serial-getty@{tty}.service"],check=True)
stage_network(target, intent["arch"])
# Blood needs the enrolled home and Tailscale has a separate, online pin.
profile = intent["profile"]
if "blood" not in profile["languages"] and "tailscale" not in profile["modules"]:
    intent["preinstalled"] = intent["lock"]
    (etc/"intent.json").write_text(json.dumps(intent))
    sp.run(["curtin", "in-target", "--target=/target", "--", "python3", "-I",
            "/opt/orcaos/rescue/orcaos/preinstall.py"], check=True)
    for key in (target/"etc/ssh").glob("ssh_host_*"):
        key.unlink()
sp.run(["systemctl","--root",target,"enable","systemd-networkd","systemd-resolved",
        "systemd-networkd-wait-online","chrony"],check=True)
with open("/dev/console","w") as console:
    print("ORCAOS STAGED",file=console,flush=True)
