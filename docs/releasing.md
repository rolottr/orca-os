# Releasing OrcaOS

This guide is for the maintainer who publishes a release. Users only need
[check a release](#check-a-release).

The version being prepared is in [release/VERSION](../release/VERSION). The
README and the distribution guide link to that release, and a test fails
if any link, `--branch` or download label names another version.

## Release 0.0.1b is unsigned

0.0.1b is published with checksums only, like 0.0.1a: `SHA256SUMS` and no
`SHA256SUMS.sig`. [release/allowed_signers](../release/allowed_signers) has
no key, so the starter and `tools/verify-release` check files against
`SHA256SUMS` and say that the release is unsigned. The release notes must
say so too and include the contents of `SHA256SUMS`, so users can compare
their copy with the release page.

## Release signatures (optional, for a later release)

A release can carry `SHA256SUMS.sig`, an OpenSSH signature of
`SHA256SUMS` in the `orcaos-release` namespace. The public key is committed
in [release/allowed_signers](../release/allowed_signers), so a signature
ties the release files to this repository's history. Checking needs only
OpenSSH 8.2 or later. No GitHub account, token or extra tool is involved.
Once a key is committed, every later release must be signed: kits with the
key refuse a release without a valid signature.

### Create the release key once

On a trusted machine, never in CI:

```sh
ssh-keygen -t ed25519 -C orcaos-release -f ~/.ssh/orcaos-release
```

Use a passphrase and keep an offline backup of the private key. Add one line
to `release/allowed_signers` and commit it through a reviewed change before
the release commit is frozen:

```text
orcaos-release namespaces="orcaos-release" ssh-ed25519 AAAA... orcaos-release
```

Publish the key fingerprint (`ssh-keygen -lf ~/.ssh/orcaos-release.pub`) in
the release notes as well, so users can compare it with the one the check
prints. To replace the key, add the new line, sign the next release with
it, then remove the old line in a later commit. Old releases stay verifiable
from the commit or tag they were published with.

### Sign a release

After `tools/release-files` has prepared the staging folder (checklist step 7), run
from a checkout of the release commit:

```sh
tools/release-sign RELEASE_FOLDER --key ~/.ssh/orcaos-release
```

The tool requires the existing `SHA256SUMS` to list every file exactly,
refuses a key that is not in `release/allowed_signers`, writes
`SHA256SUMS.sig` and checks it. It uploads nothing.

## Check a release

An unsigned release such as 0.0.1b has no `SHA256SUMS.sig`. Check its files
with `tools/verify-release FOLDER` from the kit, or with `shasum -a 256 -c`,
against `SHA256SUMS` from the release page, and compare that file with the
checksums in the release notes.

For a signed release, users check the signature with the key from the
repository at the release tag, not from the downloaded kit:

```sh
curl -fsSLO https://raw.githubusercontent.com/rolottr/orca-os/TAG/release/allowed_signers
ssh-keygen -Y verify -f allowed_signers -I orcaos-release -n orcaos-release \
  -s SHA256SUMS.sig < SHA256SUMS
```

The command prints `Good "orcaos-release" signature` and the key
fingerprint. Then check the files as usual with `shasum -a 256 -c`. From a
checkout or unpacked kit, `tools/verify-release FOLDER --allowed allowed_signers`
does both and skips files you did not download. It fails when a listed file
is a link or when a file named like a release file (`orcaos-*`) is not listed.
A whole ISO joined from its parts is the one exception: it is checked
against its listed `NAME.iso.sha256` file instead.

`bin/orcaos-start --download` and `tools/verify-release` follow
`release/allowed_signers` in the kit:

- **No key there** (an unsigned release). They check files against
  `SHA256SUMS` only and say that the release is unsigned. Checksums show
  that files are intact, not who published them, so take `SHA256SUMS` from
  the official release page.
- **A key there.** `SHA256SUMS.sig` must be present and valid. A missing,
  stripped or failing signature stops them.

Both read `SHA256SUMS` once and use the same bytes for the signature check
and for the file list. The starter copies a Docker archive into the VM's
private folder while hashing it, loads that copy and checks that the loaded
image is the one the archive contains.

For releases built by `.github/workflows/release.yml`, GitHub also stores a
build provenance attestation for every staged file (including `SHA256SUMS`).
Users with the GitHub CLI can verify that a downloaded file came from this
repository's release workflow:

```sh
gh attestation verify FILE --repo rolottr/orca-os
```

Attestations tie a file to the GitHub Actions build and commit, without
requiring a maintainer SSH key. In OrcaOS's own sense the release stays
unsigned (no `SHA256SUMS.sig` and no key in `release/allowed_signers`)
unless the maintainer commits a release key.

## Build a release in GitHub Actions

`.github/workflows/release.yml` is the normal way to build a release. The
manual [Release checklist](#release-checklist) below stays as the fallback.

The workflow is started only by hand (`workflow_dispatch`) with the version
as input, never on a pull request or a tag push. It needs no secrets beyond
the workflow token: every build and verification job runs with
`contents: read`, and only the final `draft-release` job requests
`contents: write`, `id-token: write` and `attestations: write`.

1. **Finish and freeze the release commit** on `main` (step 1 of the
   checklist below: update [release/VERSION](../release/VERSION) and the
   release links, and verify `python3 -B -m unittest tests.test_release_docs`).
2. **Start the Release workflow** on that frozen commit, passing the exact
   version from `release/VERSION` (via the GitHub Actions UI or
   `gh workflow run release.yml --ref main -f version=VERSION`).
3. **What the workflow runs:**
   - **Prepare and export:** validates the version input against
     `release/VERSION`, checks a clean tree and `tests.test_release_docs`,
     exports the installer kit twice and compares the bytes, and runs the
     unit tests and `bin/orcaos plan` inside the extracted kit.
   - **Pins:** runs `tools/check-pins` for the frozen commit, including the
     dated snapshot and pinned packages in [vm/runner.Dockerfile](../vm/runner.Dockerfile).
   - **Native builds and original checks:** builds Developer and Minimal in
     separate jobs so each job stays within runner disk and time limits
     (`ubuntu-24.04` for the QCOW2, ISO and amd64 Docker archive;
     `ubuntu-24.04-arm` for the native `runner-arm64` Docker archive), and
     runs the QCOW2, ISO and Docker archive checks from step 6 on every
     original.
   - **Staging:** generates `orcaos-tools.json` with the frozen kit's
     `tools/update-manifest`, checks all ten originals against
     `vm.release.published()`, runs `tools/release-files`,
     `tools/verify-release --strict`, `sha256sum -c SHA256SUMS` and ISO
     part reassembly against the original ISOs, and uploads the staging
     folder as a workflow artifact.
   - **Boot smoke check:** uses `/dev/kvm` on `ubuntu-24.04` to boot a copy
     of the staged Minimal QCOW2 once with `bin/orcaos-start --download`,
     waits for `ORCAOS READY` within a hard time limit, and powers off
     cleanly.
   - **Draft prerelease and provenance:** verifies that neither the tag nor
     a release for it already exists, rechecks the staging folder with
     `tools/verify-release --strict`, generates GitHub build provenance
     attestations with `actions/attest-build-provenance`, and creates a
     **draft** prerelease targeting the frozen commit with all staged files
     and `SHA256SUMS`. It never moves or deletes a tag and never publishes
     on its own.
4. **Review and publish by hand.** Inspect the workflow run and the draft
   prerelease, run any further boot gates you intend to claim (and sign
   `SHA256SUMS` offline if a key is committed in `release/allowed_signers`),
   update the draft release notes so they state plainly what was and was
   not run, then publish the draft release on GitHub. Publishing creates
   the tag at the frozen commit. Finish with step 13 below.

### Orca Server rollback compatibility

By default, users need a stopped backup to undo an Orca Server upgrade.
Only after verifying that the older server can read state written by the
new one, add an optional `server_rollback` object to `release/upgrade.json`.
Map the new server's `executable` SHA-256 to a list of compatible previous
executable SHA-256 values for that architecture. `tools/update-manifest`
includes this map in `orcaos-tools.json`. Guests require a verified signature
or an independently pinned manifest digest to use the exception.

## Release checklist

Use this manual checklist as the fallback when you are not building through
`.github/workflows/release.yml` above. Everything a release publishes is
built from one commit. Make every change
first, freeze that commit, then build. A change after the build, even to the
README, changes the revision in every file name and the kit, so it means
starting again from step 1. A failed gate in step 6 or later means the same:
fix it on `main`, then start again from step 1.

1. **Finish the release commit.** On `main`, through a reviewed change:
   - Include every fix meant for the release. Nothing is added after step 2.
   - Set [release/VERSION](../release/VERSION) to the new version and update
     the README and [distribution guide](distribution.md) links, the
     `--branch` in the README build commands and the "Download OrcaOS"
     label to it. Label notes and measurements about earlier releases with
     their version. `python3 -B -m unittest tests.test_release_docs` checks
     the links.
   - Decide on signing. For 0.0.1b, leave `release/allowed_signers` without
     a key. For a signed release, commit the key now (see above).
2. **Freeze.** The tip of `main` after step 1 is the release commit. Note
   its full hash as `REV`. Start from a clean checkout of it: `git status`
   shows nothing.
3. **CI and inputs.** All jobs in `.github/workflows/ci.yml` pass on that
   commit, including the unit tests inside the extracted kit. Recheck the
   independent archive bytes and modes the
   [qualification guide](qualification.md) describes. Then, from the
   frozen checkout, run `python3 -B tools/check-pins --arch amd64` and
   `python3 -B tools/check-pins --arch arm64`. The pin tool checks
   availability only, so run it now for the frozen inputs; an earlier
   weekly run proves nothing about this commit. For APT packages, vendor
   files and Tailscale it checks that the URL (for APT, the live pool or
   the dated snapshot) reports the locked size. For the cloud images and
   installer media it checks that the `SHA256SUMS` next to them still lists
   the pinned name and digest, and that `SHA256SUMS.gpg` and the file can
   be fetched; it does not verify that signature or download the whole
   file. It authenticates nothing. The build does: APT checks packages
   against Ubuntu's signed indexes, the cloud image is checked with `gpgv`,
   and every downloaded file must match its locked SHA-256, so a build that
   finishes used authenticated inputs.
4. **Export twice.** Run `tools/export` twice into private folders and
   compare the bytes. The CI export job does the same. The export is the
   installer kit, `orcaos-<rev12>-amd64.builder.tar.gz`, and its `REVISION`
   file must be `REV`.
5. **Build every format for both profiles.** Work from the extracted kit
   in a private lab folder as the [distribution guide](distribution.md)
   describes, once with `preset=developer` and once with `preset=minimal`.
   `python3 -B -m vm.release names REV PRESET PLATFORM` prints each file
   name and Docker tag. Run only these blocks of the guide:
   - "Acquire dependencies and build offline": the tool image, `fetch
     download`, the `iso` and `disk` lines and `qemu-img check`. Skip the
     ISO-only variant, which writes its own `SHA256SUMS`, and
     personalization.
   - "Package and start Docker": the `cp`, `names`, `docker build` and
     `docker save` lines, once per preset on each platform. Skip the
     `artifacts` and `SHA256SUMS` lines and `docker load`: a stray
     `SHA256SUMS` makes `tools/release-files` refuse the folder. The `cp`
     lines fill the one `$lab/context` folder with that preset's disk, so
     with that folder run these builds one after another. To run them in
     parallel, give each build its own context folder, as the snippet
     below does.
   - Skip "Optional private cache" (the cache ISO) and the USB image of
     "Boot the installer": neither is published.

   Build `.runner-arm64.docker.tar.gz` on a native `linux/arm64` engine.
   Build `.docker.tar.gz` on a native `linux/amd64` engine if you have
   one. On an arm64 engine, such as Docker Desktop on Apple silicon, it may
   be built under emulation instead, with the platform set by hand rather
   than read from `docker version`. The snippet fills its own context
   folder for the preset, so it does not depend on an earlier `cp`:

   ```bash
   platform=linux/amd64
   names=$(python3 -B -m vm.release names "$rev" "$preset" "$platform")
   read -r name _ archive tag <<< "$names"
   context="$lab/context-$preset-amd64"
   mkdir "$context"
   cp vm/launch.py vm/keys.py vm/diskcheck.py "$context/"
   cp "$lab/out/$name.qcow2" "$context/base.qcow2"
   cat vm/runner.Dockerfile vm/runtime.Dockerfile | \
     docker build --provenance=false --platform "$platform" -t "$tag" -f - "$context"
   docker save "$tag" | gzip -n > "$lab/out/$archive"
   ```

   An archive built this way must then pass the required boot in step 10
   on a native `linux/amd64` engine before the release is tagged. This is
   only about building: users never run the x86-64 container under
   emulation.

   Generate the guest tool-update manifest from the frozen commit's pins with
   `tools/update-manifest "$lab/out/orcaos-tools.json"` (check it with
   `tools/update-manifest --verify "$lab/out/orcaos-tools.json"`).

   A complete release has these ten files and no others:
   - one kit, `orcaos-<rev12>-amd64.builder.tar.gz`;
   - one tool update manifest, `orcaos-tools.json`;
   - for each of the bases `orcaos-<rev12>-amd64` (Developer) and
     `orcaos-<rev12>-amd64-minimal` (Minimal): `.qcow2`, `.iso`,
     `.docker.tar.gz` and `.runner-arm64.docker.tar.gz`.

   Copy those ten files, and nothing else, into a private originals
   folder. Keep personal profiles, the private cache, receipts, keys and
   lab state out of it. The originals are never changed after this step.

   **Adding ARM64 files.** To include native ARM64 builds in a release,
   repeat the disk, ISO and `linux/arm64` Docker packaging steps with
   `--arch arm64` (using `python3 -B -m vm.release names "$rev" "$preset"
   linux/arm64 arm64` and `--build-arg ORCAOS_ARCH=arm64` on `docker build`).
   That adds six files alongside the same installer kit, for 15 originals
   in all: for each of `orcaos-<rev12>-arm64` (Developer) and
   `orcaos-<rev12>-arm64-minimal` (Minimal), `.qcow2`, `.iso` and
   `.docker.tar.gz` (tag `orcaos:<rev12>-arm64[-minimal]`, platform
   `linux/arm64`, snapshot mark `orcaos-size-developer-16384-arm64` or
   `orcaos-size-minimal-8192-arm64`). Pass `--arch amd64 --arch arm64`
   (or `--arch arm64` for an ARM64-only test release) to both
   `tools/release-files` in step 7 and `tools/verify-release --strict` in
   steps 9 and 11. On ARM64 Linux, the `arm64` QCOW2 and Docker image use
   KVM when `/dev/kvm` is usable; on macOS Docker Desktop there is no
   `/dev/kvm` in the Linux engine VM, so Docker/QEMU uses TCG software
   emulation there.
6. **Check the originals.** For each file, check the facts below. The
   QCOW2 and ISO commands run in the tool image the distribution guide
   builds in step 5, with the originals folder from step 5 mounted
   read-only. Set `name`, `archive` and `tag` for each preset with
   `vm.release names` as in step 5:

   ```bash
   tool=$(cat "$lab/tool.id")         # the tool image from step 5
   originals=/path/to/originals       # the originals folder from step 5
   check=(docker run --rm -i --network none --pull=never --cap-drop ALL --security-opt no-new-privileges
          --user "$(id -u):$(id -g)" -v "$originals:/out:ro" "$tool")
   ```

   - QCOW2: `"${check[@]}" qemu-img check -f qcow2 /out/$name.qcow2` reports
     no errors, and `"${check[@]}" qemu-img snapshot -l /out/$name.qcow2` lists
     exactly one snapshot, `orcaos-size-developer-16384` for Developer or
     `orcaos-size-minimal-8192` for Minimal. The disk records `REV` and
     its preset and is a clean snapshot: an empty machine ID, no SSH host
     keys, no `instance.json` and no home folder.

     ```bash
     "${check[@]}" sh -s "$name" <<'EOF'
     set -eu
     cd /tmp
     qemu-img dd -f qcow2 -O raw bs=1M count=4096 if="/out/$1.qcow2" of=head.raw
     off=$(python3 -c 'import struct
     e = open("head.raw", "rb").read(1152)[1024:]
     assert e[56:].decode("utf-16le").rstrip("\0") == "cloudimg-rootfs"
     print(struct.unpack_from("<Q", e, 32)[0]*512)')
     img="head.raw?offset=$off"
     debugfs -R "cat /etc/orcaos/distribution.json" "$img" 2>/dev/null | python3 -c 'import json, sys
     d = json.load(sys.stdin); print("commit", d["commit"], "preset", d["profile"]["preset"])'
     debugfs -R "stat /etc/machine-id" "$img" 2>/dev/null | grep -m1 -o "Size: [0-9]*"
     debugfs -R "ls /etc/ssh" "$img" 2>/dev/null | grep -c ssh_host_ || true
     debugfs -R "ls /etc/orcaos" "$img" 2>/dev/null | grep -c instance.json || true
     debugfs -R "ls -l /home" "$img" 2>/dev/null
     rm head.raw
     EOF
     ```

     Expect `commit REV preset PRESET`, `Size: 0`, two zero counts and a
     `/home` with only `.` and `..`.
   - ISO: the installer media records `REV` and the profile file
     unchanged.

     ```bash
     "${check[@]}" sh -c 'xorriso -osirrox on -indev "/out/$1.iso" -extract /orcaos/intent.json \
       /tmp/intent.json >/dev/null 2>&1 && cat /tmp/intent.json' - "$name"
     ```

     Expect `"commit": "REV"` and a `profile` equal to
     `profiles/PRESET.json`.
   - Docker archive: read its tag and platform from the archive itself, on
     the host, and check that its `/opt/base.qcow2` is the checked QCOW2
     original:

     ```bash
     python3 -I - "$originals/$archive" "$originals/$name.qcow2" <<'EOF'
     import hashlib, json, sys, tarfile
     archive, disk = sys.argv[1:]
     def sha(f):
         h = hashlib.sha256()
         for b in iter(lambda: f.read(1 << 20), b""):
             h.update(b)
         return h.hexdigest()
     with tarfile.open(archive) as t:
         manifest, = json.load(t.extractfile("manifest.json"))
         config = json.load(t.extractfile(manifest["Config"]))
         print("tag", *manifest["RepoTags"], "platform", config["os"]+"/"+config["architecture"])
         with tarfile.open(fileobj=t.extractfile(manifest["Layers"][-1]), mode="r|*") as layer:
             for m in layer:
                 if m.name == "opt/base.qcow2":
                     print("base matches", sha(layer.extractfile(m)) == sha(open(disk, "rb")))
     EOF
     ```

     Expect the tag `vm.release names` prints, `linux/amd64` for
     `.docker.tar.gz` and `linux/arm64` for `.runner-arm64.docker.tar.gz`,
     and `base matches True`. Do not compare `docker image inspect` sizes:
     Docker Desktop reports the compressed size for an image of another
     platform and the unpacked size for a native one.
7. **Prepare the upload folder.** Copy the ten originals into a new,
   empty private staging folder. `tools/release-files` splits each ISO in
   the staging folder and removes the whole ISO there, so the originals
   stay in their own folder. Run `tools/release-files STAGING`. It refuses
   missing files, files of another revision and the private cache. For each
   ISO it writes `NAME.iso.sha256` with the whole-ISO digest, splits the ISO
   into 1 GiB `NAME.iso.part-*` files and checks that they join to the
   same digest. Then it writes `SHA256SUMS` for every file and checks the
   folder as step 9 does. The staging folder is the upload folder.
8. **Sign, only for a signed release.** Not for 0.0.1b. Run
   `tools/release-sign STAGING --key ~/.ssh/orcaos-release`.
9. **Check the upload folder.** From a separate clean clone of the release
   commit or a fresh extract of the kit (either works), run

   ```sh
   tools/verify-release --strict STAGING
   ```

   This maintainer check takes the revision from the clone or kit (or
   `--revision REV`). It fails unless `SHA256SUMS` lists exactly the
   files of that revision, which are the kit, `orcaos-tools.json`, both disks, the four Docker
   archives, each ISO's `.sha256` and its parts from `part-aa` on in order;
   every listed file is present and matches, so none is skipped; the parts
   of each ISO join to its `.sha256` digest; and the folder holds nothing
   else: no joined ISO, hidden file or notes, and `SHA256SUMS.sig` only for
   a signed release. It ends with `COMPLETE` and, for 0.0.1b, `UNSIGNED`.
   Without `--strict` the tool is the permissive check for users, which
   skips files they did not download.

   Also run `shasum -a 256 -c SHA256SUMS` inside the staging folder and
   keep a copy of `SHA256SUMS` outside it. Then, in a separate folder,
   never in the staging folder, join each ISO from the staged parts under
   its exact name as the [download instructions](distribution.md#start-a-download)
   show, check it with `shasum -a 256 -c` against its `.sha256` file and
   compare it with the original from step 5. These joined ISOs are the
   ones the gates boot.
10. **Boot gates.** Boot copies of the files from the upload folder, each
    copied as a user downloads it into its own folder with `SHA256SUMS`,
    with a fresh extract of the kit. Never start a VM from a file inside
    the upload folder. Write down the result of each check for the release
    notes.

    **Required before tagging.** For 0.0.1b these checks, and only these,
    must pass, together with the checks of the originals (step 6), the
    checksums and the strict folder check (step 9), the ISO reassembly
    (step 9) and the recheck just before upload. A check passes only
    for what it names; write down anything narrower that was run instead,
    and do not count it as this check.
    1. **The six amd64 downloads.** Boot each of these once on a
       `linux/amd64` host with KVM, for Developer and for Minimal:
       - the QCOW2 disk, with `bin/orcaos-start --download`;
       - the amd64 Docker archive (`.docker.tar.gz`), with
         `bin/orcaos-start --download` on the host's native `linux/amd64`
         Docker engine;
       - the ISO joined in step 9, installed onto a new blank virtual disk
         and then booted from that disk alone, with the installer media
         detached. Pass `--size minimal` to `vm.installer` for Minimal.
    2. **One planned reboot.** In each of the six guests, after the checks
       below, run `sudo reboot` once from inside the guest, reconnect, and
       repeat the identity and data checks. For the QCOW2 disk and the
       Docker archive, reconnect with the same start command. For the
       installed ISO, leave the `vm.installer` console running (it keeps the
       VM's state folder locked across the reboot, so a second launch is
       refused) and reconnect with the
       [private SSH](distribution.md#private-ssh-access) command for that
       state folder.
    3. **The checks one boot allows.** In each of the six guests:
       - it becomes ready unattended: `ORCAOS READY` appears without any
         answer on the console;
       - it has the right size: Minimal 2 vCPUs and 8 GiB, Developer
         4 vCPUs and 16 GiB (`nproc`, `free -g`);
       - SSH stays closed (socket inactive, port refusing) until
         `/etc/orcaos/setup-complete` exists, and then accepts only the
         operator key: a password and a wrong key are refused;
       - `sudo -k`, then `sudo -n id -u` prints 0;
       - `orcaos doctor --json` is healthy, including automatic security
         updates;
       - DNS, HTTPS and time work from the shell:
         `curl -fsS https://registry.npmjs.org/-/ping` succeeds and
         `timedatectl` shows a synchronized clock. On Developer `npm ping`
         succeeds too; Minimal ships no npm;
       - all five CLIs and the bundled skills are present;
       - a synthetic project keeps its bytes, and the SSH identity, host
         key and guest UUID stay the same, across the reboot;
       - the guest stops cleanly with `sudo poweroff` (the starter exits 0
         and no QEMU process is left), or is left running on purpose;
       - Docker publishes no port: `docker port orcaos-<uuid>` prints
         nothing.

    **Additional qualification, when time allows.** Nothing here is
    required for 0.0.1b. The release notes claim only what was run and
    passed, and name what was not run:
    - the two `.runner-arm64.docker.tar.gz` archives, on a `linux/arm64`
      engine with at least 11 GiB (Minimal) or 19 GiB (Developer) of engine
      memory, where the runner emulates the amd64 guest; an amd64 KVM host
      cannot qualify them;
    - the private-cache route, preinstalled activation and the thin disk;
    - the NoCloud seeds, on each guest architecture they support;
    - interruption and retry sequences: a forced failed setup retried
      through the menu, every fault at every interruption point on both
      profiles (enrollment, download, activation and the last SSH step,
      slow DHCP, network loss, DNS failure, a damaged cache, `r` retry, `p`
      power off, a partial menu answer followed by Ctrl-D, a disk with an
      existing `/home/<user>`), and an interrupted first `--download` start
      and restore repeated with the same command, which sets the leftovers
      aside;
    - live package changes: `sudo orcaos add` and `remove` of a module that
      changes packages on a real patched guest, an interrupted add finished
      with `sudo orcaos update resume`, and a rollback;
    - a real security update, with a non-security candidate also
      available and one that asks for a restart, the timers and drop-ins,
      and `sudo orcaos security-update` with a failed index refresh;
    - Tailscale: a real first login and a cancelled one, `down` and
      `logout` cancelling a pending login, a ten-minute login timeout,
      a locked preference changed by hand and reported by `orcaos doctor`
      after reboot until a successful `up`, refusals in tmux, screen and zellij, and
      the network settings it must not change;
    - repeated shutdown modes: QMP, `docker stop`, Ctrl+C once and twice, a
      closed terminal, and SIGKILL of the starter, of the Docker client and
      of the launcher, each with a clean restart;
    - backup and restore of real sparse QCOW2 overlays and real Docker
      volumes; a Docker restore uses the VM's own volume name, also with
      `--name`, so it runs on another engine or after the original is gone;
    - starting an existing 0.0.1a VM with the new kit;
    - the two-cycle online campaign,
      `vm/linux-run "$TOOL" "$LAB/images" "$LAB/results" amd64 internet`;
    - the full Q1 to Q8 matrix of the [qualification guide](qualification.md)
      on both architectures, with the CPU refusals and Q7's cases;
    - every installer transport and layout combination: optical and USB,
      thin and layered media, under KVM and TCG;
    - lab CPU variants and Secure Boot;
    - both timers raced against add, remove, update, checkpoint, rollback
      and `sudo orcaos security-update` in both lock orders, with the
      30-minute wait;
    - prune and reload on an isolated test engine, including an older
      download with a newer kit, a concurrent restore, a full destination
      and a FIFO or link planted at the server log path;
    - Tailscale legacy migration, a start already in progress, stale
      preferences and a CLI timeout.
11. **Recheck before upload.** Just before uploading, run
    `tools/verify-release --strict STAGING` again and compare `SHA256SUMS`
    with the copy kept in step 9: the folder must be unchanged since the
    gates ran.
12. **Tag and publish.** Only after every required check in step 10 and
    every check in steps 6, 9 and 11 passed: tag the
    release commit with the version from `release/VERSION` and push the
    tag. Create the GitHub release for that tag and upload every file from
    the staging folder, including `SHA256SUMS` (and `SHA256SUMS.sig` for a
    signed release). Upload no private cache, no joined ISO, and for
    0.0.1b no signature. In the notes, say whether the release is signed,
    paste the contents of `SHA256SUMS`, list the Docker tags, list the
    additional qualification items that were run and passed, and name
    explicitly what was not run: at least the two runner-arm64 Docker
    archives that were not booted and the backup and restore checks, if
    they were not run, and every other item of the additional list that
    was not run. For a signed release, paste the key fingerprint as well.
13. **Check the published release.** Download the kit, `SHA256SUMS` and one
    format from the release page into an empty folder and follow the
    README's install commands. Compare the published checksums and Docker
    tags with the ones from step 9.

## GitHub settings (optional later steps)

These are repository settings. Nothing in this repository changes them, and
no step above depends on them. They add protection when the owner turns
them on.

1. **Immutable releases.** Settings, General, Releases: enable release
   immutability. Published assets and their tag can then not be replaced
   or moved, and GitHub adds a release attestation users can check with
   `gh release verify TAG` and `gh release verify-asset TAG FILE`. With it
   on, check every file before publishing: the release cannot be changed
   afterwards.
2. **Protect release tags.** Settings, Rules, Rulesets: add a tag ruleset
   for release tags such as `0.*` that blocks deletion, updates and force
   pushes.
3. **Protect main.** Add a branch ruleset for `main` that requires a pull
   request and the CI checks from `.github/workflows/ci.yml` (unit tests,
   shellcheck, plans and the reproducible export) to pass.
4. **Read-only workflow token.** Settings, Actions, General, Workflow
   permissions: choose "Read repository contents and packages permissions"
   and leave "Allow GitHub Actions to create and approve pull requests" off.
   The workflows in this repository already ask only for `contents: read`.
5. **Private vulnerability reporting.** Settings, Security: enable private
   vulnerability reporting so reports described in [SECURITY.md](../SECURITY.md)
   reach the maintainer privately.
6. **Build provenance.** `.github/workflows/release.yml` runs
   `actions/attest-build-provenance` (pinned by commit SHA) in its final
   `draft-release` job only, with `id-token: write` and
   `attestations: write`, to attest every staged release file. Users check
   a file with `gh attestation verify FILE --repo rolottr/orca-os`. The
   workflow creates a draft prerelease only and never publishes on its own;
   the release stays unsigned in OrcaOS's own sense unless a key is
   committed in `release/allowed_signers`.
