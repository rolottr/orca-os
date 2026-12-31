"""Release checksums and optional signatures.

SHA256SUMS lists the SHA-256 of every release file. A release may also carry
SHA256SUMS.sig, made with an SSH key through ssh-keygen -Y. The trusted
public keys are committed in release/allowed_signers.

- With no key in release/allowed_signers, as for unsigned releases, downloads
  are checked against SHA256SUMS only and the tools say that the release is
  unsigned.
- With a key there, SHA256SUMS.sig is required and must verify. A missing or
  stripped signature is an error, never a silent fallback to checksums.

SHA256SUMS and its signature are each read once, with a size limit, and the
signature check and the parser use those same bytes.
"""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess as sp
import tempfile

from orcaos.common import require
from vm.keys import public_key

ROOT = Path(__file__).resolve().parents[1]
SIGNERS = ROOT/"release/allowed_signers"
NAMESPACE = "orcaos-release"
PRINCIPAL = "orcaos-release"
SUMS = "SHA256SUMS"
TOOLS_MANIFEST = "orcaos-tools.json"
LINE = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9._+-]+)")
SIGNER = re.compile(r'orcaos-release namespaces="orcaos-release" (ssh-ed25519 [A-Za-z0-9+/]+=*)(?: [^\r\n]*)?')
# Files a release publishes. A download folder may hold other files, but none
# with these names unless SHA256SUMS lists them.
RELEASE_NAME = re.compile(r"orcaos-.*")
SUMS_LIMIT = 1 << 20
SIGNATURE_LIMIT = 64 << 10
# A maintainer withdraws a release by starting its notes with "Withdrawn", see docs/releasing.md.
WITHDRAWN = re.compile(r"[#*!\s]*withdrawn\b", re.IGNORECASE)
PRESETS = ("developer", "minimal")
PLATFORMS = ("linux/amd64", "linux/arm64")
ARCHES = ("amd64", "arm64")
VPS_ARCHES = ("amd64",)
PART_SIZE = 1 << 30
USAGE = ("Usage: python3 -B -m vm.release names REVISION developer|minimal linux/amd64|linux/arm64 [amd64|arm64]\n"
         "       python3 -B -m vm.release quickstart REVISION SHA256SUMS VERSION OWNER/REPOSITORY")
# One start block per host and profile in the release notes: (heading, guest arch, file suffix, note).
QUICKSTART = (
    ("Linux x86-64, QCOW2 with KVM", "amd64", ".qcow2",
     "The release boot-checks the Minimal file of this route. Install QEMU, qemu-img and OVMF first "
     "(on Ubuntu or Debian: `sudo apt install qemu-system-x86 qemu-utils ovmf`)."),
    ("macOS on Apple silicon, arm64 Docker archive", "arm64", ".docker.tar.gz",
     "Runs under software emulation in Docker Desktop, so it is slow: expect many minutes to the first "
     "`ORCAOS READY`. Set Docker Desktop's memory first, see the README's sizing table."),
    ("Windows, inside WSL 2 with Docker Desktop", "amd64", ".docker.tar.gz",
     "Run it in a WSL 2 Linux terminal with Docker Desktop's WSL integration on. Set the memory in "
     "`.wslconfig` first, see the README's sizing section. This route has not been boot-checked."),
)
UNSIGNED = ("This release is unsigned: this kit has no release key in release/allowed_signers. "
            "Files are checked against SHA256SUMS only, which shows they are intact but not who "
            "published them. Take SHA256SUMS from the official release page.")


def read_once(path, limit):
    """Read a regular file once, without following a final link. Return its bytes."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        raise ValueError(f"Missing {path}.") from None
    except OSError:
        raise ValueError(f"{path} must be a regular file, not a link.") from None
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode), f"{path} must be a regular file, not a link.")
        data = b""
        while len(data) <= limit:
            chunk = os.read(fd, limit+1-len(data))
            if not chunk:
                break
            data += chunk
        require(len(data) <= limit, f"{path} is larger than {limit} bytes.")
        return data
    finally:
        os.close(fd)


def available(record):
    """True for a published, non-draft GitHub release that is not withdrawn. A release is
    withdrawn when the first non-empty line of its notes starts with Withdrawn."""
    if not isinstance(record, dict) or record.get("draft") is not False:
        return False
    first = next((line for line in str(record.get("body") or "").splitlines() if line.strip()), "")
    return not WITHDRAWN.match(first)


def release_names(revision, preset, platform="linux/amd64", arch="amd64"):
    """The published names for one guest architecture, profile and Docker engine platform:
    (base name, installer kit, Docker archive, Docker tag).

    base name + ".qcow2" and + ".iso" are the disk and installer ISO. The
    installer kit is shared across profiles and guest architectures.
    An arm64 guest runs on a linux/arm64 Docker engine. describe() reads these names back.
    """
    require(re.fullmatch("[0-9a-f]{12,40}", revision) and preset in PRESETS and
            platform in PLATFORMS and arch in ARCHES, USAGE)
    require(arch == "amd64" or platform == "linux/arm64", USAGE)
    rev12 = revision[:12]
    minimal = "-minimal" if preset == "minimal" else ""
    cross = arch == "amd64" and platform == "linux/arm64"
    base = f"orcaos-{rev12}-{arch}{minimal}"
    archive = base + (".runner-arm64" if cross else "") + ".docker.tar.gz"
    tag = f"orcaos:{rev12}-{arch}{minimal}" + ("-runner-arm64" if cross else "")
    return base, f"orcaos-{rev12}-amd64.builder.tar.gz", archive, tag


def vps_name(revision, arch="amd64"):
    """The small VPS writer ISO. It stays one file so a provider's panel can fetch it from one URL."""
    require(re.fullmatch("[0-9a-f]{12,40}", revision) and arch in VPS_ARCHES, USAGE)
    return f"orcaos-{revision[:12]}-{arch}-vps.iso"


def split(name):
    """True for an ISO that is published as NAME.sha256 and 1 GiB parts."""
    return name.endswith(".iso") and not name.endswith("-vps.iso")


def signers(allowed=None):
    allowed = allowed or SIGNERS
    return [line for line in allowed.read_text().splitlines() if line.strip() and not line.lstrip().startswith("#")]


def keys(allowed=None):
    """("ssh-ed25519", base64) of each allowed signer. Every non-comment line must be one."""
    found = set()
    for line in signers(allowed):
        match = SIGNER.fullmatch(line.strip())
        try:
            key = match and public_key(match[1])
        except ValueError:
            key = None
        require(key, f"Invalid line in {allowed or SIGNERS}: expected "
                     'orcaos-release namespaces="orcaos-release" ssh-ed25519 KEY')
        found.add(tuple(key.split()))
    return found


def signature_of(sums):
    return sums.with_name(sums.name+".sig")


def trusted_sums(sums, allowed=None):
    """Read SHA256SUMS once and check it. Return (bytes, ssh-keygen report or None when unsigned)."""
    allowed = allowed or SIGNERS
    data = read_once(sums, SUMS_LIMIT)
    signature_file = signature_of(sums)
    signature = read_once(signature_file, SIGNATURE_LIMIT) if os.path.lexists(signature_file) else None
    if not keys(allowed):
        print("OrcaOS:", UNSIGNED, flush=True)
        if signature is not None:
            print(f"OrcaOS found {signature_file.name}, but cannot check it without a release key. "
                  "See docs/releasing.md to check it yourself.", flush=True)
        return data, None
    require(signature is not None,
            f"{signature_file.name} is missing. This kit trusts a release key, so it refuses checksums "
            "without a valid signature. Download SHA256SUMS.sig from the same release page.")
    with tempfile.TemporaryDirectory() as work:
        path = Path(work)/"SHA256SUMS.sig"
        path.write_bytes(signature)
        result = sp.run(["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", PRINCIPAL, "-n", NAMESPACE,
                         "-s", str(path)], input=data, stdout=sp.PIPE, stderr=sp.STDOUT)
    require(result.returncode == 0,
            f"{sums.name} does not match {signature_file.name} and the OrcaOS release key. "
            "Do not use these files. Download them again from the release page.")
    return data, result.stdout.decode(errors="replace").strip()


def check(sums, allowed=None):
    """Check SHA256SUMS. Return ssh-keygen's report, or None for an unsigned release."""
    return trusted_sums(sums, allowed)[1]


def entries(data, name=SUMS):
    """Parse SHA256SUMS bytes: {file name: digest}. Every line must be well formed."""
    found = {}
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError(f"Unexpected bytes in {name}.") from None
    for line in text.splitlines():
        match = LINE.fullmatch(line)
        require(match and match[2] not in found, f"Unexpected line in {name}: {line[:80]}")
        found[match[2]] = match[1]
    require(found, f"{name} lists no files.")
    return found


def listed(sums):
    return entries(read_once(sums, SUMS_LIMIT), sums.name)


def listing(folder):
    """SHA256SUMS text for every regular file in a release folder."""
    names = [p.name for p in folder.iterdir() if p.name not in (SUMS, SUMS+".sig") and not p.name.startswith(".")]
    return listing_of(folder, names)


def listing_of(folder, names):
    lines = []
    for path in (folder/name for name in sorted(names)):
        require(path.is_file() and not path.is_symlink() and LINE.fullmatch("0"*64+"  "+path.name),
                f"Unexpected release file {path.name}.")
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                h.update(chunk)
        lines.append(h.hexdigest()+"  "+path.name+"\n")
    require(lines, f"No release files in {folder}.")
    return "".join(lines)


def check_files(folder, strict=True, data=None):
    """Compare files with SHA256SUMS. Return (checked, missing).

    strict, for the maintainer's release folder: every file listed and present.
    Otherwise, for a download folder: each listed file that is present must be a
    regular file and match, and no unlisted file may look like a release file.
    data is SHA256SUMS as already read and checked.
    """
    expected = entries(data, SUMS) if data is not None else listed(folder/SUMS)
    if strict:
        actual = {line[66:]: line[:64] for line in listing(folder).splitlines()}
        extra = sorted(set(actual) - set(expected))
        require(not extra, "Files not in "+SUMS+": "+", ".join(extra))
    else:
        links = sorted(name for name in expected if os.path.lexists(folder/name) and
                       not stat.S_ISREG(os.lstat(folder/name).st_mode))
        require(not links, "Not regular files (links are refused): "+", ".join(links))
        unlisted = sorted(p.name for p in folder.iterdir() if RELEASE_NAME.fullmatch(p.name) and
                          p.name not in expected)
        joined = [name for name in unlisted if split(name) and name+".sha256" in expected
                  and os.path.lexists(folder/(name+".sha256"))]
        unlisted = [name for name in unlisted if name not in joined]
        require(not unlisted, "Release files not in "+SUMS+": "+", ".join(unlisted)
                + ". Use SHA256SUMS from the same release.")
        present = [name for name in expected if os.path.lexists(folder/name)]
        actual = {line[66:]: line[:64] for line in listing_of(folder, present).splitlines()} if present else {}
    wrong = sorted(name for name in actual if actual[name] != expected[name])
    require(not wrong, "Files that do not match "+SUMS+": "+", ".join(wrong))
    if not strict:
        # A whole ISO joined from its parts is checked against its listed .sha256.
        for name in joined:
            check_joined(folder, name, expected)
            actual[name] = None
    missing = sorted(set(expected) - set(actual))
    require(not (strict and missing), "Files listed in "+SUMS+" but missing: "+", ".join(missing))
    return sorted(actual), missing


def sign(folder, key, allowed=None, write_sums=False):
    """Sign a complete release folder's SHA256SUMS with the release key.

    SHA256SUMS is read once. That snapshot is checked against every file,
    signed as a private copy and the signature verified against it. Only if
    SHA256SUMS and every file still match the snapshot afterwards is
    SHA256SUMS.sig written, and the folder is then checked once more as a
    download would be. A change during signing leaves no signature.
    """
    allowed = allowed or SIGNERS
    sums = folder/SUMS
    if write_sums:
        require(not os.path.lexists(sums), f"{sums} already exists.")
        sums.write_text(listing(folder))
    signature = signature_of(sums)
    require(not os.path.lexists(signature), f"{signature} already exists.")
    public = sp.run(["ssh-keygen", "-y", "-f", str(key)], stdin=sp.DEVNULL, stdout=sp.PIPE, text=True,
                    check=True).stdout.split()[:2]
    require(tuple(public) in keys(allowed), f"The public half of {key} is not in {allowed}. Commit it there first.")
    data = read_once(sums, SUMS_LIMIT)
    check_files(folder, data=data)
    with tempfile.TemporaryDirectory() as work:
        copy = Path(work)/SUMS
        copy.write_bytes(data)
        sp.run(["ssh-keygen", "-Y", "sign", "-q", "-f", str(key), "-n", NAMESPACE, str(copy)],
               stdin=sp.DEVNULL, check=True)
        made = read_once(signature_of(copy), SIGNATURE_LIMIT)
        result = sp.run(["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", PRINCIPAL, "-n", NAMESPACE,
                         "-s", str(signature_of(copy))], input=data, stdout=sp.PIPE, stderr=sp.STDOUT)
        require(result.returncode == 0, "The new signature does not verify. Nothing was written.")
    require(read_once(sums, SUMS_LIMIT) == data, f"{SUMS} changed while it was signed. Nothing was written.")
    check_files(folder, data=data)
    fd = os.open(signature, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as out:
        out.write(made)
    try:
        published_data, report = trusted_sums(sums, allowed)
        require(published_data == data, f"{SUMS} changed while it was signed.")
        check_files(folder, data=published_data)
    except BaseException:
        signature.unlink()
        raise
    return report


def normalize_arches(arches):
    selected = tuple(dict.fromkeys(arches))
    require(selected and all(arch in ARCHES for arch in selected),
            "Unknown guest architecture. Choose amd64, arm64 or both.")
    return selected


def published(revision, arches=ARCHES):
    """Every file a complete release of this revision uploads, before splitting ISOs."""
    names = {TOOLS_MANIFEST}
    for arch in normalize_arches(arches):
        platforms = PLATFORMS if arch == "amd64" else ("linux/arm64",)
        for preset in PRESETS:
            for platform in platforms:
                base, kit, archive, _ = release_names(revision, preset, platform, arch)
                names |= {kit, archive, base+".qcow2", base+".iso"}
        if arch in VPS_ARCHES:
            names.add(vps_name(revision, arch))
    return names


def iso_manifest(iso):
    """The whole-ISO digest line, in the format shasum -a 256 -c reads."""
    return listing_of(iso.parent, [iso.name])


def split_iso(iso, part_size=PART_SIZE):
    """Write ISO.sha256, split ISO into ISO.part-aa, -ab... like split -b, check the parts
    join to the same digest and remove the whole ISO. Return the new file names."""
    manifest = iso.with_name(iso.name+".sha256")
    require(not os.path.lexists(manifest), f"{manifest.name} already exists.")
    line = iso_manifest(iso)
    suffixes = [a+b for a in "abcdefghijklmnopqrstuvwxyz" for b in "abcdefghijklmnopqrstuvwxyz"]
    parts, joined = [], hashlib.sha256()
    with iso.open("rb") as source:
        while True:
            chunk = source.read(part_size)
            if not chunk:
                break
            require(len(parts) < len(suffixes), f"{iso.name} needs more than {len(suffixes)} parts.")
            part = iso.with_name(f"{iso.name}.part-{suffixes[len(parts)]}")
            with part.open("xb") as out:
                out.write(chunk)
            parts.append(part)
    for part in parts:
        with part.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                joined.update(chunk)
    require(parts and joined.hexdigest() == line[:64], f"The parts of {iso.name} do not join to the same file.")
    with manifest.open("x") as out:
        out.write(line)
    iso.unlink()
    return [manifest.name]+[part.name for part in parts]


def prepare(folder, part_size=PART_SIZE, complete=True, arches=ARCHES):
    """Turn a folder of built files into a release folder: split each ISO next to a
    whole-ISO digest file, then write SHA256SUMS for everything and check it.

    complete: the folder must hold exactly the files of one release for arches,
    for both profiles and the matching Docker platforms, and nothing else.
    """
    arches = normalize_arches(arches)
    sums = folder/SUMS
    require(not os.path.lexists(sums) and not os.path.lexists(signature_of(sums)),
            f"{folder} already has {SUMS}. Start from a folder with only the built files.")
    names = sorted(p.name for p in folder.iterdir())
    hidden = [name for name in names if name.startswith(".")]
    require(not hidden, "Remove hidden files first: "+", ".join(hidden))
    links = [name for name in names if not stat.S_ISREG(os.lstat(folder/name).st_mode)]
    require(not links, "Not regular files (links are refused): "+", ".join(links))
    kits = [re.fullmatch(r"orcaos-([0-9a-f]{12})-amd64\.builder\.tar\.gz", name) for name in names]
    kits = [match for match in kits if match]
    require(len(kits) == 1, "Put exactly one installer kit (orcaos-<rev12>-amd64.builder.tar.gz) in the folder.")
    expected = published(kits[0][1], arches=arches)
    unexpected = sorted(set(names) - expected)
    require(not unexpected, "Not release files of this revision: "+", ".join(unexpected)
            + ". Never upload a private cache or files from another build.")
    missing = sorted(expected - set(names))
    require(not (complete and missing), "Missing for a complete release: "+", ".join(missing))
    for name in names:
        if split(name):
            split_iso(folder/name, part_size)
    sums.write_text(listing(folder))
    check_files(folder)
    if complete:
        check_release(folder, read_once(sums, SUMS_LIMIT), kits[0][1], signed=False, arches=arches)
    return sorted(p.name for p in folder.iterdir())


def release_uploads(revision, listed_names, arches=ARCHES):
    """The exact upload set of a complete release of revision, as tools/release-files
    leaves it: every file of published(revision, arches) with each ISO replaced by
    NAME.iso.sha256 and its parts NAME.iso.part-aa, -ab... in order. The number
    of parts comes from listed_names. Return (uploads, {iso: [listed parts]})."""
    uploads, isos = set(), {}
    for name in sorted(published(revision, arches=arches)):
        if not split(name):
            uploads.add(name)
            continue
        parts = sorted(n for n in listed_names if re.fullmatch(re.escape(name)+r"\.part-[a-z]{2}", n))
        isos[name] = parts
        # The first part is always expected, so a listing without parts reports it missing.
        uploads |= {name+".sha256", name+".part-aa", *parts}
    return uploads, isos


def check_release(folder, data, revision, signed, arches=ARCHES):
    """Maintainer check of a release folder before upload. Stricter than a download check:

    - SHA256SUMS lists exactly the upload set of revision for arches: every expected
      file, nothing of another revision and nothing else;
    - the folder holds exactly those files, SHA256SUMS and, only for a signed
      release, SHA256SUMS.sig: no hidden file, no joined ISO, nothing unlisted;
    - every file is a regular file that matches, so nothing is skipped;
    - the parts of each ISO join to the digest in its .sha256 file.

    data is SHA256SUMS as already read and checked. Return the checked names.
    """
    arches = normalize_arches(arches)
    require(re.fullmatch("[0-9a-f]{12,40}", revision or ""), "Give the release commit as --revision: 12 to 40 lowercase hexadecimal digits.")
    listed_names = entries(data, SUMS)
    uploads, isos = release_uploads(revision, listed_names, arches=arches)
    rev12 = revision[:12]
    foreign = sorted(set(listed_names) - uploads)
    require(not foreign, f"{SUMS} lists files that are not part of release {rev12}: "+", ".join(foreign)
            + ". Check that this folder and this checkout are the same frozen release commit.")
    missing = sorted(uploads - set(listed_names))
    require(not missing, f"{SUMS} does not list these files of release {rev12}: "+", ".join(missing)
            + ". Prepare the folder again with tools/release-files from the complete set of originals.")
    suffixes = [a+b for a in "abcdefghijklmnopqrstuvwxyz" for b in "abcdefghijklmnopqrstuvwxyz"]
    for iso, parts in sorted(isos.items()):
        require(parts == [f"{iso}.part-{s}" for s in suffixes[:len(parts)]],
                f"{SUMS} must list the parts of {iso} from {iso}.part-aa on, with none left out.")
    allowed = set(uploads) | {SUMS} | ({SUMS+".sig"} if signed else set())
    present = {p.name for p in folder.iterdir()}
    joined = sorted(n for n in present - allowed if n in isos)
    require(not joined, "Whole ISOs do not belong in the upload folder: "+", ".join(joined)
            + ". Join ISOs in a separate folder and remove them from this one.")
    extra = sorted(present - allowed)
    require(not extra, "Not part of the release, remove before uploading: "+", ".join(extra))
    absent = sorted(uploads - present)
    require(not absent, "Files listed in "+SUMS+" but missing: "+", ".join(absent))
    checked, skipped = check_files(folder, strict=True, data=data)
    require(not skipped and set(checked) == uploads, "Not every release file was checked.")
    for iso, parts in sorted(isos.items()):
        manifest = read_once(folder/(iso+".sha256"), 4096)
        require(hashlib.sha256(manifest).hexdigest() == listed_names[iso+".sha256"],
                f"{iso}.sha256 does not match {SUMS}.")
        line = manifest.decode("ascii", "replace")
        match = LINE.fullmatch(line.rstrip("\n"))
        require(line.endswith("\n") and line.count("\n") == 1 and match and match[2] == iso,
                f"{iso}.sha256 does not describe {iso}.")
        h = hashlib.sha256()
        for part in parts:
            with (folder/part).open("rb") as stream:
                for chunk in iter(lambda: stream.read(1 << 20), b""):
                    h.update(chunk)
        require(h.hexdigest() == match[1], f"The parts of {iso} do not join to the digest in {iso}.sha256.")
    return checked


def check_joined(folder, name, expected):
    """Check a reassembled ISO against its .sha256 file, which SHA256SUMS lists."""
    manifest = name+".sha256"
    data = read_once(folder/manifest, 4096)
    require(hashlib.sha256(data).hexdigest() == expected.get(manifest), f"{manifest} does not match {SUMS}.")
    line = data.decode("ascii", "replace")
    match = LINE.fullmatch(line.rstrip("\n"))
    require(line.endswith("\n") and line.count("\n") == 1 and match and match[2] == name,
            f"{manifest} does not describe {name}.")
    require(stat.S_ISREG(os.lstat(folder/name).st_mode), f"{name} is not a regular file.")
    require(iso_manifest(folder/name) == line, f"{name} does not match {manifest}. Join the parts again.")


def quickstart(revision, sums, version, repository):
    """Markdown start blocks for the release notes. Each downloads the exact files, checks them
    against the digests printed in the notes and stops before unpacking on a mismatch."""
    data = read_once(sums, SUMS_LIMIT)
    digests = dict(entries(data, sums.name), **{SUMS: hashlib.sha256(data).hexdigest()})
    url = f"https://github.com/{repository}/releases/download/{version}"
    blocks = []
    for heading, arch, suffix, note in QUICKSTART:
        for preset in PRESETS:
            base, kit, _, _ = release_names(revision, preset, f"linux/{arch}", arch)
            file = base + suffix
            files = (kit, file, SUMS)
            require(all(name in digests for name in files), f"{sums.name} has no entry for {file}.")
            blocks += [f"### {heading}, {preset.capitalize()}", "", note, "", "```sh",
                       f"mkdir orcaos-{version}-{preset} && cd orcaos-{version}-{preset}",
                       "curl -fL " + " ".join(f"-O {url}/{name}" for name in files),
                       "printf '%s  %s\\n' \\",
                       *(f"  {digests[name]} {name} \\" for name in files[:-1]),
                       f"  {digests[SUMS]} {SUMS} | shasum -a 256 -c - &&",
                       f"  mkdir kit && tar -xzf {kit} -C kit && kit/bin/orcaos-start --download {file}",
                       "```", ""]
    return "\n".join(blocks)


if __name__ == "__main__":
    import sys
    # python3 -B -m vm.release names REVISION PRESET PLATFORM [ARCH] prints the base
    # name, installer kit, Docker archive and Docker tag, separated by spaces.
    # quickstart REVISION SHA256SUMS VERSION OWNER/REPOSITORY prints the start blocks for the notes.
    try:
        if sys.argv[1:2] == ["quickstart"] and len(sys.argv) == 6:
            print(quickstart(sys.argv[2], Path(sys.argv[3]), sys.argv[4], sys.argv[5]))
        else:
            require(sys.argv[1:2] == ["names"] and len(sys.argv) in (5, 6), USAGE)
            print(*release_names(*sys.argv[2:]))
    except ValueError as error:
        sys.exit(str(error))
