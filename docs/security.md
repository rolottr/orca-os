# Trust and recovery

OrcaOS is a private VM experiment. The authenticated guest account, its agents and anyone controlling an active terminal can become guest root with passwordless sudo. Treat the hypervisor, Docker engine, state directory and interactive installer as trusted. Use a separate VM for each trust domain. Do not mount host projects, agent sockets, credentials, devices or management endpoints. Keep the scratch directory private and outside Git. Only disposable virtual disks are supported.

All profiles require a NAT uplink. Apple Virtualization uses NAT and QEMU uses its user network. Docker adds a bridge outside QEMU. The default starter publishes no ports or directory shares. NAT does not isolate a guest from services it can reach on the host, container network, LAN or Internet. Assume agents can send any guest data off the VM. Keep sensitive services inaccessible from the guest network and use a separate environment for untrusted projects.

The private `bin/orcaos-build` image contains vendor tools and a package cache.
A disposable QEMU appliance has no network adapter, host devices or operator key.
It installs into an unbooted target, with temporary machine identity and SSH
files isolated from the final disk. The target receives no operator account,
SSH host keys, instance receipt, sign-in or running services. Its first boot
requires Internet connectivity for health checks. Keep the entire build
directory and Docker storage private. Verify a transferred receipt against
an independently trusted digest before using either artifact.

For thin source-built images without a supplied cache, QCOW2 and Docker guests contact Ubuntu and vendor sites over HTTPS on first boot. Developer downloads all files in the [package records](../locks/amd64/apt.json) and [vendor list](../locks/amd64/vendor.json). Minimal skips Bun, pnpm and uv. Both profiles download files for the browser and T3 even when those modules are disabled.

The ISO launcher prepares its cache on the operator’s machine. Installer media and shared caches use the full package and vendor lists even for Minimal. The [Tailscale pin](../locks/tailscale.json) is fetched separately only on selection. Review the source URLs before starting. Keep caches private. Do not bypass a failed TLS or digest check.

First boot and doctor send credential-free HTTPS probes to the npm registry and, if needed, PyPI. DNS, time synchronization and software you run also generate traffic. Hosted agents may require a separate account and paid access. Authenticate only in the intended private VM. Never put tokens in profiles, images, seed files or diagnostic output.

## Private SSH

Local launches create one Ed25519 keypair per VM. Managed launches accept
one trusted public key. SSH allows only public-key authentication as the
selected guest user. Root and user passwords stay locked. The installed
serial console gives no shell. The installer still requires explicit
confirmation of the blank disk.

Keep private keys on the host in a 0700 directory with file mode 0600.
Back up the identity separately from any exported VM. Loss of the key
requires restoring a trusted backup or provisioning a new VM. Never put
private keys in build contexts, environment variables, profiles, logs or
images. Repeating setup with another public key cannot rotate access.

VZ uses a private Unix socket backed by vsock. QEMU forwards only loopback
to a restricted management adapter. In Docker that loopback belongs to the
container. The starter reaches it with `docker exec`. The starter and
`bin/orcaos-vm` pin the guest host key from the private serial channel and
require a match on reconnect. On manual launches compare the displayed
fingerprint on first connection. Stop on any mismatch. Do not forward
your SSH agent. Keep account pairing separate and revoke mobile devices
using `orca-ide pair devices` and `orca-ide pair revoke ID`.

The server is fixed to 127.0.0.1:6768 with automatic pairing off. The pinned ARM64 server also opens an ephemeral loopback port for agent hooks. An isolated listen trace and its matching server code confirmed the binding. Keep it private and exclude it from SSH forwarding. Recheck new releases. After provisioning, guest input and forward chains drop unsolicited traffic apart from DHCP replies and the explicit management path. Verify the actual nftables rules and listeners after every change.

The guest uses a separate sshd service for each accepted connection. Completed connections, including disconnected clients, are collected through [systemd socket activation](https://man7.org/linux/man-pages/man5/systemd.socket.5.html). The journal retains the connection status. Doctor checks the active socket, SSH configuration, competing listeners and failed units.

A session's X server has a unique cookie, temporary state, user slice and VNC password. Do not send viewer credentials to agents. Close SSH forwards on logout. The broker protects against accidents between cooperating clients. A deliberate same-UID attacker can bypass it. Desktop recovery, resource limits and forwarding still need adversarial review.

The catalog pins digests, including Ubuntu package records from signed indexes. Locally created offline APT indexes trust only the verified blob set. A digest establishes byte identity. Independently validate the commit and any replacement manifest before use. Some vendor pins have only registry integrity or release digests. No Blood builder attestation or Orca build provenance claim is made. Neither the Ubuntu signature nor an EFI boot record covers added media files. Verify the entire private ISO digest independently before boot.

Blood 0.0.25 gate G-B3 remains open. The anonymous GitHub attestation lookups for [amd64](https://api.github.com/repos/anomalyco/blood/attestations/sha256:0c5e90877eda2a174500dbe02f37b35b0c5e771a7e60919b3eb42cb517fd7e84) and [arm64](https://api.github.com/repos/anomalyco/blood/attestations/sha256:68a0dd09f4386ee8a39c4120857e015fc94afa1830ca98341bb7a0fb294b2249) each returned one release statement on 2026-12-28. Its predicate type is `https://in-toto.io/attestation/release/v0.2`. Both release subjects match the locked archive digests. The predicate describes the repository and release tag and supplies no builder or build workflow. See [GitHub release attestations](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases). This was a metadata inspection. Signature verification remains outstanding. Before claiming builder provenance, require a signed build statement with a reviewed builder, subject, workflow, source revision and trusted roots. Keep the existing artifact integrity checks and qualification block in effect.

Use only the [virtual media procedure](qualification.md#optical-and-virtual-usb) with blank virtual disks. If a VM might be compromised, disconnect its management channel, revoke affected credentials and [recover from trusted state](../UPDATING.md). A restored VM has Internet access as soon as it boots.
