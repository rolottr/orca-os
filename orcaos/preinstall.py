"""Install the reviewed plan in an offline target. Activate only after enrollment."""
import fcntl
import os
from pathlib import Path
import re
import shutil
import sys
import uuid

if __name__ == "__main__":
    sys.path.insert(0, "/opt/orcaos/rescue")

from orcaos.artifact import stage
from orcaos.common import ARCH, CACHE, ETC, OPT, ROOT, STATE, atomic, guard, read, require, run, sha
from orcaos.guest import configure, health
from orcaos.packages import apt_apply, apt_preflight, verify
from orcaos.profile import hardware, resolve
from orcaos.transaction import CURRENT, PENDING, finish, inventory, record, save, switch

PREPARED = OPT/"preinstalled"
RECEIPT = ETC/"preinstalled.json"


def installed():
    return {row.split()[1]: row.split()[2] for row in inventory() if row.startswith("ii ")}


def check_packages(plan, changed):
    active = installed()
    require(all(active.get(name) == version for name, version in (changed | plan["packages"]).items()),
            "PREINSTALLED-PACKAGES")


def prepare():
    # A running VM and its live root are never valid build targets.
    require(os.getuid() == 0 and ROOT == OPT/"rescue" and
            not os.path.samefile("/", "/proc/1/root") and
            not any(os.path.lexists(p) for p in (ETC/"instance.json", ETC/"authorized",
                    CURRENT, PENDING, OPT/"current", PREPARED, RECEIPT)), "OFFLINE-TARGET-REQUIRED")
    info = read(ETC/"distribution.json" if (ETC/"distribution.json").exists() else ETC/"intent.json")
    plan = resolve(info["profile"], overrides={})
    require(info["arch"] == ARCH and info["preinstalled"] == plan["lock"] and
            "blood" not in plan["groups"] and sha(ROOT/"manifest.json") == info["manifest"],
            "PREINSTALL-PLAN")
    for path, digest in read(ROOT/"manifest.json").items():
        require(sha(ROOT/path) == digest, "PAYLOAD-DIGEST")
    hardware(plan)
    os.umask(0o022)
    for pin in plan["vendor"].values():
        verify(CACHE/pin["sha256"], pin["sha256"], pin["size"])
    print("OrcaOS installing locked packages in the offline target", flush=True)
    before = installed()
    changes, added = apt_apply(plan, apt_preflight(plan), in_target=True)
    check_packages(plan, changes)
    owned = set(added) | (plan["packages"].keys() - before.keys())
    shutil.rmtree(STATE/"repo")
    print("OrcaOS staging verified vendor tools in the offline target", flush=True)
    stage(None, plan, PREPARED)
    atomic(RECEIPT, dict(plan=plan, packages=changes, owned=sorted(owned), manifest=info["manifest"],
                         commit=info["commit"]))


def activate_preinstalled(info):
    user = guard()
    plan = resolve(info["profile"], overrides={})
    hardware(plan)
    with (STATE/"writer").open("a") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        receipt = read(RECEIPT)
        require(not PENDING.exists() and receipt["plan"] == plan and plan["lock"] == info["preinstalled"]
                and receipt["manifest"] == info["manifest"] and receipt["commit"] == info["commit"],
                "PREINSTALL-MISMATCH")
        check_packages(plan, receipt["packages"])
        # A retry after the rename reuses this VM's generation and never falls back to apply.
        marker = ETC/"activating"
        if not marker.exists():
            require(not CURRENT.exists() and PREPARED.is_dir() and not PREPARED.is_symlink(),
                    "MISSING-PREINSTALL")
            atomic(marker, uuid.uuid4().hex, 0o600)
        generation = marker.read_text()
        require(re.fullmatch("[0-9a-f]{32}", generation), "BAD-GENERATION")
        dest = OPT/generation
        if PREPARED.exists():
            require(not os.path.lexists(dest) and not PREPARED.is_symlink(), "GENERATION-CONFLICT")
            PREPARED.rename(dest)
        require(dest.is_dir() and not dest.is_symlink(), "MISSING-GENERATION")
        state = dict(generation=generation, plan=plan, packages=receipt["packages"], owned=receipt["owned"],
                     retained_shared=[], overrides={}, retained="shared dependencies remain installed")
        if CURRENT.exists():
            require(read(CURRENT) == state and (OPT/"current").resolve() == dest, "CURRENT-DRIFT")
            health(user)
            return
        txn = dict(generation=generation, lock=plan["lock"])
        record("activating", txn)
        configure(user)
        switch(user, generation, [], plan["groups"])
        save(state, None)
        record("healthy", txn)
        finish(state)


if __name__ == "__main__":
    prepare()
