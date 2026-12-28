# OrcaOS

![OrcaOS — Linux OS for coding agents](docs/assets/orca-os-social.png)

OrcaOS runs coding agents in an Ubuntu 26.04 VM. Keep the VM and its disk
to pick up your projects where you left off.

## What’s installed

The [quickstart](#build-and-start-a-vm) uses **Developer**. Both profiles
include Orca Server and the same five coding clients. Bring your own provider accounts.

| Included in both profiles | Tools |
| --- | --- |
| Orca | Orca Server (`orca-ide`), guest management (`orcaos`), [account sign-in and mobile pairing](#connect-an-orca-account-or-phone) |
| Coding agents | Claude Code (`claude`), Codex (`codex`), Antigravity (`agy`), Grok (`grok`), OpenCode (`opencode2`) |
| Command line | Git, Python 3, curl, sudo, Binutils, Brotli and XZ |
| Networking | OpenSSH server for optional private access, nftables and iproute2 |

| Profile | VM defaults | Development tools |
| --- | --- | --- |
| [Minimal](profiles/minimal.json) | 2 vCPUs, 8 GiB | The tools above |
| [Developer](profiles/developer.json) | 4 vCPUs, 16 GiB | Everything in Minimal plus Node.js, npm, npx, pnpm, Bun, bunx, Python venv, uv, GCC, G++, Clang, Make, CMake, Ninja, pkg-config and libc development headers |

### Optional installs for either profile

Choose these during setup or add them later from the guest console.
For example, run `sudo orcaos add rust` to install Rust and Cargo.

| Add-on | Selection for `sudo orcaos add` |
| --- | --- |
| Go, Rust with Cargo, OpenJDK 21 or [Blood](profiles/developer-blood.json) | `go`, `rust`, `java`, `blood` |
| Gemini CLI or GitHub Copilot CLI (candidate integrations) | `agent:gemini`, `agent:copilot` |
| Desktop with Openbox, TigerVNC, Xterm, xdotool, xclip and ImageMagick | `desktop` |
| Sandboxed Chrome for Testing with Playwright | `browser` |
| Rootless Docker with Compose and Buildx | `docker` |
| Local T3 Code service | `t3` |
| [Tailscale](#use-tailscale-optional) for outbound access, disconnected until you run `orcaos tailscale up` | `tailscale` |

Minimal needs **12 GiB** with the desktop or Docker installed. See the
[guest workflows](docs/daily-use.md#projects-and-modules) for setup details
and the [package catalog](catalog/packages.json) for the full system package list.

**Every guest needs Internet access through NAT.** The guest account and its
agents have passwordless `sudo` after setup. They can send data out and may
reach services on your host or local network. Keep projects with different
access needs in separate VMs. Keep host credentials, directories, sockets
and devices out of the VM. [Read the security guide](docs/security.md).

## Build and start a VM

On macOS or Linux, start Docker and open a private, unrecorded terminal.
Use a regular account with Git, Python 3.9 or later and `tar`.

- Use a local Docker engine with a Unix socket and native Linux containers
  for x86-64 or ARM64. Docker needs **at least 4 CPUs and 19 GiB of RAM
  with 18 GiB available at each launch**.
- Allow 30 GiB free in your home directory plus space for Docker images
  and VM state. Docker needs access to a private build directory under
  your home folder. Keep your home folder outside Git repositories and
  avoid commas and colons in its path.

Run these commands **on the host**.

```sh
git clone --branch main https://github.com/rolottr/orca-os.git
cd orca-os
bin/orcaos-start
```

The starter fetches the pinned Ubuntu image, builds the Developer VM from
your clean checkout and opens its console. It always allocates 4 vCPUs and
16 GiB to the guest. If Docker lacks capacity, the starter stops. Free up
resources and retry, or [build a separate Minimal VM](#choose-an-amd64-build).

**To resume after shutdown**, run `bin/orcaos-start` again from the same
checkout with the same account and Docker engine. For an older Docker image
that rejects `--size`, use the checkout that built it.

## First boot and reuse

In the guest console, choose a new local password for `orca`. The VM checks
its connection, then downloads and verifies about 2.2 GiB of pinned packages
and tools, including optional clients. You don’t need to prepare a cache.

Wait for `ORCAOS READY`, then log in as `orca`. A login prompt alone doesn’t
confirm setup. Run these commands **inside the VM** and look for
`"healthy": true` and a running Orca Server before continuing.

```sh
orcaos doctor --json
orca-ide status --json
```

### Connect an Orca account or phone

This step is optional. Run `orcaos connect` as `orca` in the private guest
console, without `sudo`, screen sharing or recording.

- **1 — Sign in.** Open the link in a trusted browser and approve only if
  the codes match. There’s nothing to paste back.
- **2 — Pair Orca Mobile.** Sign in if prompted. Tap **Pair** in Orca Mobile,
  scan the QR code and confirm on your phone. Orca Relay uses outbound
  connections. Leave Orca Server on guest loopback without forwarding ports.
- **3 or Enter — Skip.** Run `orcaos connect` again whenever you’re ready.

Keep links and codes private. A paired phone can control guest terminals
and become guest root. [Review or revoke access](docs/daily-use.md#connect-your-orca-account-or-phone-optional).

### Try a first project

In either profile, create a small Git project. Python should print `289`.
Checking the Codex version requires no provider sign-in.

```sh
mkdir -p ~/projects/hello
cd ~/projects/hello
git init
printf 'print(17 * 17)\n' > demo.py
python3 demo.py
codex --version
```

To try an agent, run `codex` in that directory and ask it to turn the
calculation into a function and add a test. Coding providers have their
own sign-in and may require a subscription or API access. Follow the
client’s prompts in the guest. OrcaOS includes no provider credentials.

### Use Tailscale (optional)

Tailscale is off by default. OrcaOS fetches it only when you select it.
Log in as the guest operator in a private, unrecorded **guest console**
and install it with `sudo orcaos add tailscale`.
Installation leaves the VM disconnected from your tailnet. Keep NAT enabled.
Tailnet access is outbound only. Every agent in the VM can use that access,
so limit this device to the destinations it needs.

Run these commands in the same console **without `sudo` or redirection**.

- Use `orcaos tailscale up` to connect. Run it again after each reboot
  to reconnect. Keep any approval link private.
- Check the connection with `orcaos tailscale status`. Before the first
  `up` and after a reboot, `TAILSCALE-STOPPED` is expected.
- Disconnect with `orcaos tailscale down`.
- Before removing Tailscale, run `orcaos tailscale logout` while the daemon
  is running.

After logout, uninstall with `sudo orcaos remove tailscale`.
See [outbound access and removal](docs/daily-use.md#join-a-tailnet-optional).

### Shut down and return

Run `sudo poweroff` in the guest. To return, run `bin/orcaos-start` on
the host from the same checkout. For an in-place reboot, use `sudo reboot`
and leave the terminal attached. After login, run `orcaos doctor --json`
again. It may wait for Orca Server to start. Return to your project
with `cd ~/projects/hello`.

Keep `~/.orcaos-developer/` private on the host. Preserve the original
Docker image and named volume on the same engine. The volume holds your
projects. Back it up and avoid Docker pruning.

If Docker stops during setup, leave `~/.orcaos-developer/initializing.json`
in place and retry `bin/orcaos-start`. If the starter reports a missing or
mismatched image or volume, check your Docker context. Restore the matching
`guest.json`, image and volume from backup. Never substitute an empty volume.

### Check Internet access inside the guest

After setup and each restart, check the DHCP default route, DNS, UTC time
and HTTPS response. On Developer, also run `npm ping`.

```sh
ip -4 route show default
getent ahostsv4 registry.npmjs.org
date -u
curl -qfsS4 --max-time 30 https://registry.npmjs.org/-/ping
```

If you see `ORCAOS INTERNET UNAVAILABLE`, check the host connection,
Docker bridge and clock. Reboot the same guest to reuse verified downloads.
On an enrolled Docker or QCOW2 guest, inspect
`sudo journalctl -b -u orcaos-firstboot.service`.
[See first boot and recovery](docs/distribution.md#first-boot-and-reuse).

## Choose an amd64 build

Use the [manual build guide](docs/distribution.md) for a separate VM, a
custom profile or another format. These are local build outputs. In each
filename, `<rev12>` is the first 12 hexadecimal characters of the Git commit.

| Format | Use it to | Local output |
| --- | --- | --- |
| [Installer builder](docs/distribution.md#build-the-portable-archive) | Choose the profile and username from a portable source archive. | `orcaos-<rev12>-amd64.builder.tar.gz` |
| [Bootable ISO](docs/distribution.md#boot-the-installer-as-optical-media-or-virtual-usb) | Install from a virtual DVD or USB drive. | `orcaos-<rev12>-amd64.iso` |
| [QCOW2 disk](docs/distribution.md#start-the-clean-disk-directly) | Start in QEMU with a private overlay for each guest. | `orcaos-<rev12>-amd64.qcow2` |
| [Docker image](docs/distribution.md#package-and-start-docker) | Run QEMU in a Linux container. | `orcaos-<rev12>-amd64.docker.tar.gz` on x86-64 or `orcaos-<rev12>-amd64.runner-arm64.docker.tar.gz` on ARM64 |

The Docker runtime matches the engine’s native architecture, `linux/amd64`
or `linux/arm64`. Both run an amd64 guest. On Apple silicon, the
[separate native ARM64 setup](docs/setup-by-hand.md) uses Apple Virtualization.

The standalone launchers default to Developer (4 vCPUs, 16 GiB). For a
custom Minimal ISO, virtual USB or QCOW2 disk, pass `--size minimal` to
`vm.installer` or `vm/launch.py` on **every boot**, even after removing
the media. Minimal gets 2 vCPUs and 8 GiB. If you use the desktop or run
Docker inside Minimal, add `--memory 12288` to meet the 12 GiB minimum. For a
Docker image, put guest options after the image name and match the
[container limits](docs/distribution.md#package-and-start-docker).
The build determines which tools you get.

**Virtual disks only.** Use one blank disposable target and never attach
a host disk. The ISO launcher prepares and attaches a private cache before
boot. Direct QCOW2 and Docker guests fetch their own inputs on first boot
unless you supply a [matching cache](docs/distribution.md#optional-private-cache).
All profiles require `"network": "nat"` even with a cache. If you have an
older offline guest, keep its disk separate and create a fresh profile and VM.

## What’s been checked

On Linux amd64, both profiles reached `ORCAOS READY` on first boot under
QEMU software emulation. `orcaos doctor --json` reported both guests healthy.
Only the Developer guest included `bun` and `bunx`.

- **Developer in Docker** used `bin/orcaos-start`, 4 vCPUs and 16 GiB.
  The guest downloaded and verified 446 files.
- **Minimal on a direct QCOW2 disk** used `--size minimal`, 2 vCPUs and
  8 GiB. The guest downloaded and verified 443 files without a supplied
  cache. Tailscale stayed stopped after installation and was removed
  without signing in.

These first-boot checks used VMs only. They didn’t cover reboots or the
bootable ISO installer. The builder archive contains source for creating
the ISO and other VM formats.

**Earlier runs used different VM sizes and tool selections.** Docker
Developer passed a health check after reboot. A direct QCOW2 guest with
a verified cache allowed serial login before and after reboot, though
the initial network wait timed out on both boots. On Apple silicon, a
native ARM64 Developer VM with preverified inputs kept its project and
passed health checks across a disk-only restart. DNS, NTP, verified HTTPS,
`npm ping` and Bun worked, and Orca Server stayed on guest loopback.

No run included account sign-in, provider authentication, phone pairing
or a live tailnet connection.

## Preview the tools

From the checkout, inspect the plan and list the clients without starting a VM.

```sh
python3 -IB bin/orcaos plan --arch amd64 --profile profiles/developer.json
python3 -IB bin/orcaos agents list
```

On amd64, Claude Code needs SSE4.2 in both profiles and
Blood needs x86-64-v3.

- [Use the desktop, browser, rootless Docker Compose and optional agents](docs/daily-use.md)
- [Review VM checks and remaining limits](docs/qualification.md)
- [Manage pinned updates and recover VMs created with `bin/orcaos-vm`](UPDATING.md)

## License

OrcaOS is an independent derivative of [t3os](https://github.com/pingdotgg/t3os)
by T3 Tools Inc. The [MIT license](LICENSE) covers the source. Ubuntu packages
and third-party downloads have their own terms. See [NOTICE](NOTICE.md) for
attribution and redistribution limits.
