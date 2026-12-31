import os
from pathlib import Path
import re
import subprocess as sp
import tempfile
import time

from . import release as release_pins
from .common import ARCH, CACHE, ROOT, STATE, atomic, read, require, run, scaled, sha


def verify(path, digest, size):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size == int(size)
            and sha(path) == digest, "ARTIFACT-DIGEST")


def hashes(arch):
    locks = release_pins.locks(ROOT, arch)
    result = {v[2]: int(v[3]) for v in read(locks/"apt.json").values()}
    result.update({v["sha256"]: v["size"] for v in read(locks/"vendor.json").values()})
    return result


def copy_cache(source, target, arch):
    import shutil
    target.mkdir(parents=True)
    for digest, size in hashes(arch).items():
        src = source/digest
        require(not src.is_symlink() and src.is_file() and src.stat().st_size == size, "ARTIFACT-DIGEST")
        shutil.copyfile(src, target/digest)
        verify(target/digest, digest, size)


# Control fields the planning index may carry. Anything else is refused.
INDEX_FIELDS = {"Architecture", "Breaks", "Conflicts", "Depends", "Essential", "Multi-Arch",
                "Pre-Depends", "Protected", "Provides", "Replaces"}


def index(apt=None):
    """Build the offline repository from the locked archives present in the cache.

    A thin guest caches only what its profile installs. APT's simulation then
    refuses a plan that would need a missing archive. apt is the lock to use,
    by default this release's, or one with security-aligned entries.
    """
    apt = apt or read(release_pins.locks(ROOT, ARCH)/"apt.json")
    repo = STATE/"repo"
    repo.mkdir(exist_ok=True)
    records = []
    for name, (version, _, digest, size) in apt.items():
        path = CACHE/digest
        if not os.path.lexists(path):
            continue
        verify(path, digest, size)
        deb = repo/(digest+".deb")
        if not deb.exists():
            os.link(path, deb)
        require(deb.samefile(path), "APT-PATH")
        control = run("dpkg-deb", "-f", deb)
        require("Package: "+name in control.splitlines() and "Version: "+version in control.splitlines(),
                "APT-METADATA")
        records.append(f"{control}\nFilename: ./{deb.name}\nSize: {size}\nSHA256: {digest}\n\n")
    atomic(repo/"Packages", "".join(records))
    atomic(repo/"offline.list", f"deb [trusted=yes] file:{repo} ./\n")
    return repo


def apt_command(repo):
    return ["apt-get", "-o", "Dir::Cache::archives="+str(repo/"archives"),
            "-o", "APT::Get::Assume-Yes=false", "-o", "APT::Get::Assume-No=false", "-o", "quiet=0",
            "-o", "APT::Get::allow-change-held-packages=false", "-o", "APT::Get::force-yes=false",
            "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=",
            "-o", "Dir::Etc::sourcelist="+str(repo/"offline.list"),
            "-o", "Dir::Etc::sourceparts=-", "-o", "Dir::State::lists="+str(repo/"lists"),
            "-o", "DPkg::Lock::Timeout=60", "-o", "Dpkg::Use-Pty=0", "--no-install-recommends"]


def refresh(repo):
    """Read only this repository. System update hooks do not apply.

    apt-get update only warns when an index cannot be fetched, exits 0 and
    keeps any old copy. --error-on=any makes that a failure."""
    for name in ("lists", "archives"):
        (repo/name).mkdir(exist_ok=True)
    config = repo/"preflight.conf"
    atomic(config, "".join("#clear APT::Update::"+hook+";\n" for hook in
                           ("Pre-Invoke","Post-Invoke","Post-Invoke-Success")))
    run(*apt_command(repo), "-c", config, "update", "--error-on=any")


def newer(version, pinned):
    return sp.run(["dpkg", "--compare-versions", version, "gt", pinned], stdin=sp.DEVNULL).returncode == 0


def healthy(status):
    """True for a package dpkg has fully installed, held (hi) or not (ii), with no error flag."""
    return status[:2] in ("ii", "hi") and not status[2:].strip()


def installed_packages():
    """{name: (version, held)} of the fully installed packages. A held package is
    installed and healthy. OrcaOS only never changes it."""
    rows = run("dpkg-query", "-W", "-f=${db:Status-Abbrev}\\t${Package}\\t${Version}\\n").splitlines()
    return {name: (version, status.startswith("h")) for status, name, version in
            (row.split("\t") for row in rows if row.count("\t") == 2) if healthy(status)}


def requested(plan, aligned=None):
    """APT requests for the catalog packages, as name=version.

    A persistent VM may have upgraded a catalog package past its pin, for
    example with a security update. Requesting the pin again would ask APT to
    downgrade it, so such a package is left as it is. aligned maps package
    names to the security version used instead of the pin.
    """
    aligned = aligned or {}
    installed = {name: version for name, (version, _) in installed_packages().items()}
    wanted = {n: aligned[n][0][0] if n in aligned else v for n, v in plan["packages"].items()}
    return [n+"="+v for n, v in wanted.items()
            if not (n in installed and installed[n] != v and newer(installed[n], v))]


def planning_index(arch=ARCH, names=None, aligned=None):
    """Packages text with each locked package's control fields, without the archives.

    aligned replaces the entry and fields of some packages, see aligned()."""
    apt = read(release_pins.locks(ROOT, arch)/"apt.json")
    fields = read(release_pins.locks(ROOT, arch)/"apt-index.json")
    require(fields.keys() == apt.keys(), "APT-INDEX")
    aligned = aligned or {}
    records = []
    for name in sorted(apt):
        (version, _, digest, size), item = aligned.get(name, (apt[name], fields[name]))
        if names is not None and name not in names:
            continue
        require(set(item) <= INDEX_FIELDS and all(type(v) is str and v.isprintable() for v in item.values()),
                "APT-INDEX")
        lines = [f"Package: {name}", f"Version: {version}"]
        lines += [f"{key}: {value}" for key, value in sorted(item.items())]
        lines += [f"Filename: ./{digest}.deb", f"Size: {size}", f"SHA256: {digest}"]
        records.append("\n".join(lines)+"\n\n")
    return "".join(records)


def installs(simulation):
    """Package names APT's simulation would install or upgrade."""
    return {line.split()[1].partition(":")[0] for line in simulation.splitlines() if line.startswith("Inst ")}


def resolve(plan, remove=(), arch=ARCH):
    """Decide once which lock entries a change uses, before anything is downloaded.

    The planning index holds each locked package's control fields, so APT can
    simulate the change without the archives. When the pins do not fit
    together because security updates moved an installed package past its
    pin, the matching security builds are used instead, see aligned(). The
    archives are fetched and the final dry run made from this one result, so
    a security index that changes in between cannot change the plan.

    Return {"apt": lock entries, "aligned": security entries used instead of
    pins, "needed": the entries APT would install}.
    """
    STATE.mkdir(exist_ok=True)

    def simulate(aligned):
        with tempfile.TemporaryDirectory(dir=STATE, prefix="plan-") as work:
            repo = Path(work)
            atomic(repo/"Packages", planning_index(arch, aligned=aligned))
            atomic(repo/"offline.list", f"deb [trusted=yes] file:{repo} ./\n")
            refresh(repo)
            return run(*apt_command(repo), "-s", "install", *requested(plan, aligned), *[n+"-" for n in remove])

    apt, entries = read(release_pins.locks(ROOT, arch)/"apt.json"), {}
    try:
        sim = simulate(entries)
    except sp.CalledProcessError as error:
        apt, entries = with_security(error, arch)
        try:
            sim = simulate(entries)
        except sp.CalledProcessError as again:
            raise ValueError("APT-PATCHED-DEPENDENCY") from again
    versions = inst_versions(sim)
    require(versions.keys() <= apt.keys() and all(apt[n][0] == v for n, v in versions.items()), "APT-UNLOCKED")
    return dict(apt=apt, aligned=entries, needed={name: apt[name] for name in sorted(versions)})


def required(plan, arch=ARCH):
    """The lock entries APT would install for this plan on this system."""
    return resolve(plan, arch=arch)["needed"]


def inst_versions(simulation):
    """{name: version} of the packages APT's simulation would install or upgrade."""
    found = {}
    for line in simulation.splitlines():
        if line.startswith("Inst "):
            name = line.split()[1].partition(":")[0]
            match = re.search(r"\(([^ )]+)", line)
            found[name] = match[1] if match else ""
    return found


# Ubuntu publishes security fixes in this pocket, signed by the archive key.
SECURITY_SUITE = "resolute-security"
ARCHIVE_KEYRING = "/usr/share/keyrings/ubuntu-archive-keyring.gpg"
STANZA_FIELD = re.compile(r"([A-Za-z0-9-]+): ?(.*)")


def patched_sources(arch=ARCH):
    """{(source package, source version)} of installed locked packages that a
    security update has moved past their pin."""
    apt = read(release_pins.locks(ROOT, arch)/"apt.json")
    rows = run("dpkg-query", "-W", "-f=${db:Status-Abbrev}\\t${Package}\\t${Version}\\t${source:Package}"
               "\\t${source:Version}\\n")
    found = set()
    for row in rows.splitlines():
        parts = row.split("\t")
        if len(parts) != 5:
            continue
        status, name, version, source, source_version = parts
        if healthy(status) and name in apt and version != apt[name][0] and newer(version, apt[name][0]):
            found.add((source, source_version))
    return found


def stanzas(text):
    """Parse a Debian Packages file into dicts. Continuation lines are joined."""
    for block in re.split(r"\n\s*\n", text):
        record, last = {}, None
        for line in block.splitlines():
            if line[:1] in (" ", "\t") and last:
                record[last] += "\n"+line
                continue
            match = STANZA_FIELD.fullmatch(line)
            if match:
                last = match[1]
                record[last] = match[2]
        if record.get("Package"):
            yield record


def security_index(arch=ARCH):
    """Fetch the Ubuntu security pocket's package index with APT, which checks
    its signature against the Ubuntu archive key, and return its stanzas."""
    from .network import MIRRORS
    work = STATE/"security"
    work.mkdir(mode=0o700, exist_ok=True)
    for name in ("lists", "archives"):
        (work/name).mkdir(exist_ok=True)
    atomic(work/"offline.list", f"deb [arch={arch} signed-by={ARCHIVE_KEYRING}] {MIRRORS[arch]} "
                                f"{SECURITY_SUITE} main restricted universe multiverse\n")
    try:
        refresh(work)
    except sp.CalledProcessError as error:
        raise ValueError("APT-SECURITY-INDEX") from error
    files = sorted(p for p in (work/"lists").iterdir() if p.name.endswith("_Packages") or "_Packages." in p.name)
    require(files, "APT-SECURITY-INDEX")
    return [record for path in files for record in stanzas(run("/usr/lib/apt/apt-helper", "cat-file", str(path)))]


def aligned(arch=ARCH, index_records=None):
    """Lock entries to use instead of the pins after security updates.

    When a security update moves an installed package past its pin, other
    packages from the same source can need it at that exact version, for
    example libc6-dev needs libc6 (= its own version). For each source package
    that security updates have patched on this system, this returns, for every
    locked binary of that source, Ubuntu's security build of the same source
    version: {name: ([version, pool path, sha256, size], index fields)}. Only
    binaries the lock names, only newer than their pin, and only from the
    signed security index. Their archives are checked against that index.
    """
    sources = patched_sources(arch)
    if not sources:
        return {}
    apt = read(release_pins.locks(ROOT, arch)/"apt.json")
    found = {}
    for record in (index_records if index_records is not None else security_index(arch)):
        name, version = record.get("Package"), record.get("Version", "")
        if name not in apt or record.get("Architecture") not in (arch, "all"):
            continue
        source, _, source_version = record.get("Source", name).partition(" ")
        source_version = source_version.strip("()") or version
        if (source, source_version) not in sources or not newer(version, apt[name][0]):
            continue
        require(re.fullmatch(r"pool/[A-Za-z0-9+._/-]+\.deb", record.get("Filename", "")) and ".." not in
                record["Filename"] and re.fullmatch("[0-9a-f]{64}", record.get("SHA256", "")) and
                re.fullmatch("[0-9]+", record.get("Size", "")), "APT-SECURITY-INDEX")
        if name in found and not newer(version, found[name][0][0]):
            continue
        fields = {k: v for k, v in record.items() if k in INDEX_FIELDS and "\n" not in v}
        found[name] = ([version, record["Filename"], record["SHA256"], record["Size"]], fields)
    return found


def with_security(error, arch=ARCH):
    """After APT refused the pinned plan: the lock with security-aligned entries,
    and those entries. Raise the original refusal when nothing is patched, and
    APT-PATCHED-DEPENDENCY when something is but the security index has no
    build of the same source version: a newer update superseded it and the
    guest does not have that one yet, for example because the package is held."""
    if not patched_sources(arch):
        raise ValueError("APT-SIMULATION") from error
    entries = aligned(arch)
    if not entries:
        raise ValueError("APT-PATCHED-DEPENDENCY") from error
    apt = read(release_pins.locks(ROOT, arch)/"apt.json")
    apt.update({name: entry for name, (entry, _) in entries.items()})
    return apt, entries


def missing_archives(resolved):
    """Lock entries a resolved plan needs that are not yet in the verified cache."""
    return {name: entry for name, entry in resolved["needed"].items() if not os.path.lexists(CACHE/entry[2])}


def shared_packages(candidates):
    """Keep installed dependencies, including alternatives and virtual providers."""
    if not candidates:
        return set()
    def names(field):
        return set(re.findall(r"(?:^|[,|])\s*([a-z0-9][a-z0-9+.-]*)",field))

    fields=r"${db:Status-Status}\t${Pre-Depends}, ${Depends}\t${Provides}\t${Package}\n"
    required=set()
    providers={}
    dependencies={}
    for row in run("dpkg-query","-W","-f="+fields).splitlines():
        status,deps,aliases,name=row.split("\t")
        if status!="installed":
            continue
        if name in candidates:
            providers.setdefault(name,set()).update({name}|names(aliases))
            dependencies.setdefault(name,set()).update(names(deps))
        else:
            required.update(names(deps))
    # A retained library can itself require another removal candidate.
    retained=set()
    while True:
        keep={n for n in providers if providers[n] & required}-retained
        if not keep:
            return retained
        for name in keep:
            required.update(dependencies[name])
        retained.update(keep)


def apt_preflight(plan, remove=(), resolved=None):
    """Prepare the private offline index and validate APT's complete proposal.

    resolved is the result of resolve() for this change, whose archives were
    fetched. Without it this resolves the change itself."""
    resolved = resolved or resolve(plan, remove)
    present = installed_packages()
    held = {name for name, (_, hold) in present.items() if hold}
    apt, entries = resolved["apt"], resolved["aligned"]
    repo = index(apt)
    cmd = apt_command(repo)
    # Refresh only this generated file repository. System update hooks and
    # package caches do not belong to an offline simulation.
    refresh(repo)
    args = ["install", *requested(plan, entries), *[n+"-" for n in remove]]
    try:
        sim = run(*cmd, "-s", *args)
    except sp.CalledProcessError as error:
        raise ValueError("APT-PATCHED-DEPENDENCY" if entries else "APT-SIMULATION") from error
    changes = {}
    for line in sim.splitlines():
        if not line.startswith(("Remv ", "Inst ")):
            continue
        name, sep, arch = line.split()[1].partition(":")
        require(not sep or arch==ARCH, "PACKAGE-ARCH")
        # A hold is the operator's decision. OrcaOS never changes a held package.
        require(name not in held, "APT-HELD")
        if line.startswith("Remv "):
            require(name in remove, "APT-REMOVAL")
        else:
            version = line.split("(", 1)[1].split()[0]
            require(name in apt and apt[name][0] == version, "APT-UNLOCKED")
            old = re.match(r"Inst \S+ \[([^\]]+)\]", line)
            require(not old or not newer(old[1], version), "APT-DOWNGRADE")
            changes[name] = version
    return cmd, args, changes, [n for n in changes if n not in present]


def apt_apply(plan, prepared, *, in_target=False):
    cmd, args, changes, added = prepared
    if "docker" in plan["groups"]:
        for unit in ["docker.service", "docker.socket", "containerd.service"]:
            run("systemctl", *(["--root=/"] if in_target else []), "mask", unit)
    run(*cmd, "-y", *args, timeout=1800, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive",
                                                  NEEDRESTART_MODE="l"))
    if not in_target:
        # Ubuntu triggers PID 1 re-exec asynchronously. Wait for its manager bus.
        for _ in range(scaled(120)):
            try:
                if run("systemctl", "show", "-p", "Version", "--value",
                       timeout=5, stderr=sp.DEVNULL):
                    break
            except sp.SubprocessError:
                pass
            time.sleep(.5)
        else:
            raise ValueError("SYSTEM-MANAGER-UNAVAILABLE")
    run(*cmd, "check")
    require(not run("dpkg", "--audit"), "DPKG-AUDIT")
    return changes, added
