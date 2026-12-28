# Pinned changes and recovery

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
