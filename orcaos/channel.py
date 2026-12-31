"""Signed-or-checksummed tool update channel for OrcaOS guests.

Generates, fetches, verifies and plans forward updates for the tools OrcaOS
installs outside APT: the core tools (Orca Server and the five coding clients)
and the pinned Developer extras (Bun, Node.js, pnpm, uv).

Verification reuses vm.release: SHA256SUMS must list orcaos-tools.json with its
exact SHA-256, and when release/allowed_signers holds a release key,
SHA256SUMS.sig must verify against it with OpenSSH. With no key there (as in
unsigned alpha releases), checksum verification runs and the caller reports
that the release is unsigned.
"""
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess as sp
import tempfile
from urllib.parse import urlsplit

from .common import ARCH, ETC, ROOT, atomic, read, require, unique
from .profile import CORE, VENDOR
from vm import release

MANIFEST_NAME = release.TOOLS_MANIFEST
MANIFEST_SCHEMA = 1
MAX_MANIFEST_BYTES = 1 << 20
MAX_API_BYTES = 2 << 20
CHANNEL_FILE = ETC/"channel.json"
DEFAULT_CHANNEL = "https://api.github.com/repos/rolottr/orca-os/releases"
ARCHES = ("amd64", "arm64")
# Tools updated through the channel: core (Orca Server + five coding CLIs)
# and the pinned Developer extras (Bun, Node.js, pnpm, uv).
CHANNEL_TOOLS = tuple(sorted(set(CORE) | set(VENDOR["developer"])))
VERSION_RE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", re.ASCII)
HEX64_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
GITHUB_RELEASES_RE = re.compile(
    r"https://api\.github\.com/repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/releases(?:/latest|/tags/[^/?#]+)?$"
)
REQUIRED_TOOL_KEYS = frozenset(("entry", "executable", "sha256", "size", "url", "verification", "version"))


def parse_version(value):
    """Parse a strict X.Y.Z version into an integer triple for comparison."""
    require(type(value) is str and VERSION_RE.fullmatch(value), "CHANNEL-MANIFEST")
    return tuple(int(part) for part in value.split("."))


def is_newer(candidate, current):
    """True when candidate is strictly newer than current."""
    return parse_version(candidate) > parse_version(current)


def validate_url(url, code="CHANNEL-URL"):
    """Require a clean HTTPS URL with a host and no embedded credentials."""
    require(type(url) is str and len(url) <= 2048 and url.isprintable()
            and not any(ch.isspace() for ch in url), code)
    parts = urlsplit(url)
    require(parts.scheme == "https" and bool(parts.hostname) and parts.username is None
            and parts.password is None and not parts.fragment, code)
    return url


def expected_entry(name, version, arch, previous_entry=None):
    """Expected archive entry path for a channel tool on arch."""
    cpu = "x64" if arch == "amd64" else "arm64"
    if name == "orca-ide":
        return f"orca-server-{version}-linux-{cpu}/bin/orca-ide"
    if name == "node":
        return f"node-v{version}-linux-{cpu}/bin/node"
    return previous_entry


def validate_tool_entry(name, item, arch, previous=None):
    """Validate one tool record from a manifest against OrcaOS pin rules."""
    require(isinstance(item, dict) and set(item) == REQUIRED_TOOL_KEYS, "CHANNEL-MANIFEST")
    require(all(type(item[k]) is str for k in REQUIRED_TOOL_KEYS - {"size"})
            and type(item["size"]) is int and 0 < item["size"] < (1 << 30), "CHANNEL-MANIFEST")
    parse_version(item["version"])
    validate_url(item["url"], "CHANNEL-MANIFEST")
    require(HEX64_RE.fullmatch(item["sha256"]) and HEX64_RE.fullmatch(item["executable"]), "CHANNEL-MANIFEST")
    require(bool(item["verification"].strip()) and item["verification"].isprintable(), "CHANNEL-MANIFEST")
    entry = item["entry"]
    require(bool(entry) and not Path(entry).is_absolute() and ".." not in Path(entry).parts, "CHANNEL-MANIFEST")
    expected = expected_entry(name, item["version"], arch, previous["entry"] if previous else None)
    if expected is not None:
        require(entry == expected, "CHANNEL-MANIFEST")
    return item


def build_manifest(root=ROOT, revision=None, release_version=None):
    """Generate the per-architecture tools manifest from the repository's locks."""
    root = Path(root)
    if revision is None:
        from vm.downloads import kit_revision
        revision = kit_revision(root)
    require(type(revision) is str and COMMIT_RE.fullmatch(revision), "CHANNEL-MANIFEST")
    if release_version is None:
        release_version = (root/"release/VERSION").read_text().strip()
    require(type(release_version) is str and bool(release_version) and release_version.isprintable(),
            "CHANNEL-MANIFEST")
    architectures = {}
    for arch in ARCHES:
        vendor = read(root/"locks"/arch/"vendor.json")
        tools = {}
        for name in CHANNEL_TOOLS:
            require(name in vendor, "CHANNEL-MANIFEST")
            tools[name] = validate_tool_entry(name, dict(vendor[name]), arch)
        architectures[arch] = tools
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "release": release_version,
        "commit": revision,
        "architectures": architectures,
    }
    rollback = read(root/"release/upgrade.json").get("server_rollback")
    if rollback:
        manifest["server_rollback"] = rollback
    # Round-trip through the strict parser so generated output always validates.
    parse_manifest(serialize_manifest(manifest))
    return manifest


def serialize_manifest(manifest):
    """Deterministic UTF-8 JSON bytes for a tools manifest."""
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")


def parse_manifest(payload, arch=None):
    """Parse and strictly validate manifest JSON bytes."""
    require(isinstance(payload, (bytes, bytearray)) and 0 < len(payload) <= MAX_MANIFEST_BYTES,
            "CHANNEL-MANIFEST")

    def reject_number(value):
        raise ValueError("CHANNEL-MANIFEST")

    try:
        data = json.loads(payload.decode("utf-8"), object_pairs_hook=unique,
                          parse_constant=reject_number, parse_float=reject_number)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("CHANNEL-MANIFEST") from error
    require(isinstance(data, dict)
            and set(data) - {"server_rollback"} == {"schema", "release", "commit", "architectures"}
            and type(data["schema"]) is int and data["schema"] == MANIFEST_SCHEMA
            and type(data["release"]) is str and bool(data["release"].strip()) and data["release"].isprintable()
            and type(data["commit"]) is str and COMMIT_RE.fullmatch(data["commit"])
            and isinstance(data["architectures"], dict) and bool(data["architectures"]),
            "CHANNEL-MANIFEST")
    rollback = data.get("server_rollback", {})
    require(isinstance(rollback, dict) and all(
        HEX64_RE.fullmatch(target) and isinstance(sources, list)
        and all(isinstance(source, str) and HEX64_RE.fullmatch(source) for source in sources)
        for target, sources in rollback.items()), "CHANNEL-MANIFEST")
    arches = (arch,) if arch else ARCHES
    for target in arches:
        require(target in data["architectures"], "CHANNEL-MANIFEST")
        section = data["architectures"][target]
        require(isinstance(section, dict) and bool(section), "CHANNEL-MANIFEST")
        for name, item in section.items():
            require(type(name) is str and isinstance(item, dict), "CHANNEL-MANIFEST")
            if name in CHANNEL_TOOLS:
                validate_tool_entry(name, item, target)
    return data


def channel_url(override=None):
    """Return (url, source) where source is 'override', 'configured', or 'default'."""
    if override is not None:
        return validate_url(override), "override"
    if CHANNEL_FILE.is_file():
        config = read(CHANNEL_FILE)
        require(isinstance(config, dict) and set(config) == {"url"}, "CHANNEL-URL")
        return validate_url(config["url"]), "configured"
    return DEFAULT_CHANNEL, "default"


def set_channel(url):
    """Persist a custom HTTPS update channel URL in /etc/orcaos/channel.json."""
    validate_url(url)
    CHANNEL_FILE.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    atomic(CHANNEL_FILE, {"url": url}, 0o644)
    return dict(url=url, source="configured", file=str(CHANNEL_FILE))


def reset_channel():
    """Remove any custom channel setting and return to the default GitHub channel."""
    CHANNEL_FILE.unlink(missing_ok=True)
    return dict(url=DEFAULT_CHANNEL, source="default", file=str(CHANNEL_FILE))


def curl_get(url, limit, *, timeout=60, retries=2, headers=()):
    """Download one HTTPS URL into bytes with strict protocol and size limits."""
    validate_url(url, "CHANNEL-FETCH")
    with tempfile.TemporaryDirectory() as work:
        dest = Path(work)/"response"
        command = ["curl", "-qfsSL", "--proto", "=https", "--proto-redir", "=https",
                   "--connect-timeout", str(min(15, timeout)), "--max-time", str(timeout),
                   "--retry", str(retries), "--max-filesize", str(limit),
                   "-o", str(dest)]
        for header in headers:
            command.extend(["-H", header])
        command.append(url)
        result = sp.run(command, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        if result.returncode == 22:
            raise FileNotFoundError(url)
        if result.returncode != 0:
            raise ValueError("CHANNEL-FETCH")
        data = dest.read_bytes()
    require(0 < len(data) <= limit, "CHANNEL-FETCH")
    return data


def _release_files(item):
    """The manifest, sums and signature URLs and tag of one available release, or None
    when it is a draft, withdrawn or lacks orcaos-tools.json or SHA256SUMS."""
    if not release.available(item) or not isinstance(item.get("assets"), list):
        return None
    assets = {}
    for asset in item["assets"]:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        if name in (MANIFEST_NAME, release.SUMS, release.SUMS+".sig"):
            require(name not in assets, "CHANNEL-FETCH")
            if asset.get("state", "uploaded") == "uploaded":
                assets[name] = validate_url(asset.get("browser_download_url", ""), "CHANNEL-FETCH")
    tag = item.get("tag_name")
    if MANIFEST_NAME not in assets or release.SUMS not in assets or not (
            type(tag) is str and tag.strip() and tag.isprintable()):
        return None
    return assets[MANIFEST_NAME], assets[release.SUMS], assets.get(release.SUMS+".sig"), tag


def _pick_github_release(payload):
    """Pick the newest available release (prereleases included) with a tools manifest from GitHub API JSON."""
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("CHANNEL-FETCH") from error
    if isinstance(parsed, dict):
        releases = [parsed]
    elif isinstance(parsed, list):
        releases = parsed
    else:
        raise ValueError("CHANNEL-FETCH")
    chosen = next(filter(None, map(_release_files, releases)), None)
    require(chosen is not None, "CHANNEL-NO-MANIFEST")
    return chosen


def resolve_channel(url, fetch_bytes):
    """Resolve a channel URL (GitHub releases API or private mirror) to file URLs.

    Return (manifest_url, sums_url, sig_url_or_None, release_tag_or_None).
    """
    validate_url(url)
    base_no_query = url.split("?", 1)[0]
    if GITHUB_RELEASES_RE.fullmatch(base_no_query):
        api_url = url if "?" in url or not base_no_query.endswith("/releases") else url+"?per_page=10"
        try:
            payload = fetch_bytes(api_url, MAX_API_BYTES,
                                  headers=("Accept: application/vnd.github+json", "User-Agent: orcaos"))
        except FileNotFoundError as error:
            raise ValueError("CHANNEL-FETCH") from error
        return _pick_github_release(payload)
    # Private mirror: either a directory URL or a direct .../orcaos-tools.json URL.
    if base_no_query.endswith("/"+MANIFEST_NAME):
        prefix = base_no_query[:-len("/"+MANIFEST_NAME)]
    else:
        prefix = base_no_query.rstrip("/")
    return f"{prefix}/{MANIFEST_NAME}", f"{prefix}/{release.SUMS}", f"{prefix}/{release.SUMS}.sig", None


def fetch_manifest(url=None, *, arch=ARCH, allowed=None, expected_sha256=None,
                   timeout=60, retries=2, fetcher=None):
    """Fetch and verify orcaos-tools.json from the configured or given channel.

    Uses SHA256SUMS and, whenever release/allowed_signers has a release key,
    requires a valid OpenSSH signature in SHA256SUMS.sig via vm.release.
    """
    resolved_url, source = channel_url(url)
    allowed = Path(allowed) if allowed is not None else release.SIGNERS
    if expected_sha256 is not None:
        require(type(expected_sha256) is str and HEX64_RE.fullmatch(expected_sha256), "CHANNEL-DIGEST")

    def get(target_url, limit, headers=()):
        if fetcher is not None:
            return fetcher(target_url, limit)
        return curl_get(target_url, limit, timeout=timeout, retries=retries, headers=headers)

    manifest_url, sums_url, sig_url, release_tag = resolve_channel(resolved_url, get)
    try:
        sums_bytes = get(sums_url, release.SUMS_LIMIT)
    except FileNotFoundError as error:
        raise ValueError("CHANNEL-NO-MANIFEST") from error

    trusted_keys = release.keys(allowed)
    sig_bytes = None
    if trusted_keys:
        require(sig_url is not None, "CHANNEL-SIGNATURE")
        try:
            sig_bytes = get(sig_url, release.SIGNATURE_LIMIT)
        except FileNotFoundError as error:
            raise ValueError("CHANNEL-SIGNATURE") from error

    with tempfile.TemporaryDirectory() as work:
        sums_path = Path(work)/release.SUMS
        sums_path.write_bytes(sums_bytes)
        if sig_bytes is not None:
            (Path(work)/(release.SUMS+".sig")).write_bytes(sig_bytes)
        try:
            # Suppress trusted_sums' unsigned notice on stdout so --json stays valid.
            if trusted_keys:
                verified_sums, sig_report = release.trusted_sums(sums_path, allowed)
            else:
                verified_sums, sig_report = release.read_once(sums_path, release.SUMS_LIMIT), None
        except ValueError as error:
            raise ValueError("CHANNEL-SIGNATURE") from error

    try:
        listed = release.entries(verified_sums, release.SUMS)
    except ValueError as error:
        raise ValueError("CHANNEL-DIGEST") from error
    require(MANIFEST_NAME in listed, "CHANNEL-DIGEST")
    manifest_digest = listed[MANIFEST_NAME]
    if expected_sha256 is not None:
        require(manifest_digest == expected_sha256, "CHANNEL-DIGEST")

    try:
        manifest_bytes = get(manifest_url, MAX_MANIFEST_BYTES)
    except FileNotFoundError as error:
        raise ValueError("CHANNEL-NO-MANIFEST") from error

    actual_digest = hashlib.sha256(manifest_bytes).hexdigest()
    require(actual_digest == manifest_digest, "CHANNEL-DIGEST")
    manifest = parse_manifest(manifest_bytes, arch=arch)
    return dict(
        manifest=manifest,
        sha256=actual_digest,
        signed=bool(sig_report),
        signature=sig_report,
        release=release_tag or manifest["release"],
        commit=manifest["commit"],
        channel=resolved_url,
        channel_source=source,
    )


def plan_updates(state, manifest, arch=ARCH):
    """Compare installed channel tools in state against a verified manifest.

    Return (changes, overrides) where changes maps each newer tool name to
    {"from": old_version, "to": new_version, "current": old_pin, "candidate": new_pin}
    and overrides is the merged overrides dict for transaction.apply().
    Only forward updates of already-selected channel tools are included.
    """
    installed = state["plan"]["vendor"]
    available = manifest["architectures"][arch]
    overrides = dict(state.get("overrides", {}))
    changes = {}
    for name in sorted(installed):
        if name not in CHANNEL_TOOLS or name not in available:
            continue
        current = installed[name]
        candidate = validate_tool_entry(name, available[name], arch, previous=current)
        if is_newer(candidate["version"], current["version"]):
            changes[name] = {
                "from": current["version"],
                "to": candidate["version"],
                "current": current,
                "candidate": candidate,
            }
            overrides[name] = candidate
    return changes, overrides


def check(state, *, url=None, arch=ARCH, allowed=None, expected_sha256=None,
          timeout=60, retries=2, fetcher=None):
    """Fetch, verify and compare the update channel against state without changing anything."""
    fetched = fetch_manifest(url, arch=arch, allowed=allowed, expected_sha256=expected_sha256,
                             timeout=timeout, retries=retries, fetcher=fetcher)
    changes, overrides = plan_updates(state, fetched["manifest"], arch=arch)
    if "orca-ide" in changes:
        server = changes["orca-ide"]
        allowed = fetched["manifest"].get("server_rollback", {}).get(server["candidate"]["executable"], [])
        server["reversible"] = bool(fetched["signed"] or expected_sha256) and server["current"]["executable"] in allowed
    summary = {name: {"from": item["from"], "to": item["to"]} for name, item in changes.items()}
    return dict(
        arch=arch,
        channel=fetched["channel"],
        channel_source=fetched["channel_source"],
        release=fetched["release"],
        commit=fetched["commit"],
        manifest_sha256=fetched["sha256"],
        signed=fetched["signed"],
        up_to_date=not summary,
        updates=summary,
    ), changes, overrides


def format_check(result):
    """Human-readable summary for `orcaos update check`."""
    buf = io.StringIO()
    trust = "signed" if result["signed"] else "unsigned, checked against SHA256SUMS only"
    print(f"Channel: {result['channel']} (release {result['release']}, {trust})", file=buf)
    updates = result["updates"]
    if not updates:
        print("All installed tools are up to date.", file=buf)
    else:
        noun = "update" if len(updates) == 1 else "updates"
        print(f"Available tool {noun} ({len(updates)}):", file=buf)
        for name, item in sorted(updates.items()):
            print(f"  {name}: {item['from']} -> {item['to']}", file=buf)
        print("Run: sudo orcaos update tools", file=buf)
    return buf.getvalue()


def doctor_line(state, *, arch=ARCH, allowed=None, timeout=10, fetcher=None):
    """One-line informational tool-update status for `orcaos doctor`. Never raises."""
    try:
        result, _, _ = check(state, arch=arch, allowed=allowed, timeout=timeout, retries=0, fetcher=fetcher)
    except (ValueError, KeyError, TypeError, OSError, sp.SubprocessError) as error:
        reason = str(error) if type(error) is ValueError else type(error).__name__
        return f"unavailable ({reason})"
    updates = result["updates"]
    if not updates:
        return f"up to date (release {result['release']})"
    noun = "update" if len(updates) == 1 else "updates"
    items = ", ".join(f"{name} {item['from']}->{item['to']}" for name, item in sorted(updates.items()))
    return f"{len(updates)} tool {noun} available ({items}). Run: sudo orcaos update tools"
