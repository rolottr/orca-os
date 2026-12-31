import hashlib
import json
import os
import re
import stat
import sys
from . import channel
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


def update_tools(args):
    guard()
    require((STATE/"state.json").is_file(), "SETUP-INCOMPLETE")
    resumed = False
    if PENDING.exists():
        pending = read(PENDING)
        current = read(STATE/"state.json")
        # Only auto-resume an interrupted tool-only update; unrelated profile or
        # package changes must be resumed or rolled back explicitly.
        require(not pending.get("release") and not getattr(args, "dry_run", False)
                and pending["plan"]["profile"] == current["plan"]["profile"]
                and pending["plan"]["packages"] == current["plan"]["packages"]
                and pending["plan"]["groups"] == current["plan"]["groups"],
                "RESUME-OR-ROLLBACK")
        require(not run("dpkg", "--audit"), "CHECKPOINT-REQUIRED")
        if getattr(args, "sha256", None):
            # Refuse a pinned manifest the channel does not serve before resuming anything.
            channel.fetch_manifest(getattr(args, "channel", None), arch=current["plan"]["arch"],
                                   expected_sha256=args.sha256)
        print("Resuming interrupted tool update...", file=sys.stderr, flush=True)
        apply(current["plan"]["profile"], resume=True, expected=current["generation"], fetch_updates=True)
        resumed = True
    state = read(STATE/"state.json")
    result, changes, overrides = channel.check(
        state,
        url=getattr(args, "channel", None),
        arch=state["plan"]["arch"],
        expected_sha256=getattr(args, "sha256", None),
    )
    if not changes:
        result["applied"] = False
        result["resumed"] = resumed
        result["generation"] = state["generation"]
        return result
    trust = "signed" if result["signed"] else "unsigned, checked against SHA256SUMS only"
    print(f"Channel: {result['channel']} (release {result['release']}, {trust})",
          file=sys.stderr, flush=True)
    for name, item in sorted(result["updates"].items()):
        print(f"  {name}: {item['from']} -> {item['to']}", file=sys.stderr, flush=True)
    reversible = changes.get("orca-ide", {}).get("reversible", False)
    if "orca-ide" in changes and not reversible:
        result["checkpoint_required"] = True
        print("Undoing this Orca Server update needs a stopped backup. Keep one before updating.",
              file=sys.stderr, flush=True)
    if getattr(args, "dry_run", False):
        result["applied"] = False
        result["dry_run"] = True
        result["resumed"] = resumed
        return result
    new_state = apply(state["plan"]["profile"], overrides=overrides,
                      expected=state["generation"], fetch_updates=True, server_rollback=reversible)
    result["applied"] = True
    result["resumed"] = resumed
    result["generation"] = new_state["generation"]
    result["previous_generation"] = state["generation"]
    if "orca-ide" in changes:
        result["note"] = "Orca Server was restarted. Start a new session to use the updated tools."
        if not reversible:
            result["note"] += " To undo this server change, restore the stopped backup."
    else:
        result["note"] = ("Open client sessions were not stopped and keep running on the previous "
                          "version; start a new session to use the updated tools.")
    return result


def update(args):
    if args.target == "check":
        require((STATE/"state.json").is_file(), "SETUP-INCOMPLETE")
        state = read(STATE/"state.json")
        result, _, _ = channel.check(
            state,
            url=getattr(args, "channel", None),
            arch=state["plan"]["arch"],
            expected_sha256=getattr(args, "sha256", None),
        )
        return result
    if args.target == "channel":
        url = getattr(args, "url", None)
        reset = getattr(args, "reset", False)
        if url or reset:
            guard()
            require(not (url and reset), "CHANNEL-URL")
            with writer(STATE):
                return channel.set_channel(url) if url else channel.reset_channel()
        current_url, source = channel.channel_url()
        return dict(url=current_url, source=source, file=str(channel.CHANNEL_FILE))
    if args.target == "tools":
        return update_tools(args)
    guard()
    if args.target == "resume":
        p = read(PENDING)["plan"]
        require(not run("dpkg","--audit"), "CHECKPOINT-REQUIRED")
        return apply(p["profile"], resume=True)
    require(args.target in ("plan", "apply"), "UPDATE-ACTION")
    require(args.manifest and args.sha256, "INDEPENDENT-DIGEST-REQUIRED")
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
        pending = read(PENDING) if PENDING.exists() else None
        source = pending["plan"] if pending else current["plan"]
        server = plan["vendor"]["orca-ide"]
        for receipt in (current, pending):
            if receipt and receipt["plan"]["vendor"]["orca-ide"] != server:
                require(receipt.get("server_rollback") == generation, "CHECKPOINT-REQUIRED")
        require(plan["packages"] == current["plan"]["packages"]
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
        if pending:
            require(inventory()==pending["baseline"],"CHECKPOINT-REQUIRED")
        require(plan==resolve(plan["profile"],overrides=old.get("overrides",{})), "GENERATION-DRIFT")
        idle(user)
        record("rollback", {"generation": generation})
        orca_changed = server != source["vendor"]["orca-ide"] or server != current["plan"]["vendor"]["orca-ide"]
        kw = {"restore_t3": "t3" in current["plan"]["groups"]}
        if orca_changed:
            kw["refresh_skills"] = True
        try:
            switch(user,generation,source["groups"],plan["groups"],**kw)
        except Exception:
            rollback_kw = {"restore_t3": True}
            if orca_changed:
                rollback_kw["refresh_skills"] = True
            switch(user,current["generation"],plan["groups"],current["plan"]["groups"],**rollback_kw)
            raise
        save(old,current["generation"])
        finish(old)
        return old
