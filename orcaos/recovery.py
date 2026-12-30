import hashlib
import json
import os
import re
import stat
from .common import OPT, STATE, guard, read, require, run, sha, unique, writer
from .doctor import installed_versions
from .profile import resolve, validate
from .transaction import PENDING, apply, finish, idle, inventory, record, save, switch


MAX_MANIFEST_BYTES = 1 << 20


def read_manifest(path, digest):
    def open_input(name, flags):
        return os.open(name, flags | os.O_NONBLOCK | os.O_NOCTTY)

    def invalid_number(value):
        raise ValueError("INVALID-MANIFEST")

    with open(path, "rb", opener=open_input) as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "MANIFEST-FILE")
        payload = stream.read(MAX_MANIFEST_BYTES + 1)
    require(len(payload) <= MAX_MANIFEST_BYTES, "MANIFEST-TOO-LARGE")
    require(hashlib.sha256(payload).hexdigest() == digest, "INDEPENDENT-DIGEST-REQUIRED")
    manifest = json.loads(payload.decode("utf-8"), object_pairs_hook=unique,
                          parse_constant=invalid_number, parse_float=invalid_number)
    require(isinstance(manifest, dict) and isinstance(manifest.get("vendor"), dict)
            and all(isinstance(item, dict) for item in manifest["vendor"].values()), "INVALID-MANIFEST")
    return manifest


def plan_update(state, new):
    old = state["plan"]
    overrides = dict(state.get("overrides",{}))
    require(new.keys()==old.keys() and new["arch"]==old["arch"] and new["profile"]==old["profile"]
            and new["groups"]==old["groups"] and new["packages"]==old["packages"]
            and new["vendor"].keys()==old["vendor"].keys() and new["lock"]==old["lock"],
            "REBUILD-REQUIRED")
    validate(new["profile"])
    require(all(type(new[k]) is int and new[k] >= 0 for k in ("bytes", "staging_bytes")), "INVALID-MANIFEST")
    changes = {}
    for n,item in new["vendor"].items():
        previous = old["vendor"][n]
        if item == previous:
            continue
        require(n not in ("orca-ide","blood","installer","sums","node","chrome","playwright","tailscale") and
                item.keys()==previous.keys() and all(type(item[k]) is type(v) for k,v in previous.items()) and
                item["entry"]==previous["entry"] and
                re.fullmatch("[0-9a-f]{64}", item["sha256"]) and
                re.fullmatch("[0-9a-f]{64}", item["executable"]) and
                re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", item["version"]) and
                item["verification"] and 0 < item["size"] < 1<<30, "UNSUPPORTED-UPDATE")
        run("dpkg","--compare-versions", item["version"], "gt", previous["version"])
        overrides[n] = item
        changes[n] = {"from":previous,"to":item}
    return changes, overrides


def update(args):
    guard()
    if args.target == "resume":
        p = read(PENDING)["plan"]
        require(not run("dpkg","--audit"), "CHECKPOINT-REQUIRED")
        return apply(p["profile"], resume=True)
    require(args.target in ("plan","apply") and args.manifest and args.sha256, "INDEPENDENT-DIGEST-REQUIRED")
    new = read_manifest(args.manifest, args.sha256)
    state = read(STATE/"state.json")
    changes, overrides = plan_update(state, new)
    if args.target == "plan":
        return changes
    require(args.confirm == args.sha256, "CONFIRM-MANIFEST")
    require(changes,"NO-CHANGES")
    return apply(new["profile"], overrides=overrides,expected=state["generation"])


def rollback(generation):
    user = guard()
    require(re.fullmatch("[a-f0-9]{32}", generation or ""), "GENERATION-ID")
    with writer(STATE):
        current = read(STATE/"state.json")
        old = read(STATE/(generation+".json"))
        plan = old["plan"]
        require(plan["packages"] == current["plan"]["packages"] and
                plan["vendor"]["orca-ide"] == current["plan"]["vendor"]["orca-ide"]
                and not run("dpkg","--audit"), "CHECKPOINT-REQUIRED")
        # Rollback switches OrcaOS generations and never changes APT packages.
        # Security updates may have moved catalog packages past their pins.
        # A missing or older package still needs a stopped checkpoint.
        require(installed_versions(plan["packages"]) is not None, "CHECKPOINT-REQUIRED")
        for n,item in plan["vendor"].items():
            if n != "blood" and "entry" in item:
                require(sha(OPT/generation/n/item["entry"]) == item["executable"], "GENERATION-DRIFT")
            if n == "tailscale":
                require(sha((OPT/generation/n/item["entry"]).with_name("tailscaled")) == item["daemon"],
                        "GENERATION-DRIFT")
        pending = read(PENDING) if PENDING.exists() else None
        if pending:
            require(inventory()==pending["baseline"],"CHECKPOINT-REQUIRED")
        source = pending["plan"] if pending else current["plan"]
        require(plan==resolve(plan["profile"],overrides=old.get("overrides",{})), "GENERATION-DRIFT")
        idle(user)
        record("rollback", {"generation": generation})
        try:
            switch(user,generation,source["groups"],plan["groups"],
                   restore_t3="t3" in current["plan"]["groups"])
        except Exception:
            switch(user,current["generation"],plan["groups"],current["plan"]["groups"],
                   restore_t3=True)
            raise
        save(old,current["generation"])
        finish(old)
        return old
