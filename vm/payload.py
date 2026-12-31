import json
import platform
import shutil
import subprocess as sp
import uuid
import tarfile

from orcaos.common import ROOT, username, require, sha, read
from orcaos.profile import resolve
from .keys import read_public
from orcaos.network import guest_files, netplan


def iso(src, out, label):
    if platform.system() == "Darwin":
        sp.run(["hdiutil", "makehybrid", "-o", out, "-iso", "-joliet", "-default-volume-name",
                label, src], check=True)
    else:
        sp.run(["xorriso", "-as", "mkisofs", "-quiet", "-iso-level", "3", "-J", "-R",
                "-V", label, "-o", out, src], check=True)


PAYLOAD = """
LICENSE NOTICE.md release/VERSION release/upgrade.json bin/orcaos profiles/developer.json profiles/developer-blood.json profiles/minimal.json
catalog/modules/workloads.json catalog/packages.json
locks/amd64/apt.json locks/amd64/apt-index.json locks/amd64/apt-snapshot.json locks/amd64/vendor.json
locks/arm64/apt.json locks/arm64/apt-index.json locks/arm64/apt-snapshot.json locks/arm64/vendor.json
locks/images.json locks/media.json locks/tailscale.json
guest/AGENTS.md guest/browser guest/browser.cjs guest/docker-ready guest/firewall.nft guest/launch guest/monitor guest/ready guest/server
guest/systemd/user/orcaos-desktop.service guest/systemd/user/orcaos-docker.service
guest/systemd/user/orcaos-server.service guest/systemd/user/orcaos-t3.service
orcaos/__init__.py orcaos/access.py orcaos/artifact.py orcaos/channel.py orcaos/checkpoint.py orcaos/cli.py
orcaos/common.py orcaos/console.py orcaos/errors.py orcaos/desktop/__init__.py orcaos/desktop/adapter.py orcaos/doctor.py orcaos/guest.py
orcaos/desktop/controls.py orcaos/desktop/x11.py
orcaos/modules/__init__.py orcaos/modules/tailscale.py orcaos/network.py orcaos/packages.py orcaos/preinstall.py orcaos/profile.py orcaos/recovery.py orcaos/terminal.py orcaos/updates.py
orcaos/release.py orcaos/migration.py
orcaos/transaction.py orcaos/wizard.py vm/__init__.py vm/acquire.py vm/keys.py vm/cloudinit.py
release/allowed_signers vm/release.py
""".split()


def source(name):
    src = ROOT/name
    require(src.is_file() and src.resolve() == src, "UNSAFE-INPUT")
    return src


def payload(dest):
    manifest = {}
    for name in PAYLOAD:
        src = source(name)
        target = dest/name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
        manifest[name] = sha(target)
    path = dest/"manifest.json"
    path.write_text(json.dumps(manifest, sort_keys=True))
    return sha(path)


def observer(out, update=None):
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        if update is not None:
            pin=source("e2e/pnpm-forward.json")
            item=read(pin)
            require(update.is_file() and not update.is_symlink() and update.stat().st_size==item["size"]
                    and sha(update)==item["sha256"],"UPDATE-FIXTURE")
            archive.add(pin,arcname="scenarios/pnpm-forward.json")
            archive.add(update,arcname="scenarios/pnpm-forward.tgz")
        for name in ("browser.cjs", "builds.py", "core.py", "guest.py", "management.py", "peer.py", "rfb.py",
                     "session.py", "workloads.py"):
            archive.add(source("e2e/scenarios/"+name), arcname="scenarios/"+name)


def nocloud(path, output, config, instance):
    (path/"meta-data").write_text("instance-id: "+instance+"\nlocal-hostname: orcaos\n")
    (path/"user-data").write_text("#cloud-config\n"+json.dumps(config)+"\n")
    if output is not None:
        iso(path, output, "cidata")


def seed(vm, arch, profile, user="orca", backend="vz", test=False, update=None, *, mac):
    resolve(profile, arch)
    username(user)
    path = vm/"seed"
    path.mkdir()
    tty = "hvc0" if backend == "vz" else ("ttyS0" if arch == "amd64" else "ttyAMA0")
    instance = "orcaos-"+uuid.uuid4().hex
    commit = (ROOT/"REVISION").read_text().strip() if (ROOT/"REVISION").exists() else sp.check_output(
        ["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip()
    info = dict(instance=instance, arch=arch, user=user, console=tty, commit=commit,
                manifest=payload(path/"payload"))
    if test:
        with (path/"observer.tgz").open("xb") as out:
            observer(out,update)
    with tarfile.open(path/"files.tgz", "w:gz") as archive:
        archive.add(path/"payload", arcname="payload")
    shutil.rmtree(path/"payload")
    info["public"] = read_public(vm/"identity.pub")
    (path/"instance.json").write_text(json.dumps(info))
    private_nic = backend == "qemu"
    (path/"network-config").write_text(json.dumps(netplan(mac, private_nic))+"\n")
    (path/"profile.json").write_text(json.dumps(profile))
    shutil.copyfile(source("vm/seed/bootstrap.py"), path/"bootstrap.py")
    bootstrap = ("set -eu; systemctl stop serial-getty@"+tty+".service; exec >/dev/"+tty+" 2>&1; echo ORCAOS-BOOT; systemd-detect-virt --vm; "
                 "test \"$(cat /var/lib/cloud/data/instance-id)\" = "+instance+"; "
                 "mkdir -p /mnt/orcaos; mount -o ro,nosuid,nodev,noexec /dev/vdb /mnt/orcaos; "
                 "cd /mnt/orcaos; echo '"+sha(path/"bootstrap.py")+"  bootstrap.py' | sha256sum -c -; "
                 "echo '"+sha(path/"instance.json")+"  instance.json' | sha256sum -c -; "
                 "echo '"+sha(path/"profile.json")+"  profile.json' | sha256sum -c -; "
                 "echo '"+sha(path/"files.tgz")+"  files.tgz' | sha256sum -c -; "
                 "tar -C /run -xzf files.tgz; python3 -I bootstrap.py")
    if test:
        cmd = "echo '"+sha(path/"observer.tgz")+"  observer.tgz' | sha256sum -c -; tar -C /opt -xzf observer.tgz; chmod -R a+rX /opt/scenarios; "
        bootstrap = bootstrap.replace("python3 -I bootstrap.py",cmd+"python3 -I bootstrap.py")
    config = dict(users=[dict(name=user, lock_passwd=True, shell="/bin/bash", groups=[])],
                  disable_root=True, ssh_pwauth=False, ssh_import_id=[],
                  package_update=False, package_upgrade=False, apt={"preserve_sources_list": True},
                  # The Ubuntu SSH socket checks this sentinel before first activation.
                  write_files=[dict(path="/etc/ssh/sshd_not_to_be_run", content="OrcaOS\n"),
                               *(dict(path="/"+name, content=content) for name, content in guest_files(arch))],
                  runcmd=[["sh", "-c", bootstrap]])
    nocloud(path, vm/"seed.iso", config, instance)
    return info
