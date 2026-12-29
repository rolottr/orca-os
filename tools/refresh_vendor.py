"""Propose forward pins using the existing vendor channels and archive layout."""
import base64
import hashlib
from pathlib import Path
import re
import subprocess as sp
import tempfile

from orcaos.artifact import unpack
from orcaos.common import read, require, sha
from vm.acquire import fetch

GITHUB = {
    "agy": ("google-antigravity/antigravity-cli", "", "agy_cli_linux_{cpu}.tar.gz"),
    "orca-ide": ("stablyai/orca", "v", "orca-server-linux-{cpu}.tar.gz"),
    "t3": ("pingdotgg/t3code", "v", "t3-{version}-linux-{cpu}.tar.gz"),
    "uv": ("astral-sh/uv", "", "uv-{machine}-unknown-linux-gnu.tar.gz"),
}
NPM = {"claude": "@anthropic-ai/claude-code-linux-{cpu}", "codex": "@openai/codex",
       "opencode2": "@opencode/cli-linux-{cpu}", "pnpm": "pnpm"}
VENDORS = sorted(GITHUB.keys() | NPM.keys())
MAX_ARCHIVE = 512 << 20


def version(value):
    require(re.fullmatch(r"(0|[1-9]\d*)(\.(0|[1-9]\d*)){2}", value, re.ASCII), "Expected stable X.Y.Z")
    return tuple(map(int, value.split(".")))


def check_version(value, old):
    current, previous = version(value), version(old["version"])
    require(current >= previous, f"Refusing downgrade {old['version']} -> {value}")
    require(current[0] == previous[0], f"Major change to {value} needs manual review")


def download(url, limit, dest):
    sp.run(["curl", "-qfsS", "--proto", "=https", "--connect-timeout", "15",
            "--retry", "2", "--max-time", "600", "--max-filesize", str(limit),
            "--output", dest, url], check=True, stdin=sp.DEVNULL)
    require(0 < dest.stat().st_size <= limit, "Unexpected response size")


def metadata(url):
    with tempfile.TemporaryDirectory() as work:
        path = Path(work)/"metadata.json"
        download(url, 4 << 20, path)
        return read(path)


def check_integrity(src, integrity):
    digest = hashlib.sha512()
    with src.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    require("sha512-"+base64.b64encode(digest.digest()).decode() == integrity, "npm integrity mismatch")


def native(path, arch):
    with path.open("rb") as stream:
        header = stream.read(20)
    machine = {"amd64": 62, "arm64": 183}[arch]
    require(header[:6] == b"\x7fELF\x02\x01" and int.from_bytes(header[18:20], "little") == machine,
            f"Wrong ELF target for {path.name} ({arch})")


def entry_digest(src, name, arch, entry):
    require(not Path(entry).is_absolute() and ".." not in Path(entry).parts, "Unsafe entry")
    require(name != "grok", "Independently verify the Brotli payload before changing Grok")
    with tempfile.TemporaryDirectory() as work:
        target = Path(work)/name
        unpack(src, target)
        exe = target/entry
        require(exe.is_file() and exe.stat().st_size > 0, "Missing entry "+entry)
        if name != "playwright":
            require(exe.stat().st_mode & 0o111, "Entry is not executable: "+entry)
        if name == "orca-ide":
            server = exe.parents[1]
            node, = (server/"runtimes").glob("node-*/bin/node")
            native(node, arch)
            native(server/"orcad/bin/orca-terminal-host", arch)
        elif name not in ("pnpm", "playwright"):
            native(exe, arch)
        return sha(exe)


def github_asset(release, base, filename):
    matches = [a for a in release["assets"] if a["name"] == filename]
    require(len(matches) == 1, "Missing or ambiguous release asset "+filename)
    asset = matches[0]
    url = base+filename
    require(asset["browser_download_url"] == url and asset["state"] == "uploaded"
            and type(asset["size"]) is int and 0 < asset["size"] <= MAX_ARCHIVE
            and re.fullmatch("sha256:[0-9a-f]{64}", asset["digest"] or ""),
            "Invalid release asset "+filename)
    return dict(url=url, size=asset["size"], sha256=asset["digest"][7:])


def github(name, pins, work):
    repo, prefix, template = GITHUB[name]
    release = metadata(f"https://api.github.com/repos/{repo}/releases/latest")
    tag = release["tag_name"]
    require(not release["draft"] and not release["prerelease"] and tag.startswith(prefix),
            "Expected stable GitHub release")
    value = tag[len(prefix):]
    base = f"https://github.com/{repo}/releases/download/{tag}/"
    for arch, old in pins.items():
        check_version(value, old)
        cpu, machine = ("x64", "x86_64") if arch == "amd64" else ("arm64", "aarch64")
        filename = template.format(cpu=cpu, machine=machine, version=value)
        asset = github_asset(release, base, filename)
        if value == old["version"]:
            require(all(old[k] == v for k, v in asset.items()), "Same-version release changed")
            continue
        entry = old["entry"]
        if name == "orca-ide":
            sums = github_asset(release, base, "orca-server-sha256sums.txt")
            require(sums["size"] < 1 << 20, "Oversized checksums")
            path = work/"sums"
            fetch(path, sums["url"], sums["sha256"], sums["size"])
            rows = [line.split() for line in path.read_text().splitlines()]
            checks = [row[0] for row in rows if len(row) == 2 and row[1] == filename]
            require(path.stat().st_size == sums["size"] and checks == [asset["sha256"]],
                    "Orca server checksum mismatch")
            entry = f"orca-server-{value}-linux-{cpu}/bin/orca-ide"
        src = work/arch
        fetch(src, asset["url"], asset["sha256"], asset["size"])
        require(src.stat().st_size == asset["size"], "Wrong release asset size")
        pins[arch] = dict(asset, version=value, entry=entry, executable=entry_digest(src, name, arch, entry),
                          verification="GitHub release digest" +
                          (" + orca-server-sha256sums" if name == "orca-ide" else ""))


def npm(name, pins, work):
    for arch, old in pins.items():
        cpu = "x64" if arch == "amd64" else "arm64"
        package = NPM[name].format(cpu=cpu)
        registry = "https://registry.npmjs.org/"
        api = registry+package.replace("/", "%2f")+"/"
        tag = "latest-"+str(version(old["version"])[0]) if name == "pnpm" else "latest"
        data = metadata(api+tag)
        require(data["name"] == package and not data.get("deprecated"), "Unexpected or deprecated package")
        value = data["version"]
        check_version(value, old)
        build = value
        if name == "codex":
            build += "-linux-"+cpu
            require(data["optionalDependencies"]["@openai/codex-linux-"+cpu] == "npm:@openai/codex@"+build,
                    "Unknown Codex platform package")
            data = metadata(api+build)
        require(data["name"] == package and data["version"] == build and not data.get("deprecated")
                and (name == "pnpm" or (data["os"] == ["linux"] and data["cpu"] == [cpu])),
                "Unexpected npm target")
        url = f"{registry}{package}/-/{package.split('/')[-1]}-{build}.tgz"
        integrity = data["dist"]["integrity"]
        require(data["dist"]["tarball"] == url and re.fullmatch("sha512-[A-Za-z0-9+/]{86}==", integrity),
                "Unexpected npm URL or integrity")
        if value == old["version"]:
            require(url == old["url"] and "npm "+integrity == old["verification"],
                    "Same-version npm package changed")
            continue
        src = work/arch
        download(url, MAX_ARCHIVE, src)
        check_integrity(src, integrity)
        entry = old["entry"]
        pins[arch] = dict(version=value, url=url, entry=entry, size=src.stat().st_size,
                          sha256=sha(src), verification="npm "+integrity,
                          executable=entry_digest(src, name, arch, entry))


def refresh(name, catalogs):
    pins = {arch: catalog[name] for arch, catalog in catalogs.items()}
    with tempfile.TemporaryDirectory() as work:
        resolve = github if name in GITHUB else npm
        if name == "pnpm":
            require(pins["arm64"] == pins["amd64"], "Inconsistent pnpm locks")
            single = {"amd64": pins["amd64"]}
            resolve(name, single, Path(work))
            pins = dict.fromkeys(pins, single["amd64"])
        else:
            resolve(name, pins, Path(work))
    require(len({pin["version"] for pin in pins.values()}) == 1, "Release skew across architectures")
    for arch, pin in pins.items():
        catalogs[arch][name] = pin
