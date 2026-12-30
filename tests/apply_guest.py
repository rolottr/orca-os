"""Run the real OrcaOS package transactions in a modelled guest, for one architecture.

python3 -B -m tests.apply_guest amd64|arm64 prints one JSON report. tests/test_apply.py
runs it once per architecture, since the architecture is fixed when orcaos is imported.

Real: transaction.apply and its branches, profile.resolve, packages.resolve, the
planning and offline indexes, fetch_archives, apt_preflight, apt_apply,
shared_packages, the writer lock, the journal and generations, and the orcaos
CLI for apply, add, remove, update resume and rollback.

Replaced, the guest boundary only:
- every external command (subprocess.run): a small APT and dpkg model that
  answers from the repository files OrcaOS writes, installs and removes
  packages, and records each simulation;
- downloads (vm.acquire.fetch) and the DHCP wait;
- file digests of cached archives and staged tools, since the cache holds
  placeholders instead of the real files;
- guest services: account check, CPU flags, free space, configure, stage,
  service switch and health.
"""
import platform
import sys

ARCH = sys.argv[1] if __name__ == "__main__" else None
if ARCH:
    platform.machine = {"amd64": lambda: "x86_64", "arm64": lambda: "aarch64"}[ARCH]

import collections  # noqa: E402
import contextlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
from pathlib import Path  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess as sp  # noqa: E402
import tempfile  # noqa: E402
import traceback  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# The language added and removed: it brings its own packages on both architectures.
ADDED = "go"


class Guest:
    """The APT and dpkg state of a modelled guest, and every command OrcaOS runs in it."""

    def __init__(self, arch):
        self.arch = arch
        apt = json.loads((ROOT/"locks"/arch/"apt.json").read_text())
        self.by_digest = {entry[2]: (name, entry[0]) for name, entry in apt.items()}
        self.installed = {}
        self.simulations = []
        self.interrupt = False
        self.unexpected = []

    def repo(self, args):
        listing = next(a.split("=", 1)[1] for a in args if a.startswith("Dir::Etc::sourcelist="))
        line = Path(listing).read_text()
        repo = Path(re.fullmatch(r"deb \[trusted=yes\] file:(\S+) \./\n", line)[1])
        text = (repo/"Packages").read_text()
        available = set(re.findall(r"^Package: (\S+)\nVersion: (\S+)$", text, re.M))
        return repo, available

    def changes(self, requests, available):
        lines, install, remove = [], {}, []
        for request in requests:
            if request.endswith("-"):
                name = request[:-1]
                if name in self.installed:
                    lines.append(f"Remv {name} [{self.installed[name]}]")
                    remove.append(name)
                continue
            name, _, version = request.partition("=")
            if (name, version) not in available:
                return None
            if self.installed.get(name) != version:
                old = f" [{self.installed[name]}]" if name in self.installed else ""
                lines.append(f"Inst {name}{old} ({version} Ubuntu:26.04/resolute [{self.arch}])")
                install[name] = version
        return lines, install, remove

    def apt_get(self, args):
        words = []
        skip = False
        for a in args[1:]:
            if skip:
                skip = False
            elif a in ("-o", "-c"):
                skip = True
            elif not a.startswith("--"):
                words.append(a)
        if words == ["update"]:
            self.repo(args)
            return 0, ""
        if words == ["check"]:
            return 0, ""
        repo, available = self.repo(args)
        simulate = words[0] == "-s"
        require_ok = words[1] == "install"
        assert words[0] in ("-s", "-y") and require_ok, args
        result = self.changes(words[2:], available)
        if result is None:
            return 100, ""
        lines, install, remove = result
        if simulate:
            self.simulations.append(dict(kind="plan" if repo.name.startswith("plan-") else "offline",
                                         installs=sorted(install), removes=sorted(remove)))
            return 0, "\n".join(lines)
        for index, (name, version) in enumerate(sorted(install.items())):
            # The guest loses power before the install changes anything, or halfway.
            if self.interrupt and index == (0 if self.interrupt == "before" else len(install)//2):
                self.interrupt = False
                raise KeyboardInterrupt("power lost during apt-get install")
            self.installed[name] = version
        for name in remove:
            del self.installed[name]
        return 0, ""

    def dpkg_query(self, args):
        form = next(a[3:] for a in args if a.startswith("-f="))
        form = form.replace("\\n", "\n").replace("\\t", "\t")
        names = [a for a in args[2:] if not a.startswith("-")]
        rows = []
        for name in names or sorted(self.installed):
            if name not in self.installed:
                continue
            row = form
            for field, value in (("db:Status-Abbrev", "ii "), ("db:Status-Status", "installed"),
                                 ("Package", name), ("Version", self.installed[name]),
                                 ("source:Package", name), ("Pre-Depends", ""), ("Depends", ""),
                                 ("Provides", "")):
                row = row.replace("${"+field+"}", value)
            rows.append(row)
        return (1 if any(n not in self.installed for n in names) else 0), "".join(rows)

    def run(self, args, check=False, stdout=None, text=False, **_):
        args = [str(a) for a in args]
        command = args[0]
        if command == "apt-get":
            code, out = self.apt_get(args)
        elif command == "dpkg-query":
            code, out = self.dpkg_query(args)
        elif command == "dpkg" and args[1:] == ["--audit"]:
            code, out = 0, ""
        elif command == "dpkg" and args[1] == "--compare-versions":
            # The modelled guest has no security updates, so no installed version is newer.
            code, out = 1, ""
        elif command == "dpkg-deb" and args[1] == "-f":
            name, version = self.by_digest[Path(args[2]).name[:-len(".deb")]]
            code, out = 0, f"Package: {name}\nVersion: {version}\nArchitecture: {self.arch}"
        elif command == "systemctl":
            code, out = 0, "inactive" if "ActiveState" in args else "253" if "Version" in args else ""
        elif command == "systemd-detect-virt":
            code, out = 0, "kvm"
        else:
            self.unexpected.append(args[:3])
            raise AssertionError("unexpected guest command "+command)
        if check and code:
            raise sp.CalledProcessError(code, args)
        return sp.CompletedProcess(args, code, stdout=out if text else out.encode())


def main(arch):
    from unittest import mock
    work = Path(tempfile.mkdtemp(prefix="orcaos-apply-")).resolve()
    try:
        return scenarios(arch, work, mock)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def scenarios(arch, work, mock):
    from orcaos import common
    common.ETC, common.STATE, common.OPT = work/"etc", work/"state", work/"opt"
    common.CACHE = common.STATE/"cache"
    # Import after the paths are set: modules bind them by name.
    from orcaos import cli, packages, profile, recovery, transaction
    import vm.acquire
    assert common.ARCH == arch, (common.ARCH, arch)

    guest = Guest(arch)
    calls = collections.defaultdict(list)
    staged = {}

    def fetch(dest, url, digest, size, staging=None, stop=None):
        calls["download"].append(digest)
        Path(dest).write_bytes(b"placeholder "+digest.encode())

    def verify(path, digest, size):
        common.require(Path(path).is_file() and not Path(path).is_symlink(), "ARTIFACT-DIGEST")

    def stage(user, plan, target):
        target.mkdir(parents=True)
        for name, item in plan["vendor"].items():
            if "entry" in item:
                entry = target/name/item["entry"]
                entry.parent.mkdir(parents=True, exist_ok=True)
                entry.write_text(name)
                staged[entry] = item["executable"]
                if "daemon" in item:
                    staged[entry.with_name("tailscaled")] = item["daemon"]

    def switch(user, generation, before, after, *, restore_t3=False):
        calls["switch"].append(generation)
        transaction.activate(common.OPT/generation)

    def sha(path):
        return staged[Path(path)] if Path(path) in staged else common.sha(path)

    real_fetch, real_preflight = transaction.fetch_archives, packages.apt_preflight

    def fetch_archives(resolved):
        calls["fetch"].append(resolved)
        return real_fetch(resolved)

    def apt_preflight(plan, remove=(), resolved=None):
        calls["preflight"].append(resolved)
        return real_preflight(plan, remove, resolved)

    usage = collections.namedtuple("usage", "total used free")
    for path in (common.ETC, common.STATE, common.OPT, common.CACHE):
        path.mkdir(parents=True)
    (common.ETC/"instance.json").write_text(json.dumps(dict(commit="0"*40, arch=arch)))
    patches = [
        mock.patch.object(sp, "run", guest.run),
        mock.patch.object(shutil, "disk_usage", lambda path: usage(1 << 50, 0, 1 << 50)),
        mock.patch.object(vm.acquire, "fetch", fetch),
        mock.patch.multiple(transaction, guard=lambda: "orca", wait_dhcp=lambda: True, verify=verify,
                            hardware=lambda plan: common.require(plan["arch"] == arch, "WRONG-ARCH"),
                            configure=lambda user: calls["configure"].append(user), stage=stage,
                            switch=switch, health=lambda user: None, idle=lambda user: None,
                            delegate=lambda user: None, fetch_archives=fetch_archives,
                            apt_preflight=apt_preflight),
        mock.patch.object(packages, "verify", verify),
        mock.patch.multiple(recovery, guard=lambda: "orca", switch=switch, idle=lambda user: None, sha=sha),
        mock.patch.multiple(cli, guard=lambda: "orca", ROOT=common.OPT/"rescue"),
    ]
    report = dict(arch=arch, profiles={}, unexpected=guest.unexpected)
    with contextlib.ExitStack() as stack:
        for patcher in patches:
            stack.enter_context(patcher)
        for preset in ("minimal", "developer"):
            report["profiles"][preset] = run_profile(preset, arch, work, guest, calls, cli, common, transaction)
            for path in (common.STATE, common.OPT, common.ETC):
                shutil.rmtree(path)
                path.mkdir()
            common.CACHE.mkdir()
            (common.ETC/"instance.json").write_text(json.dumps(dict(commit="0"*40, arch=arch)))
            guest.installed.clear()
    return report


def run_profile(preset, arch, work, guest, calls, cli, common, transaction):
    from orcaos import profile as profiles
    steps = {}
    shipped = json.loads((ROOT/"profiles"/(preset+".json")).read_text())
    path = work/(preset+".json")
    path.write_text(json.dumps(shipped))
    # A thin first setup: the private cache holds the vendor tools, APT archives are fetched.
    plan = profiles.resolve(shipped)
    for item in plan["vendor"].values():
        (common.CACHE/item["sha256"]).write_bytes(b"placeholder")

    def step(name, argv, interrupted=False):
        """Run one orcaos command as the operator would, or a setup call (a function),
        and report what reached the guest."""
        for key in ("fetch", "preflight", "download", "switch"):
            calls[key].clear()
        simulations = len(guest.simulations)
        before = dict(guest.installed)
        out, error = io.StringIO(), None
        guest.interrupt = interrupted
        try:
            with mock_argv(argv if isinstance(argv, list) else []), contextlib.redirect_stdout(out):
                cli.main() if isinstance(argv, list) else argv()
        except KeyboardInterrupt as stop:
            error = "interrupted: "+str(stop)
        except SystemExit as stop:
            error = "exit: "+str(stop.code)
        except Exception:
            error = traceback.format_exc(limit=-3)
        state = json.loads((common.STATE/"state.json").read_text()) if (common.STATE/"state.json").exists() else None
        fetched, prepared = calls["fetch"], calls["preflight"]
        # Only packages.resolve() simulates against a planning repository (plan-*),
        # so these count the runs of the real package resolver, whatever name
        # transaction calls it by. Its result is what fetch and preflight receive.
        planning = [s for s in guest.simulations[simulations:] if s["kind"] == "plan"]
        resolved = fetched[0] if len(fetched) == 1 else None
        steps[name] = dict(
            error=error,
            pending=(common.STATE/"pending").exists(),
            # How many times the package resolver ran, and whether its one result
            # reached both the download and the final dry run.
            resolutions=len(planning),
            same_result=resolved is not None and len(prepared) == 1 and prepared[0] is resolved,
            resolved_matches_planning=resolved is not None and len(planning) == 1
            and sorted(resolved["needed"]) == planning[0]["installs"],
            planning=planning,
            offline=[s for s in guest.simulations[simulations:] if s["kind"] == "offline"],
            needed=sorted(resolved["needed"]) if isinstance(resolved, dict) else None,
            downloads=len(calls["download"]),
            added=sorted(set(guest.installed)-set(before)),
            removed=sorted(set(before)-set(guest.installed)),
            installed_matches_plan=state is not None and all(
                guest.installed.get(n) == v for n, v in state["plan"]["packages"].items()),
            groups=state["plan"]["groups"] if state else None,
            generation=state["generation"] if state else None,
            current=(common.OPT/"current").resolve().name if (common.OPT/"current").exists() else None,
        )
        return steps[name]

    # First setup: vm/firstboot.py and stick/enroll.py call transaction.apply with
    # resume set when a change is pending; vm/seed/bootstrap.py runs
    # orcaos apply --profile. Interrupt the first, then finish it as a reboot does.
    step("first setup stopped halfway", ["orcaos", "apply", "--profile", str(path)], interrupted="halfway")
    step("first setup resumed after reboot",
         lambda: transaction.apply(shipped, resume=(common.STATE/"pending").exists()))
    step("unchanged apply", ["orcaos", "apply", "--profile", str(path)])
    step("add", ["orcaos", "add", ADDED])
    removed = step("remove", ["orcaos", "remove", ADDED])
    step("add stopped before any change", ["orcaos", "add", ADDED], interrupted="before")
    # Undo the interrupted change: back to the generation it started from.
    step("rollback", ["orcaos", "rollback", str(removed["generation"])])
    step("add stopped halfway", ["orcaos", "add", ADDED], interrupted="halfway")
    step("resume", ["orcaos", "update", "resume"])
    return steps


@contextlib.contextmanager
def mock_argv(argv):
    saved = sys.argv
    sys.argv = list(argv)
    try:
        yield
    finally:
        sys.argv = saved


if __name__ == "__main__":
    report = main(ARCH)
    print(json.dumps(report, sort_keys=True))
