# Security policy

OrcaOS is an alpha. Only the latest release and the `main` branch get fixes.

## Report a vulnerability

Report it privately through GitHub:
[Security, Report a vulnerability](https://github.com/rolottr/orca-os/security/advisories/new).
Don't open a public issue, pull request or discussion for it.

Include:

- the OrcaOS release or commit (`orcaos --version` in the guest, or the
  12-character revision in the download's file name),
- the format (Docker/QEMU, QCOW2, bootable ISO or a source build) and the
  profile (Minimal or Developer),
- the steps that show the problem, and the error code if there is one.

Leave out private keys, tokens, sign-in or pairing codes, real project data and
private network addresses. The guest's server log
(`~/.local/state/orcaos/server.log`) has secrets and addresses removed, but
removal is best effort, so read it before you attach it.

## In scope

- The OrcaOS code in this repository: the guest tools, the starter and
  launchers, the image and installer builders, and the release tooling.
- The default settings of a guest: SSH-key-only login, the firewall, the
  loopback-only Orca Server, the optional Tailscale lock-down and the
  security-update policy.
- Release integrity: `SHA256SUMS`, its signature and the check described in
  [releasing](docs/releasing.md#check-a-release).

Problems in Ubuntu packages, Orca, the bundled coding agents or other
upstream tools belong with their own projects. Tell us too if OrcaOS
makes them worse or pins an affected version.

See [security notes](docs/security.md) for the design and its known limits.
