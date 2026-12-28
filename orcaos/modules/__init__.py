from http.client import HTTPConnection
from pathlib import Path
import pwd
import os
import re
import shutil
import socket
import subprocess as sp
import time
from ..common import OPT, ROOT, as_user, atomic, read, require, run
from ..guest import manager
from ..access import ssh_config
from . import tailscale


def check(user,name,pins=None):
    if pins is None:
        from ..profile import vendors
        pins=vendors()
    if name=="t3":
        conn = HTTPConnection("127.0.0.1",3773,timeout=4)
        try:
            conn.request("GET","/")
            response = conn.getresponse()
            addresses=[s.split()[3] for s in run("ss","-H","-lnt","sport = :3773").splitlines()]
            return (response.status==200 and b"<html" in response.read(65536).lower() and
                    addresses==["127.0.0.1:3773"])
        finally:
            conn.close()
    if name=="docker":
        uid = pwd.getpwnam(user).pw_uid
        return "rootless" in as_user(user,"docker","-H",f"unix:///run/user/{uid}/docker.sock",
                                      "info","--format","{{json .SecurityOptions}}",timeout=8)
    if name=="browser":
        return pins["chrome"]["version"] in as_user(user,OPT/"current/chrome"/pins["chrome"]["entry"],"--version")
    if name=="desktop":
        return bool(run("which","Xtigervnc","openbox","tigervncpasswd"))
    if name=="tailscale":
        return tailscale.check(pins[name])
    if name.startswith("agent:"):
        ident=name.split(":")[1]
        return pins[ident]["version"] in as_user(user,ident,"--version")
    return True


def browser_policy(enabled):
    profile=Path("/etc/apparmor.d/orcaos-browser")
    restriction=Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    if not enabled:
        if profile.exists():
            run("apparmor_parser","-R",profile)
            profile.unlink()
        return
    require(int(Path("/proc/sys/user/max_user_namespaces").read_text())>0,"BROWSER-USERNS")
    if restriction.exists() and restriction.read_text().strip()=="1":
        require(shutil.which("apparmor_parser") and profile.parent.is_dir(),"BROWSER-APPARMOR")
        binary,=(OPT/"current/chrome").glob("*/chrome")
        require(re.fullmatch(r"/opt/orcaos/[a-f0-9]{32}/chrome/chrome-linux(?:64|-arm64)/chrome",
                             str(binary.resolve())), "BROWSER-PATH")
        atomic(profile,'abi <abi/4.0>,\ninclude <tunables/global>\nprofile orcaos-browser '+
               str(binary.resolve())+' flags=(unconfined) {\n  userns,\n}\n')
        run("apparmor_parser","-r",profile)


def delegate(user, prepare=False):
    uid=pwd.getpwnam(user).pw_uid
    unit=f"user@{uid}.service"
    directory=Path("/etc/systemd/system")/(unit+".d")
    directory.mkdir(exist_ok=True)
    atomic(directory/"90-orcaos-delegate.conf","[Service]\nDelegate=cpu cpuset io memory pids\n")
    run("systemctl","daemon-reload")
    if prepare:
        return
    cgroup=run("systemctl","show",unit,"-p","ControlGroup","--value")
    require(cgroup.endswith("/"+unit), "DOCKER-CGROUP")
    controllers=Path("/sys/fs/cgroup"+cgroup,"cgroup.controllers").read_text().split()
    require({"cpu","memory","pids"}<=set(controllers),"DOCKER-DELEGATION-REBOOT")


def reconcile(user, before, after):
    if "tailscale" in before and "tailscale" not in after:
        tailscale.stop()
    if "browser" in before or "browser" in after:
        browser_policy("browser" in after)
    for name in ("desktop","docker","t3"):
        service = "orcaos-"+name+".service"
        if name in before and name not in after:
            manager(user,"stop",service)
            if name!="desktop":
                manager(user,"disable",service)
        if name not in after or name in before or name=="desktop":
            continue
        if name=="t3":
            require(not run("ss","-Hlnt","sport = :3773"), "T3-PORT-IN-USE")
        if name=="docker":
            for path in ("/etc/subuid","/etc/subgid"):
                require(any(line.startswith(user+":") and int(line.split(":")[-1])>=65536
                            for line in Path(path).read_text().splitlines()), "DOCKER-SUBIDS")
            delegate(user)
            require(os.access("/usr/share/docker.io/contrib/dockerd-rootless.sh",os.X_OK),"DOCKER-ROOTLESS")
            as_user(user,"rootlesskit","--net=slirp4netns","true")
            uid = pwd.getpwnam(user).pw_uid
            atomic(Path("/etc/orcaos/docker-env"),f"DOCKER_HOST=unix:///run/user/{uid}/docker.sock\n")
            atomic(Path("/etc/profile.d/orcaos-docker.sh"),f"export DOCKER_HOST=unix:///run/user/{uid}/docker.sock\n")
        manager(user,"enable","--now",service)
        for _ in range(60):
            try:
                if check(user,name):
                    break
            except (OSError,sp.SubprocessError):
                pass
            time.sleep(2)
        else:
            raise RuntimeError(name+"-STARTUP")
    if "docker" in before and "docker" not in after:
        Path("/etc/orcaos/docker-env").unlink(missing_ok=True)
        Path("/etc/profile.d/orcaos-docker.sh").unlink(missing_ok=True)
    if ("docker" in before) != ("docker" in after):
        ssh_config(user,"docker" in after)
