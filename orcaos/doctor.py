import json
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import secrets
import time
import subprocess as sp
from .common import ARCH, CACHE, ETC, OPT, ROOT, STATE, as_user, guard, read, require, run, scaled, sha
from .guest import MEMORY_HINT, health, manager, memory_low, check_sudo_rules
from .profile import CORE, VENDOR, hardware, resolve
from . import channel, network, updates
from .transaction import SKILLS_FIX, SKILLS_MARK, missing_skills


def hwcheck(plan):
    flags = hardware(plan)
    efi = Path("/sys/firmware/efi")
    secure = list((efi/"efivars").glob("SecureBoot-*"))
    mem = int(Path("/proc/meminfo").read_text().split("MemTotal:")[1].split()[0])//1024
    storage = json.loads(run("lsblk", "-bJ", "-o", "NAME,TYPE,SIZE,RO,RM,TRAN,MODEL"))["blockdevices"]
    return dict(arch=ARCH, kernel=platform.release(), uefi=efi.exists(), flags=flags,
                secure_boot=bool(secure[0].read_bytes()[-1]) if secure and os.getuid()==0 else "unchecked",
                memory_mib=mem, free_mib=shutil.disk_usage("/").free >> 20,
                storage=[{k:d[k] for k in ("type","size","ro","rm","tran","model")} for d in storage],
                network_count=len(list(Path("/sys/class/net").glob("*")))-1,
                unbound_nics=sum(not (p/"device/driver").exists() for p in Path("/sys/class/net").glob("*")
                                 if p.name != "lo"),
                render_nodes=len(list(Path("/dev/dri").glob("renderD*"))),
                rfkill=len(list(Path("/sys/class/rfkill").glob("*"))),
                input_devices=len(list(Path("/sys/class/input").glob("event*"))),
                active_swap=len(Path("/proc/swaps").read_text().splitlines())>1)


# Wanted install or hold, fully installed, no error flag. A held package is
# installed at its version; holding only stops upgrades.
INSTALLED = ("ii ", "hi ")


def installed_versions(pins):
    """Return the packages installed newer than their pin, or None if any is not
    healthy: missing, removed with its configuration left (rc), half-installed,
    half-configured, flagged for reinstallation or older than its pin.

    A persistent VM may receive Ubuntu updates. A package newer than its pin is healthy.
    """
    if not pins:
        return []
    result = sp.run(["dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Package}\t${Version}\n", *sorted(pins)],
                    stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True, timeout=180)
    # dpkg-query exits 1 when a name has no record at all and still lists the others.
    if result.returncode not in (0, 1):
        raise sp.CalledProcessError(result.returncode, "dpkg-query")
    found = {}
    for row in result.stdout.splitlines():
        status, name, version = row.split("\t")
        found.setdefault(name, []).append((status, version))
    newer = []
    for pkg, pinned in sorted(pins.items()):
        rows = found.get(pkg, [])
        versions = {version for _, version in rows}
        if not rows or any(status not in INSTALLED for status, _ in rows) or len(versions) != 1:
            return None
        version = versions.pop()
        if version == pinned:
            continue
        if sp.run(["dpkg", "--compare-versions", version, "gt", pinned], stdin=sp.DEVNULL).returncode:
            return None
        newer.append(pkg)
    return newer


def managed_sudo(user):
    def rpc(*args):
        data = json.loads(as_user(user, "orca-ide", *args, "--json", timeout=60, stderr=sp.DEVNULL))
        require(data["ok"], "RPC")
        return data["result"]

    worktrees = rpc("worktree","list")["worktrees"]
    if not worktrees:
        return "unchecked"
    challenge = secrets.token_hex(8)
    command = ("test -t 0 && test \"$(id -u)\" -ne 0 && "
               "grep -Eq '^NoNewPrivs:[[:space:]]+0$' /proc/self/status && "
               "sudo -k && test \"$(timeout 10 sudo -n id -u </dev/null)\" = 0 && "
               "sudo -k && test \"$(timeout 10 sudo id -u </dev/null)\" = 0 && "
               "printf 'proof-%s\\n' "+challenge+"; sleep 60")
    handle = rpc("terminal","create","--worktree","path:"+worktrees[0]["path"],
                 "--command",command)["terminal"]["handle"]
    try:
        until = time.monotonic()+45
        while time.monotonic()<until:
            data = rpc("terminal","read","--terminal",handle)["terminal"]
            if "proof-"+challenge in " ".join(data["tail"]):
                return "ok"
            time.sleep(2)
        return "unhealthy"
    finally:
        rpc("terminal","close","--terminal",handle)


def kernel_stalls():
    """Summarize recent blocked-task warnings without returning process names."""
    pattern = r"INFO: task .+?:[0-9]+ blocked(?: in I/O wait)? for more than ([0-9]+) seconds"
    try:
        result = sp.run(["journalctl", "--quiet", "--no-pager", "--output=cat", "--since=-30d",
                         "--lines=100", "_TRANSPORT=kernel", "--grep", pattern],
                        stdin=sp.DEVNULL, capture_output=True, text=True, timeout=20)
        # With --grep, no matching entries gives exit status 1 and no diagnostic.
        if result.stderr or result.returncode not in (0, 1) or (result.returncode and result.stdout):
            return "unavailable"
        seconds = [int(value) for value in re.findall(pattern, result.stdout)]
        return dict(warnings=len(seconds), longest_threshold_seconds=max(seconds, default=0))
    except (ValueError, OSError, sp.SubprocessError):
        return "unavailable"


def readable(report):
    """A short plain doctor report. orcaos doctor --json gives the full one."""
    checks = report.get("checks", {})
    failed = sorted(k for k, v in checks.items() if v != "ok" and not (k == "managed_sudo" and v == "unchecked"))
    status = "healthy" if report.get("healthy") else "needs attention"
    name = f"OrcaOS {report['version']} ({report['commit'][:12]})" if "commit" in report else "OrcaOS"
    lines = [f"{name}: {status}"]
    network = [k for k in ("dhcp", "dns", "https", "clock") if checks.get(k) != "ok"]
    lines.append("Network: " + ("ok" if not network else "problem with " + ", ".join(network)))
    if "unit" in checks:
        server = checks.get("unit") == checks.get("rpc_loopback") == "ok"
        lines.append("Orca Server: " + ("running" if server else "not answering"))
    if "reserve_mib" in report:
        lines.append(f"Disk: {report['reserve_mib'] >> 10} GiB of reserve free"
                     + (f", rescue snapshot {report['snapshot_percent']:.0f}% full" if "snapshot_percent" in report
                        else "")
                     + (f", Docker uses {report['docker_mib'] >> 10} GiB" if "docker_mib" in report else ""))
    if "skills" in checks:
        missing = report.get("skills_missing")
        lines.append("Skills: " + ("installed" if checks["skills"] == "ok" else
                                   "missing " + ", ".join(missing) if missing else checks["skills"]))
    security = report.get("security_updates")
    if isinstance(security, dict):
        if "unavailable" in security:
            lines.append("Security updates: status unavailable")
        else:
            lines.append("Security updates: " + ("automatic" if security.get("automatic") else
                                                 "not automatic: " + "; ".join(security.get("problems", [])))
                         + (", restart needed for " + ", ".join(security["restart_required"])
                            if security.get("restart_required") else ""))
    if "tool_updates" in report:
        lines.append(f"Tool updates: {report['tool_updates']}")
    if failed:
        lines.append("Failing checks: " + ", ".join(failed))
    for key, label in (("repair", "Next"), ("skills_fix", "Fix skills"), ("notice", "Notice")):
        if report.get(key):
            lines.append(f"{label}: {report[key]}")
    lines.append("Full report: orcaos doctor --json")
    return "\n".join(lines) + "\n"


def doctor():
    user = guard()
    state = read(STATE/"state.json") if (STATE/"state.json").exists() else None
    connectivity = network.checks(user)
    if not state:
        return {"healthy":False, "checks":connectivity, "repair":"resume initial apply", "pending":(STATE/"pending").exists()}
    plan = state["plan"]
    checks = connectivity.copy()
    report = {"checks":checks, "arch":ARCH, "lock":plan["lock"], "generation":state["generation"]}

    def probe(name, test):
        try:
            checks[name] = "ok" if test() else "unhealthy"
        except (ValueError, KeyError, OSError, sp.SubprocessError):
            checks[name] = "unavailable"

    build = read(ETC/"build.json")
    report.update(commit=build["commit"], version=build.get("version", "unknown"))
    report["image"]=(read(ROOT/"locks/media.json")[ARCH][1] if (ETC/"intent.json").exists()
                     else read(ROOT/"locks/images.json")[ARCH])
    probe("firewall", lambda: all("policy drop" in run("nft","list","chain","inet","orcaos",chain)
                                  for chain in ("input","forward")))
    probe("hardware", lambda: report.update(hardware=hwcheck(plan)) is None)
    probe("system_units", lambda: not run("systemctl","--failed","--no-legend","--plain"))
    report["kernel_stalls"] = kernel_stalls()
    probe("inherited_rules", lambda: check_sudo_rules() is None)

    def listening():
        addresses=[line.split()[3] for line in run("ss","-Hlnt").splitlines()]
        expected={"127.0.0.1:6768"}
        info=read(ETC/"instance.json")
        if info.get("generic"):
            expected.add("0.0.0.0:22")
        elif info.get("public") and info["console"]!="hvc0":
            from .access import MANAGEMENT_ADDRESS
            expected.add(MANAGEMENT_ADDRESS+":22")
        report["tcp_count"]=len(addresses)
        return expected.issubset(addresses) and all(addr.startswith(("127.","[::1]:"))
                        or addr in expected for addr in addresses)

    report["recovery_free_mib"]=shutil.disk_usage(OPT).free>>20
    probe("recovery_space",lambda:report["recovery_free_mib"]>=4096)
    probe("management",lambda:run("/usr/sbin/sshd","-t","-f",ETC/"sshd")=="" and
          run("systemctl","is-active","orcaos-ssh.socket")=="active" and
          (ETC/"authorized").read_text()==read(ETC/"instance.json")["public"]+"\n" and
          all(run("passwd","-S",account).split()[1]=="L" for account in (user,"root")) and
          not run("systemctl","list-units","--no-legend","--state=active",
                  "sshd-*.socket","ssh.socket","ssh.service"))
    if (ETC/"enrolled").exists():
        from .checkpoint import inspect
        def storage():
            vg,vols=inspect()
            report["reserve_mib"]=int(float(vg["vg_free"]))>>20
            if "rescue" in vols:
                report["snapshot_percent"]=float(vols["rescue"]["data_percent"])
                return report["snapshot_percent"]<80
            return report["reserve_mib"]>=8192
        probe("lvm",storage)
    if "docker" in plan["groups"]:
        def docker_usage():
            data=Path(pwd.getpwnam(user).pw_dir)/".local/share/docker"
            report["docker_mib"]=int(run("du","-sm","--",data).split()[0])
            return True
        probe("docker_storage",docker_usage)
    probe("pending", lambda: not (STATE/"pending").exists())
    probe("selection", lambda: read(ETC/"profile.json")==plan["profile"] and
          plan==resolve(plan["profile"]) and
          (OPT/"current").resolve()==OPT/state["generation"])
    probe("apt", lambda: not run("dpkg","--audit") and run("apt-get","check") is not None)
    def packages():
        newer = installed_versions(plan["packages"])
        report["updated_packages"] = newer or []
        return newer is not None
    probe("packages", packages)
    try:
        # Information only: a pending restart or disabled updates never make the guest unhealthy.
        report["security_updates"] = updates.report()
    except (ValueError, OSError, sp.SubprocessError) as error:
        report["security_updates"] = {"unavailable": type(error).__name__}
    # Information only: available tool updates or an unreachable channel never make the guest unhealthy.
    if connectivity.get("https") == "ok":
        report["tool_updates"] = channel.doctor_line(state, arch=plan["arch"], timeout=scaled(10))
    else:
        report["tool_updates"] = "unavailable (https)"
    def skills():
        report["skills_missing"] = missing_skills(user)
        if report["skills_missing"]:
            report["skills_fix"] = SKILLS_FIX
            return False
        SKILLS_MARK.unlink(missing_ok=True)
        return True
    probe("skills", skills)
    probe("rpc_loopback", lambda: health(user, diagnostic=True) is None)
    probe("unit", lambda: manager(user,"is-active","orcaos-server.service")=="active")
    probe("user_units", lambda: not manager(user,"--failed","--no-legend","--plain"))
    probe("listeners",listening)
    probe("sudo", lambda: as_user(user,"sudo","-k") == "" and as_user(user,"sudo","-n","id","-u")=="0")
    try:
        require(checks["unit"] == checks["rpc_loopback"] == checks["listeners"] == "ok", "SERVER")
        checks["managed_sudo"] = managed_sudo(user)
    except (ValueError, KeyError, OSError, sp.SubprocessError):
        checks["managed_sudo"] = "unavailable"
    for name,item in plan["vendor"].items():
        probe("cache."+name, lambda: sha(CACHE/item["sha256"])==item["sha256"])
        if "entry" in item:
            if name == "blood":
                path = Path(pwd.getpwnam(user).pw_dir)/".blood/default/blood"
                probe("blood_store", lambda: path.resolve().parent.name=="v"+item["version"] and
                      len(list((path.parent.parent/"toolchains").glob("v*")))==1)
            else:
                path = OPT/"current"/name/item["entry"]
            probe("binary."+name, lambda: sha(path)==item["executable"])
    tools = list(CORE)
    if "developer" in plan["groups"]:
        tools.extend(VENDOR["developer"])
    for name in tools:
        probe("version."+name, lambda: plan["vendor"][name]["version"] in
              as_user(user,name,"--version",timeout=scaled(30)))
    from .modules import check
    for name in plan["profile"]["modules"]:
        probe("module."+name, lambda: check(user,name,plan["vendor"]))
    if checks.get("module.tailscale") == "unhealthy":
        from .modules.tailscale import failure
        reason = failure()
        if reason:
            report["tailscale_failure"] = reason
    report["healthy"] = all(v=="ok" for k,v in checks.items() if not (k=="managed_sudo" and v=="unchecked"))
    if any(v != "ok" for v in connectivity.values()):
        report["repair"]="Check guest DHCP, DNS, UTC time and verified HTTPS, then rerun doctor"
    elif checks.get("pending")!="ok":
        report["repair"]=updates.PAUSED
    elif checks["unit"]!="ok" or checks["rpc_loopback"]!="ok":
        report["repair"]=("Check systemctl --user status orcaos-server.service and the redacted server log "
                          "~/.local/state/orcaos/server.log, then rerun doctor")
    elif [k for k, v in checks.items() if v != "ok" and k != "managed_sudo"] == ["skills"]:
        report["repair"]="As the guest operator without sudo, run: "+SKILLS_FIX
    elif "tailscale_failure" in report:
        report["repair"]="Run orcaos tailscale up from a private terminal to restore the locked settings"
    elif not report["healthy"]:
        report["repair"]="Inspect pending transaction, verify offline cache and resume or restore a stopped checkpoint"
    elif report["security_updates"].get("restart_required"):
        report["notice"]="Installed security updates need a restart. Save your work, then run sudo reboot"
    elif memory_low(plan["profile"]["modules"]):
        report["notice"]=MEMORY_HINT
    return report
