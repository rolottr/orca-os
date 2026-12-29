# Pinned changes and recovery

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
  For a pnpm change, ensure the Q4 forward-update fixture still points to a
  newer compatible version before running qualification.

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

Every guest now boots with Internet access. Old offline profiles and saved VM configurations require fresh provisioning. Export trusted projects separately and recreate the profile with `bin/orcaos install`. Keep the old disk offline. A stopped checkpoint of a connected guest also restores its credentials and network identity. Revoke stale grants before booting a clone.

Before a change, close other sessions. Shut down the guest from its private SSH shell. After first install use `bin/orcaos-vm detach-seed ID`. Make a stopped checkpoint with `bin/orcaos-vm snapshot ID --to previous`. Keep a separate backup of projects and grants.

For reversible client changes obtain an independently reviewed resolved.json and SHA-256. Stage matching digest-named immutable blobs in /var/lib/orcaos/cache as guest root. Use `sudo orcaos update plan --manifest resolved.json --sha256 HASH` then `sudo orcaos update apply --manifest resolved.json --sha256 HASH --confirm HASH`. The reviewed hash is a trust input. A hash copied from an untrusted package cannot authenticate it. Only forward updates using the existing archive layout are eligible. Server schema, catalog and base OS changes require fresh provisioning. The guest disables periodic APT jobs to avoid unreviewed changes. Check for security updates separately, review their impact on pinned packages and replace outdated images.

Use a regular UTF-8 JSON file of at most 1 MiB with unique keys and integer numeric fields. Plan and apply each read one snapshot, verify its exact bytes against the supplied SHA-256 and parse those same bytes. Even a whitespace change between commands requires a new digest. Independently verify the publisher and withdrawal status before approving an update. The CLI does not authenticate a signature.

The update proposal carries the current lock as its base and the requested vendor entries. On success the active receipt stores the reviewed overrides and a recomputed lock. Profile export includes the effective vendor catalog. Subsequent changes keep those pins. Only the current and previous verified generation are kept. Close all managed terminals and desktops from inside them, then run changes from the private SSH shell.

After a failure inspect `orcaos doctor`, /var/lib/orcaos/journal and `sudo dpkg --audit`. An offline preflight refreshes the private package index and simulates the change. A refusal before a new transaction leaves the active generation in place. If no change is pending, correct the cause and retry the original operation.

Resume a known, verified incomplete transaction with `sudo orcaos update resume`. A failed resume preserves the pending intent. A reversible generation may be selected with `sudo orcaos rollback GENERATION`. Restoring an interrupted T3 removal can restart its managed service. Other listeners still block startup. The rescue CLI is independent of the current symlink. Neither action rewinds home or package history.

If package or data compatibility is uncertain, disconnect management and restore to a fresh VM ID with `bin/orcaos-vm restore previous --to recovered`. This clones the disk, EFI and public SSH records. The private key stays outside the checkpoint. Reconnect with `bin/orcaos-vm ssh recovered --identity "$ORCAOS_HOME/ID/identity"` using the original VM ID or the corresponding external key path. Preserve the newer disk, reconcile user data and revoke revived grants before starting the restored guest. Never run two copies sharing identity on a management network. Discard a damaged synthetic guest if initial setup failed.

## Moving an older installation

Keep the original checkout, exact base image, overlay or named volume, EFI
and receipts together. Never point a new build at the old storage or reuse
a cache across lock changes. On a separate host or in a distinct private
state directory, provision a fresh VM with the matching architecture,
profile, tool versions and a new per-install public key. Verify key-only
access, guest health and a seedless restart with disposable data first.

Before any cutover, stop writers and take a verified, restorable backup.
Use an application-supported export of projects, configuration and
persistent data. Validate schema compatibility on a copy, restore into
the new guest and compare records and service health. Keep old system
files, identities and credentials out of the import. Reauthorize only
the required services. Run a single writer after cutover and keep the
old VM stopped for rollback. Reconcile any subsequent writes before
switching back.
