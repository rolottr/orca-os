# Pinned changes and recovery

## Know when a pin has gone

The weekly *Pins downloadable* workflow in `.github/workflows/pins.yml` runs
`tools/check-pins`. It checks availability only. It asks each pinned URL
for its first byte and needs the server to report the locked size. A
missing or unknown size fails. APT archives pass from the live pool or the
dated snapshot. Cloud images and installer media pass while their
`SHA256SUMS` still lists the pinned digest and `SHA256SUMS.gpg` and the
file can be fetched. The checker does not verify the signature or any
digest. Builds do that: APT checks archives against the signed indexes, the
image build runs `gpgv` on `SHA256SUMS`, and every download is checked
against its locked SHA-256. Run it by hand with
`python3 -B tools/check-pins --arch amd64`. A failure names each missing pin.
Refresh the locks as below before the next build. Guests that are already
installed are not affected.

Every push also runs `.github/workflows/ci.yml`: unit tests, shellcheck,
`orcaos plan` for both profiles and architectures, and a check that two
exports of the same commit are byte for byte identical. Neither workflow
uses secrets or publishes anything.

## Refresh the next build

From a clean, reviewed Git checkout, run this as a regular user with Python
3.9+, Git, curl, a current clock and a local Linux Docker engine. Use the
original checkout for maintenance. The exported builder has no Git history.

```bash
bin/orcaos-refresh
```

This previews **both architectures**. It needs no sign-in, tokens or guest.
For a smaller run, choose the inputs explicitly, for example
`bin/orcaos-refresh --only apt` or
`bin/orcaos-refresh --only claude codex orca-ide uv`. Vendor-only runs
do not need Docker. Use `--help` for the supported names.

1. Read the summary, the manual pin list and the printed `locks.diff`.
   Confirm the exact base commit, the publisher evidence and the expected
   dependency and entry changes. Check for withdrawals and incompatible
   releases. Reject a proposal by leaving the checkout alone.
2. Run the exact `bin/orcaos-refresh --apply REVIEW --sha256 HASH` line from
   **your trusted preview**. Keep the printed digest independently. Anyone
   who can supply both a file and its hash can replace both. Apply is offline
   and checks the digest, clean base commit and regenerated diff. It stages
   replacements on disk and rolls back a failed replacement. It leaves the
   approved files unstaged. Inspect `git diff -- locks` and `git diff --check`
   before committing the reviewed changes locally.
3. Build from the new clean commit. Follow [qualification](docs/qualification.md)
   before adoption. Keep the previous revision, inputs and installed state
   for recovery. A refresh never runs a build or changes an installed guest.

For regular local checks, run the same preview command unattended. Use
`--out DIR` with an existing directory outside the checkout to collect
private, uniquely named reviews (default parent `$HOME`). Capture stdout
and stderr privately for the signed index dates, hashes and apply command.
Exit zero means a complete preview or no changes. On any failure, check the
log, correct the cause and retry. Overlapping refreshes on one checkout
are refused. No job is scheduled. Keep approval, commits and builds separate.
After a hard interruption during apply, inspect the working tree against
the recorded Git commit before retrying.

### What the preview verifies

- **Ubuntu** — `tools/resolve-apt` uses the digest-pinned Ubuntu base from
  `vm/runner.Dockerfile`, a fresh Docker client configuration and a read-only,
  non-root container. It passes public system CA roots on stdin and mounts
  no host files. APT verifies [Ubuntu archive signatures](https://manpages.ubuntu.com/manpages/resolute/man5/sources.list.5.html)
  over fresh Resolute, updates and security indexes for main and universe.
  Updates and security have a seven-day age limit. The solver includes
  phased updates, the full catalog and existing locked names, including
  dependencies needed by the preinstalled base. A removal, downgrade or
  same-version replacement requires separate investigation. The preview
  checks pool paths, architecture, size and SHA-256 against signed metadata.
  When packages change, it records the resolution time in
  `locks/ARCH/apt-snapshot.json`. Downloads use the live archive first and
  fall back to snapshot.ubuntu.com at that time once Ubuntu removes a
  replaced version. It also writes `locks/ARCH/apt-index.json`, the APT
  control fields of every locked package. Thin guests plan from it which
  archives a profile installs and download only those. To rebuild that index
  for an existing lock from its snapshot, run
  `tools/resolve-apt ARCH NEW-FILE --index-only locks/ARCH/apt.json`.
  The build checks downloaded package bytes. Qualify against the actual disk.
- **Vendor archives** — The preview checks stable releases within the
  pinned major. It matches exact package, platform and URL against
  [npm integrity metadata](https://github.com/npm/registry/blob/main/docs/responses/package-metadata.md)
  for Claude, Codex, OpenCode and pnpm (the current major's `latest-N` tag),
  or [GitHub release asset digests](https://docs.github.com/en/rest/releases/releases)
  for Antigravity, the Orca server, T3 and uv. The server also requires
  `orca-server-sha256sums.txt`. A changed archive must match the upstream
  digest. The tool unpacks it in temporary storage and checks the expected
  entry and applicable ELF architecture without running the contents.
  Same-version metadata drift, a downgrade, a missing digest or different
  target versions stop the preview. Unchanged archives are not downloaded.
  Registry digests do not prove build provenance or publisher signatures.
- **Manual pins** — Preserve Node and Bun signature checks, Tailscale
  distribution signatures, the coupled Blood archive, installer and sums,
  Chrome with Playwright and its module catalog, and Grok's Brotli payload.
  Verify the cloud image, installer media, firmware and runner pins separately.
  For an individual vendor proposal, copy the complete vendor record to
  a private JSON file, update it from independently verified evidence and
  run `tools/catalog-bump ARCH NAME proposal.json` for each architecture.
  This prints a diff only. Grok needs a separate decompressed entry check.
  For a pnpm change, ensure the pnpm forward-update fixture
  (`e2e/pnpm-forward.json`, used by [qualification](docs/qualification.md))
  still points to a newer compatible version before running qualification.

### Rebuild approved pins

For a pinned rebuild, skip refresh and use the exact approved commit in a
clean checkout. For a repeat refresh, start the next preview at the last
approved commit and build only after committing the reviewed locks. In
either case, use the [local build instructions](docs/distribution.md).

```bash
git rev-parse --verify HEAD &&
state=$(git status --porcelain --untracked-files=all) &&
test -z "$state" && bin/orcaos-build
```

Keep each build private and use separate state for a fresh first boot.
Record the commit and resulting image identity. A pinned rebuild still
needs the exact upstream bytes or matching verified inputs. Some runner
dependencies follow signed indexes. Stop if a pin is unavailable.

## Existing guests

Every guest now boots with Internet access. For older connected installations see [Upgrade to a new version](#upgrade-to-a-new-version). A stopped checkpoint of a connected guest also restores its credentials and network identity. Revoke stale grants before booting a clone.

Before a change, close other managed terminals and desktops, and run updates from the private SSH shell. For major changes or before an update you want a host copy of, shut down the guest and take a host backup or checkpoint (`bin/orcaos-vm detach-seed ID` after first install, then `bin/orcaos-vm snapshot ID --to previous`, or the host backup steps in [distribution](docs/distribution.md)). Keep a separate backup of projects and grants.

### Updating coding clients, Orca Server and Developer tools

Coding clients run with their own self-updaters turned off, and tool updates never run automatically. Ubuntu security updates still install automatically from the security pocket and never reboot by themselves (see [security updates](docs/daily-use.md#security-updates)).

To see which installed tools have a newer version on the release channel, run without sudo:

```bash
orcaos update check
```

`orcaos doctor` also reports available tool updates in one informational line under `tool_updates` without marking the guest unhealthy. To do so it contacts the update channel on every run, see [what leaves the VM](docs/security.md).

Before updating Orca Server, take a stopped backup. An older server may
be unable to read data written by the new version. To download, verify and
install every newer tool in one step, run

```bash
sudo orcaos update tools
```

Use `--dry-run` to preview without changing the guest, or `--json` for machine-readable output. The command fetches `orcaos-tools.json` and `SHA256SUMS` from the configured channel (and `SHA256SUMS.sig` whenever `release/allowed_signers` holds a release key; unsigned alpha releases verify `orcaos-tools.json` against `SHA256SUMS` and say so, and `--sha256 HASH` can pin an expected manifest digest). It prints what will change, takes the same writer lock as `orcaos add`, `remove`, `rollback`, `snapshot` and automatic Ubuntu security updates, downloads each newer archive over HTTPS into `/var/lib/orcaos/cache`, verifies its exact size and SHA-256, unpacks it into a new generation under `/opt/orcaos`, checks each executable's SHA-256 and ELF ABI, switches `/opt/orcaos/current`, and checks each updated tool's `--version`. When only coding clients or Developer tools change, Orca Server is not restarted and open client sessions keep running on the previous version; start a new session to use the updated tools. When Orca Server itself changes, managed terminals and desktops must be closed first so Orca Server can restart and refresh bundled Orca skills.

Only forward updates for tools already selected by this guest's profile are applied: Claude Code, Codex, Antigravity, Grok, OpenCode and Orca Server on both profiles, plus Bun, Node.js, pnpm and uv when selected. A failed download or digest mismatch leaves the working tools in place. If server activation fails and the older version cannot safely restart, restore the stopped backup. On success the active state records the overrides and recomputed lock, and `orcaos profile export` includes the effective vendor catalog. Only the current and previous verified generations are kept.

If an update is interrupted, run `sudo orcaos update tools` again or `sudo orcaos update resume`: verified archives already in `/var/lib/orcaos/cache` are reused, partial downloads in staging are cleaned up, and a pending tool update completes cleanly. To return to a compatible previous tool generation after an update or interruption, run `sudo orcaos rollback GENERATION` with the previous 32-character generation ID (stored in `/var/lib/orcaos/previous`). Rollback switches OrcaOS tool generations only and leaves Ubuntu packages and home directories untouched. A change of Orca Server requires a stopped backup unless the signed or independently digest-pinned channel manifest explicitly marks the two executables as compatible. The command prints a rollback command only when supported.

The default channel is the newest non-draft GitHub release of `rolottr/orca-os` (including prereleases while OrcaOS is in alpha) that is not [withdrawn](docs/releasing.md#withdraw-a-release) and publishes `orcaos-tools.json`. To inspect or point a guest at a private HTTPS mirror hosting `orcaos-tools.json`, `SHA256SUMS` and optional `SHA256SUMS.sig`:

```bash
orcaos update channel
sudo orcaos update channel --url https://mirror.example.com/orcaos/current/
sudo orcaos update channel --reset
```

The setting is stored in `/etc/orcaos/channel.json`. `--channel URL` also overrides the channel for a single `check` or `tools` run.

### Manual manifest route (fallback)

If you prefer not to fetch from a channel, you can still stage reviewed blobs manually: obtain an independently reviewed `resolved.json` (a regular UTF-8 JSON file of at most 1 MiB with unique keys and integer numeric fields, carrying the current lock as base) and its SHA-256, stage matching digest-named files in `/var/lib/orcaos/cache` as guest root, then run `sudo orcaos update plan --manifest resolved.json --sha256 HASH` followed by `sudo orcaos update apply --manifest resolved.json --sha256 HASH --confirm HASH`. Plan and apply each read one snapshot and verify its exact bytes against the supplied SHA-256 before parsing. Verify the publisher and digest independently. Only forward updates using the existing archive layout are eligible. For base OS, catalog or server schema changes, follow [Upgrade to a new version](#upgrade-to-a-new-version).

### Packages and recovery

Keep a persistent VM rather than replacing it to get updates. `orcaos doctor` accepts Ubuntu packages newer than their pins and lists them under `updated_packages`; a missing package or one older than its pin still fails. `orcaos add`, `orcaos remove` and `orcaos rollback` keep packages that are newer than their pins.

After a failure inspect `orcaos doctor`, `/var/lib/orcaos/journal` and `sudo dpkg --audit`. An offline preflight refreshes the private package index and simulates package changes. A tool-only resume skips APT when the profile, groups, package pins and dpkg inventory are unchanged and the dpkg audit is clean. A refusal before a new transaction leaves the active generation in place. If no change is pending, correct the cause and retry the original operation.

Resume a known, verified incomplete transaction with `sudo orcaos update resume`. A failed resume preserves the pending intent. A reversible generation may be selected with `sudo orcaos rollback GENERATION`. Restoring an interrupted T3 removal can restart its managed service; other listeners still block startup. The rescue CLI is independent of the current symlink. Neither action rewinds home or package history.

If package or data compatibility is uncertain, disconnect management and restore to a fresh VM ID with `bin/orcaos-vm restore previous --to recovered`. This clones the disk, EFI and public SSH records. The private key stays outside the checkpoint. Reconnect with `bin/orcaos-vm ssh recovered --identity "$ORCAOS_HOME/ID/identity"` using the original VM ID or the corresponding external key path. Preserve the newer disk, reconcile user data and revoke revived grants before starting the restored guest. Never run two copies sharing identity on a management network. Discard a damaged synthetic guest if initial setup failed.

## Upgrade to a new version

**From 0.0.1a or 0.0.1b to 0.0.2**, the base image and guest tools
changed. Both upgrades use export and import. The 0.0.2 kit sets
`compatibility` to `migrate` in `release/upgrade.json` and supplies the
exporter missing from both older releases. Keep a stopped backup.

### Starter-managed Docker and QCOW2 VMs

1. Close managed terminals and desktops, stop project writers, exit other
   shells to flush their history, then run `sudo poweroff`. Keep a stopped
   [backup](docs/distribution.md#back-up-and-restore-a-vm). Leave space for
   the new disk, a local uncompressed copy of your data and a staged home.
2. [Verify and unpack the new installer kit](README.md#install-the-alpha).
   Keep the original kit archive beside the new download, SHA256SUMS and
   any signature. Choose the same profile and guest architecture. Use a
   published release. The starter checks its status and both file digests
   against GitHub on each attempt. A draft, [withdrawal](docs/releasing.md#withdraw-a-release),
   missing asset or unavailable check, such as GitHub's hourly API limit,
   stops the upgrade. No guest data goes to GitHub.
3. Run the new starter, for example from inside the new kit directory
   with the downloads in its parent. Replace `<rev12>` and the file name.
   Add the original `--name NAME` for a named VM. The file selects the
   default Developer or Minimal slot otherwise.

   ```sh
   bin/orcaos-start --upgrade ../orcaos-<rev12>-amd64-minimal.qcow2
   bin/orcaos-start --profile minimal
   ```

The starter boots the original guest, checks its version over pinned SSH,
then either updates pins in place or streams an export to the host and
shuts down the guest. For export and import, after
shutdown the starter sets the old folder aside, creates a new VM in its
place, imports over the new SSH connection and shuts down again.

An export does not carry over the Docker add-on's images, containers and
volumes (`~/.local/share/docker`). Pull images again in the new VM, or
keep what you need first with `docker save` into a file in your home.

Start it with the original name or profile, without `--download`. Check
`orcaos --version`, `orcaos doctor`, projects, client logins and
`orca-ide pair devices`. An account provider can require a fresh sign-in.
If you used Tailscale, check the restored identity and explicitly run
`orcaos tailscale up` when ready. Keep the old guest stopped. The two
copies can share live credentials, grants and network identity.

### Interruption and rollback

Repeat the exact upgrade command. It identifies the stopped upgrade,
original files, replacement and any Docker volume. It keeps interrupted
exports and reuses a completed export. The private sibling folder
`~/.orcaos-SLOT.upgrading` becomes `~/.orcaos-SLOT.previous-ID` on
success. SLOT is `minimal`, `developer` or `vm-NAME`. Keep this folder
private. Its `state.tar` holds secrets in clear text. The old VM is in
`fallback/.orcaos-SLOT` with its SSH keys and original disk or Docker
volume receipt. Docker keeps the exact original volume name, including any
`.retry-N` suffix from a restore. A named replacement uses
`orcaos-vm-NAME.upgrade-<rev12>` for its Docker name. Keep using `--name NAME`
with the starter. `--keep-containers` retains containers from both boots.
Rename retained containers before retrying or restarting.

To revert a migration, stop the replacement, save any later work separately,
move its whole VM folder to a new unused path, then move the fallback
folder back to the **exact original path**. QCOW2 backing paths and Docker
ownership labels depend on that path. If abandoning an unfinished upgrade,
also move the remaining `.upgrading` folder aside. Use the original kit to
start the old VM. Never boot both copies together. Retain the old storage,
archive and Docker keeper until you have verified the move. For in-place
changes, recover from the stopped backup if necessary.

### Moving a guest by hand

Use private SSH sessions on trusted guests. With applications closed,
run `sudo orcaos export /var/tmp/work.tar` in the old guest. On 0.0.1a or
0.0.1b, copy `orcaos/migration.py` from the checked new kit over SSH first
and run `sudo python3 -I migration.py /var/tmp/work.tar` instead. Shut
down the old VM before using the restored accounts. Transfer the archive
privately to a newly set-up guest and run `sudo orcaos import /var/tmp/work.tar`.
Keep the same operator name, UID, GID, preset and architecture.

The 0600 archive carries the operator home, projects, history, client
settings, Orca Server data and pairing state, optional module and language
choices, and installed Tailscale state. It skips rebuildable caches, runtime
sockets, the managed Blood toolchain and system tools. Files outside those
trees need their own backup. SHA-256 checksums detect damage. Import only
your own trusted archive. Its contents can run code as the operator.
Import stages files privately, rejects downgrades and incompatible guests,
installs modules with the destination pins and sets the previous directories
aside at the printed paths. It preserves numeric ownership, modes and
symlinks. The destination keeps its own SSH enrollment and machine ID.
A starter-created replacement gets the new host keypair's public key through
QEMU firmware. For a direct [hypervisor import](docs/hypervisors.md) without
a launcher key, supply the operator's public key on the local seed drive
before the first boot. The archive cannot replace either enrollment.

### Release policy

The new kit's `release/upgrade.json` defaults to `"compatibility": "migrate"`.
For a release changing only tool pins and Ubuntu locks, set compatibility
to `in-place` and list the exact eligible full source commits under `from`.
Only include versions that already support `orcaos update release`.
Review base, server schema, catalog and rescue code compatibility before
doing so. Other revisions use migration. The starter reads the new policy
and pins only from the verified new kit archive. The guest checks base
and catalog hashes, then applies the new locks through the ordinary update
transaction. An interrupted transaction keeps its proposed locks for
`sudo orcaos update resume`. The original rescue payload stays intact.
