"""Release metadata and pin-only changes. The original rescue payload stays immutable."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from .common import ARCH, ETC, OPT, ROOT, STATE, atomic, read, require, sha, unique

FILES = ("apt.json", "apt-index.json", "apt-snapshot.json", "vendor.json")
FIXED = ("catalog/packages.json", "catalog/modules/workloads.json", "locks/images.json",
         "locks/media.json", "locks/tailscale.json")
PROPOSED = ContextVar("proposed_release", default=None)


def compatible(metadata, revision):
    require(metadata["compatibility"] in ("migrate", "in-place") and isinstance(metadata["from"], list)
            and all(re.fullmatch("[0-9a-f]{40}", value) for value in metadata["from"]),
            "Invalid release compatibility metadata.")
    return metadata["compatibility"] == "in-place" and revision in metadata["from"]


def bundle(commit, arch, content):
    def checked(path):
        return json.loads(content(path), object_pairs_hook=unique)

    return json.dumps(dict(commit=commit, version=content("release/VERSION").decode().strip(),
                           compatibility=checked("release/upgrade.json"), arch=arch,
                           fixed={name: hashlib.sha256(content(name)).hexdigest() for name in FIXED},
                           pins={name: checked(f"locks/{arch}/{name}") for name in FILES}),
                      sort_keys=True).encode()


def locks(root, arch):
    if root == OPT/"rescue" and arch == ARCH:
        record = PROPOSED.get()
        if record is None and (ETC/"build.json").exists():
            record = read(ETC/"build.json")
        if record and record.get("pins"):
            require(re.fullmatch("[a-f0-9]{64}", record["pins"]), "Invalid release digest.")
            return ETC/"releases"/record["pins"]/arch
    return root/"locks"/arch


@contextmanager
def selected(release, resume):
    if resume and (STATE/"pending").exists():
        pending = read(STATE/"pending").get("release")
        require(not release or release == pending, "Another update is pending.")
        release = pending
    token = PROPOSED.set(release)
    try:
        yield release
    finally:
        PROPOSED.reset(token)


def update(digest):
    """Use only the lock set delivered by the verified installer kit over pinned SSH."""
    from .migration import number
    from .transaction import apply
    raw = sys.stdin.buffer.read((4 << 20)+1)
    require(len(raw) <= 4 << 20 and hashlib.sha256(raw).hexdigest() == digest, "Release checksum mismatch.")
    data = json.loads(raw, object_pairs_hook=unique)
    build = read(ETC/"build.json")
    state = read(STATE/"state.json")
    require(data["arch"] == ARCH and data["fixed"] == {name: sha(ROOT/name) for name in FIXED}
            and set(data["pins"]) == set(FILES) and re.fullmatch("[0-9a-f]{40}", data["commit"]),
            "This release needs export and import.")
    record = dict(version=data["version"], commit=data["commit"], pins=digest)
    if state.get("release") == record and not (STATE/"pending").exists():
        return record
    require((compatible(data["compatibility"], build["commit"]) or build.get("pins") == digest)
            and number(data["version"]) >= number(build["version"]), "Incompatible OrcaOS release.")
    parent = ETC/"releases"
    parent.mkdir(exist_ok=True)
    dest = parent/digest
    if not os.path.lexists(dest):
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            tree = Path(tmp)/"pins"
            (tree/ARCH).mkdir(parents=True)
            for name in FILES:
                atomic(tree/ARCH/name, data["pins"][name])
            tree.rename(dest)
    require(all(read(dest/ARCH/name) == data["pins"][name] for name in FILES), "Release pins changed.")
    # Keep independently upgraded tools when they are ahead of this kit.
    from .packages import newer
    vendor = data["pins"]["vendor.json"]
    overrides = {name: item for name, item in state.get("overrides", {}).items()
                 if newer(item["version"], vendor[name]["version"])}
    apply(state["plan"]["profile"], resume=(STATE/"pending").exists(), overrides=overrides,
          expected=state["generation"], release=record)
    return record
