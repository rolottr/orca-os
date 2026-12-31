import json
import os
import re
import shutil
import subprocess as sp
import sys
import time
import uuid

from .artifact import stage
from . import release as release_pins
from .common import ARCH, CACHE, ETC, OPT, ROOT, STATE, as_user, atomic, guard, progress, read, require, run, scaled, writer
from .modules import delegate, reconcile
from .guest import configure, health, manager
from .network import wait_dhcp
from .packages import apt_apply, apt_preflight, missing_archives, shared_packages, verify
from .packages import resolve as resolve_packages
from .profile import hardware, resolve

PENDING = STATE/"pending"
CURRENT = STATE/"state.json"


def activate(target):
    link = OPT/(".link-"+uuid.uuid4().hex)
    link.symlink_to(target)
    os.replace(link, OPT/"current")


def record(event, data):
    print("ORCAOS "+event, flush=True)
    with (STATE/"journal").open("a") as out:
        print(json.dumps(dict(time=int(time.time()), event=event, **data)), file=out)
        out.flush()
        os.fsync(out.fileno())


def inventory():
    return run("dpkg-query", "-W", "-f=${db:Status-Abbrev} ${Package} ${Version}\\n").splitlines()


def fetch_vendor(item):
    from vm.acquire import failure, fetch
    require(wait_dhcp(), "ORCAOS INTERNET UNAVAILABLE dhcp")
    path = CACHE/item["sha256"]
    staging = STATE/"staging"
    staging.mkdir(mode=0o700, exist_ok=True)
    for stale in staging.glob(f".orcaos-{item['sha256']}-*.part"):
        if not stale.is_symlink() and stale.is_file():
            stale.unlink(missing_ok=True)
    try:
        fetch(path, item["url"], item["sha256"], item["size"], staging)
    except sp.CalledProcessError as error:
        raise ValueError(failure(error)) from error
    verify(path, item["sha256"], item["size"])


def fetch_archives(resolved):
    """Download the archives a resolved plan installs and the cache lacks.

    A thin guest caches only its own profile's packages, so adding a module
    fetches more. Each file is checked against its SHA-256: the locked one, or
    for a security build the one in Ubuntu's signed index, see packages.resolve().
    """
    from vm.acquire import failure, fetch, sources
    missing = missing_archives(resolved)
    if not missing:
        return
    require(wait_dhcp(), "ORCAOS INTERNET UNAVAILABLE dhcp")
    print(f"ORCAOS downloading {len(missing)} locked packages", flush=True)
    staging = STATE/"staging"
    staging.mkdir(mode=0o700, exist_ok=True)
    locks = release_pins.locks(ROOT, ARCH)
    try:
        done = 0
        for count, (version, filename, digest, size) in enumerate(missing.values(), 1):
            fetch(CACHE/digest, sources(locks, filename), digest, size, staging)
            verify(CACHE/digest, digest, size)
            done += int(size)
            progress(f"Downloaded {count}/{len(missing)} packages, {done >> 20} MiB", last=count == len(missing))
    except sp.CalledProcessError as error:
        raise ValueError(failure(error)) from error


def save(state, previous):
    plan = state["plan"]
    info = read(ETC/"instance.json")
    atomic(STATE/(state["generation"]+".json"), state)
    atomic(ETC/"profile.json", plan["profile"])
    atomic(ETC/"build.json", dict(upstream=UPSTREAM,
                                  profile=plan["profile"], lock=plan["lock"],
                                  **state.get("release", dict(commit=info["commit"],
                                      version=(ROOT/"release/VERSION").read_text().strip()))))
    if previous and previous != state["generation"]:
        atomic(STATE/"previous", previous+"\n", 0o600)
    atomic(CURRENT, state)


def finish(state):
    keep = {state["generation"]}
    if (STATE/"previous").exists():
        keep.add((STATE/"previous").read_text().strip())
    require((OPT/"current").resolve()==OPT/state["generation"],"CURRENT-DRIFT")
    for line in (STATE/"journal").read_text().splitlines():
        try:
            name=json.loads(line).get("generation","")
        except json.JSONDecodeError:
            continue
        if not re.fullmatch("[0-9a-f]{32}",name) or name in keep:
            continue
        directory = OPT/name
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory)
        (STATE/(name+".json")).unlink(missing_ok=True)
    PENDING.unlink(missing_ok=True)


def idle(user):
    if manager(user,"show","orcaos-server.service","-p","ActiveState","--value") in ("inactive","failed"):
        return
    status = json.loads(as_user(user,"orca-ide","terminal","list","--json"))
    require(status["ok"] and not status["result"]["truncated"] and
            status["result"]["totalCount"]==0, "CLOSE-MANAGED-TERMINALS")
    require(not manager(user,"list-units","--no-legend","--plain","--state=active",
                        "orcaosdesk*.service","orcaosdesk*.slice"), "STOP-DESKTOPS")


# The upstream t3os commit ("docs: release 0.0.8") that OrcaOS derives from,
# recorded in each guest's build.json. Update it when rebasing on a newer Orca.
UPSTREAM = "d40d76f0d684dceb67251a382da00bfffab57d78"
SKILL_AGENTS = "claude,codex,grok,antigravity,opencode2"
SKILLS = ("skills", "install", "--all", "--agent", SKILL_AGENTS)
SKILLS_FIX = "orca-ide "+" ".join(SKILLS)
# Shown at login until a later install or orcaos doctor finds every skill in place.
SKILLS_MARK = ETC/"skills-incomplete"


def install_skills(user, attempts=2):
    """Install the bundled Orca skills for all five CLIs. Never fails setup."""
    for attempt in range(attempts):
        if attempt:
            print("OrcaOS retrying the Orca skills install", flush=True)
            time.sleep(5)
        try:
            report = json.loads(as_user(user, "orca-ide", *SKILLS, "--json",
                                        timeout=scaled(60, 5), stderr=sp.DEVNULL))
            summary = report["summary"]
            if report["executed"] and summary["ok"] and not report["notInstalled"]:
                SKILLS_MARK.unlink(missing_ok=True)
                if summary["leftAloneCount"]:
                    print("ORCAOS WARNING Some Orca skill locations were skipped. Check your existing skills.",
                          file=sys.stderr, flush=True)
                return True
        except (OSError, sp.SubprocessError, ValueError, KeyError, TypeError):
            pass
    atomic(SKILLS_MARK, SKILLS_FIX+"\n")
    print("ORCAOS WARNING Orca skill installation incomplete. As the guest operator, run: "+SKILLS_FIX,
          file=sys.stderr, flush=True)
    return False


def missing_skills(user):
    """Bundled skills not in place for every CLI, from a dry run that changes nothing."""
    reply = json.loads(as_user(user, "orca-ide", *SKILLS, "--dry-run", "--json",
                               timeout=scaled(60, 5), stderr=sp.DEVNULL))
    # keep: in place. leave: a folder the operator owns under that name, reported by install.
    missing = {skill["name"] for skill in reply["plan"]["skills"]
               for op in skill["ops"] if op["kind"] not in ("keep", "leave")}
    missing.update(item if isinstance(item, str) else item["name"] for item in reply["notInstalled"])
    return sorted(missing)


def switch(user, generation, before, after, *, restore_t3=False, refresh_skills=False, restart_server=True):
    activate(OPT/generation)
    if not before or refresh_skills:  # Re-sync bundled skills on first boot or Orca Server changes.
        install_skills(user)
    if restore_t3 and "t3" in after and "t3" not in before:
        # A removal can be interrupted before its service stop. Stop only
        # the managed unit, then require a free port as for a fresh start.
        manager(user, "stop", "orcaos-t3.service")
    reconcile(user, before, after)
    if restart_server:
        manager(user, "restart", "orcaos-server.service")
    health(user)


def apply(p, resume=False, overrides=None, expected=None, release=None, fetch_updates=False, server_rollback=False):
    user = guard()
    with writer(STATE), release_pins.selected(release, resume) as release:
        old = read(CURRENT) if CURRENT.exists() else None
        if expected is not None:
            require(old and old["generation"]==expected, "STALE-PLAN")
        if overrides is None:
            overrides = old.get("overrides",{}) if old else {}
        interrupted = read(PENDING) if PENDING.exists() else None
        require(not resume or interrupted, "NO-PENDING-TRANSACTION")
        if interrupted:
            require(resume and interrupted["plan"]["profile"]==p,"RESUME-OR-ROLLBACK")
            if fetch_updates:
                require(not release and interrupted["plan"]["packages"] == old["plan"]["packages"]
                        and interrupted["plan"]["groups"] == old["plan"]["groups"], "RESUME-OR-ROLLBACK")
            overrides = interrupted["overrides"]
            require(not run("dpkg","--audit"),"CHECKPOINT-REQUIRED")
        plan = resolve(p, overrides=overrides)
        hardware(plan)
        if interrupted:
            require(interrupted["plan"]==plan, "RESUME-LOCK")
        before = old["plan"]["groups"] if old else []
        active = old["plan"]["vendor"] if old else {}
        deferred = []
        for name,item in plan["vendor"].items():
            path = CACHE/item["sha256"]
            # Newly selected catalog pins, or channel updates when fetch_updates is set,
            # may be missing from cache; manual manifest updates must be pre-staged.
            can_fetch = (
                ((name not in active or release) and name not in overrides and (old or name == "tailscale"))
                or (fetch_updates and name in overrides)
            )
            if can_fetch and not path.exists() and not path.is_symlink():
                deferred.append(item)
            else:
                verify(path, item["sha256"], item["size"])
        if old and plan==old["plan"] and not interrupted and not release:
            require((OPT/"current").resolve()==OPT/old["generation"],"CURRENT-DRIFT")
            health(user)
            return old
        previous = old["plan"]["packages"] if old else {}
        orca_changed = old is not None and old["plan"]["vendor"]["orca-ide"] != plan["vendor"]["orca-ide"]
        rollback_to = interrupted.get("server_rollback") if interrupted else (
            old["generation"] if orca_changed and fetch_updates and server_rollback and not release else None)
        # Updating coding clients or Developer tools alone stages a new generation
        # for the next start without restarting Orca Server or stopping open sessions.
        restart_server = (not old or plan["groups"] != before
                          or plan["packages"] != previous or orca_changed)
        require(shutil.disk_usage(OPT).free > (4 << 30)+plan["staging_bytes"]*3, "SPACE")
        if old and restart_server:
            idle(user)
        generation = uuid.uuid4().hex
        txn = dict(generation=generation, lock=plan["lock"])
        baseline = interrupted["baseline"] if interrupted else inventory()
        owned = set(old.get("owned", [])) if old else set()
        candidates = (set(previous)-set(plan["packages"])) & owned
        shared = shared_packages(candidates)
        removed = candidates-shared
        prepared = None
        tool_resume = (interrupted and old and not release and plan["profile"] == old["plan"]["profile"]
                       and plan["groups"] == before and baseline == inventory())
        if plan["packages"] != previous or (interrupted and not tool_resume):
            record("preflight", txn)
            # One resolution for the download and the final dry run.
            resolved = resolve_packages(plan, sorted(removed))
            fetch_archives(resolved)
            prepared = apt_preflight(plan, sorted(removed), resolved)
        else:
            require(not run("dpkg","--audit"),"CHECKPOINT-REQUIRED")
        if old:
            for item in deferred:
                fetch_vendor(item)
        # Refusals above leave an active generation alone. A retry retains
        # the original intent and baseline until recovery actually succeeds.
        if not interrupted:
            atomic(PENDING,dict(plan=plan,overrides=overrides,baseline=baseline,generation=generation,
                                release=release, server_rollback=rollback_to),0o600)
        record("packages", txn)
        if old and "docker" in plan["groups"] and "docker" not in old["plan"]["groups"]:
            delegate(user)
        if prepared is not None:
            changes, added = apt_apply(plan, prepared)
            initial = {line.split()[1] for line in baseline if line.startswith("ii ")}
            owned = (owned-removed).union(added,set(plan["packages"])-initial)
        else:
            changes = {}
        if not old:
            # Minimal media can need the offline core packages for curl and CA roots.
            for item in deferred:
                fetch_vendor(item)
            configure(user)
        record("staging", txn)
        switching=False
        switch_kw = {}
        if orca_changed:
            switch_kw["refresh_skills"] = True
        if not restart_server:
            switch_kw["restart_server"] = False
        try:
            # A caller's private umask must not hide root-owned executables from the guest.
            previous_mask=os.umask(0o022)
            try:
                stage(user, plan, OPT/generation)
            finally:
                os.umask(previous_mask)
            record("activating", txn)
            switching=True
            switch(user,generation,before,plan["groups"],**switch_kw)
            for name in sorted(overrides.keys() & plan["vendor"].keys()):
                version=re.escape(plan["vendor"][name]["version"])
                cmd = (str(OPT/"current"/name/plan["vendor"][name]["entry"])
                       if name == "node" and "developer" not in plan["groups"] else name)
                value=as_user(user,cmd,"--version",timeout=scaled(60))
                require(re.search(r"(?<![0-9.])"+version+r"(?![0-9.-])",value), "UPDATE-VERSION")
        except Exception as error:
            record("failed", txn)
            if old:
                if switching and orca_changed and rollback_to != old["generation"]:
                    raise ValueError("CHECKPOINT-REQUIRED") from error
                if switching:
                    switch(user,old["generation"],plan["groups"],before,restore_t3=True,**switch_kw)
                if (inventory()!=baseline or run("dpkg","--audit") or
                        (OPT/"current").resolve()!=OPT/old["generation"]):
                    raise ValueError("CHECKPOINT-REQUIRED") from error
                if switching:
                    save(old,None)
                record("restored",dict(generation=old["generation"]))
                if not interrupted:
                    finish(old)
            raise
        state = dict(generation=generation, plan=plan, packages=changes, owned=sorted(owned),
                     retained_shared=sorted(shared),
                     overrides=overrides, retained="shared dependencies remain installed")
        if rollback_to:
            state["server_rollback"] = rollback_to
        if release or (old and old.get("release")):
            state["release"] = release or old["release"]
        save(state,old["generation"] if old else None)
        record("healthy", txn)
        finish(state)
        return state
