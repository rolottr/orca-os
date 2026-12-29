# OrcaOS

![OrcaOS — Linux OS for coding agents](docs/assets/orca-os-social.png)

OrcaOS runs coding agents in an Ubuntu 26.04 VM. Keep the VM and its disk
to pick up your projects where you left off.

**[Download OrcaOS 0.0.1a Alpha](https://github.com/rolottr/orca-os/releases/tag/0.0.1a)** ·
[Choose an installation method](#install-the-alpha) · [Build with tools preinstalled](#build-and-start-a-vm)

## Sign in to Orca and pair your phone

After `ORCAOS READY`, run this **inside the VM** as your regular user, without
`sudo`. Use the private SSH shell that `bin/orcaos-start` opens for you, or
[connect over SSH](docs/distribution.md#private-ssh-access) if you downloaded an image.

```sh
orcaos connect
```

Choose **2 — Pair Orca Mobile** to do both in one go.

- **Sign in.** If prompted, open the link in your browser. Approve only if
  the codes match. There’s nothing to paste back into the terminal.
- **Pair your phone.** Open **Orca Mobile**, tap **Pair**, scan the QR code
  in the terminal and confirm the connection on your phone.

For account sign-in only, choose **1** instead. Press **Enter** to skip
setup and run `orcaos connect` again later.

Keep the terminal private and unrecorded. A paired phone has administrator
access to the VM. [Review or revoke access](docs/daily-use.md#connect-your-orca-account-or-phone-optional).

## What’s installed

The [quickstart](#build-and-start-a-vm) uses **Developer**. Both profiles
include Orca Server and the same five coding clients. Bring your own provider accounts.

| Included in both profiles | Tools |
| --- | --- |
| Orca | Orca Server (`orca-ide`), guest management (`orcaos`), [account sign-in and mobile pairing](#sign-in-to-orca-and-pair-your-phone) |
| Coding agents | Claude Code (`claude`), Codex (`codex`), Antigravity (`agy`), Grok (`grok`), OpenCode (`opencode2`) |
| Command line | Git, Python 3, curl, sudo, Binutils, Brotli and XZ |
| Networking | OpenSSH for private key-only login, nftables and iproute2 |

| Profile | VM defaults | Development tools |
| --- | --- | --- |
| [Minimal](profiles/minimal.json) | 2 vCPUs, 8 GiB | The tools above |
| [Developer](profiles/developer.json) | 4 vCPUs, 16 GiB | Everything in Minimal plus Node.js, npm, npx, pnpm, Bun, bunx, Python venv, uv, GCC, G++, Clang, Make, CMake, Ninja, pkg-config and libc development headers |

### Optional installs for either profile

Choose these during setup or add them later from the guest shell.
For example, run `sudo orcaos add rust` to install Rust and Cargo.

| Add-on | Selection for `sudo orcaos add` |
| --- | --- |
| Go, Rust with Cargo, OpenJDK 21 or [Blood](profiles/developer-blood.json) | `go`, `rust`, `java`, `blood` |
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

### Bundled Orca skills

On first setup, **Minimal** and **Developer** builds from this revision install
Orca’s bundled skills for all five coding agents under the guest operator’s
account. This also applies to images with tools preinstalled. No login is needed.

**The 0.0.1a alpha predates automatic installation.** In an existing VM, run
this as the guest operator without `sudo` to [add the skills](docs/daily-use.md#bundled-orca-skills)
and keep custom files in place.

```sh
orca-ide skills install --all --agent claude,codex,grok,antigravity,opencode2 --json
```

## Install the alpha

Open the [0.0.1a release](https://github.com/rolottr/orca-os/releases/tag/0.0.1a)
and download the **installer kit**, **SHA256SUMS** and one format from the
Developer or Minimal column. The release page has the verification and
launch commands. Use the kit from the same release to set up SSH access.

| If you want to… | Choose |
| --- | --- |
| Run a VM directly on Linux | **QCOW2** with QEMU. Add `--kvm` on compatible x86-64 hosts. |
| Run a VM through Docker | **Docker/QEMU** for your engine’s architecture, AMD64 or ARM64. Both run an x86-64 guest. |
| Install onto a blank virtual disk | **Bootable ISO**. Join both parts for your profile before attaching it as a virtual DVD or USB drive. |

QCOW2 and Docker downloads install tools on first boot. The ISO launcher
prepares a local package cache before installation. To start multiple VMs
with the tools already installed, build a private image once as shown below.

## Build and start a VM

This option builds from source. Keep the resulting image private because
it contains installed Ubuntu packages, verified tools and cached archives.

Use a regular macOS or Linux account, a private unrecorded terminal, Git,
Python 3.9+, OpenSSH client tools and local Docker with Buildx and a Unix
socket. Use native Linux containers on amd64 or ARM64. Both run an amd64 VM.
Allow 30 GiB free on the host plus Docker storage for builds and VM state.
Keep your home directory outside Git and avoid commas or colons in its path.

Run these commands **on the host** to build the alpha from a clean checkout.

```sh
git clone --branch 0.0.1a --single-branch https://github.com/rolottr/orca-os.git
cd orca-os
bin/orcaos-build
bin/orcaos-start
```

- **Build once.** The builder acquires the locked inputs and runs an offline
  QEMU factory with 2 vCPUs and 4 GiB RAM inside a 6 GiB container. This can
  take a while, especially on ARM64. It writes a private disk, Docker archive
  and checksums under `~/.orcaos-images/`. Keep the path and receipt digest.
- **Start a VM.** If the matching image is already present, run only
  `bin/orcaos-start`. It never builds. To use a verified private directory
  copied from another machine with the same Docker architecture, run
  `bin/orcaos-start --image /private/path/to/image`.
  [Verify the receipt before import](docs/distribution.md#use-a-preinstalled-image).
- **Size the engine.** Developer needs 4 CPUs and 19 GiB total with 18 GiB
  available at launch. For a smaller guest use `bin/orcaos-build --profile minimal`
  then `bin/orcaos-start --profile minimal`. Plain Minimal needs 2 CPUs and
  11 GiB total with 10 GiB available. [More sizes and profiles](docs/distribution.md#choose-the-guest-size).

## First boot and reuse

For a downloaded image, use the [manual SSH instructions](docs/distribution.md#private-ssh-access).

For a local build, `bin/orcaos-start` creates a private SSH keypair on the host. The guest receives
only the public key. First boot creates the user, machine identity, SSH
host key and Orca profile, then activates services and checks connectivity.
It runs no package install, download or tool extraction. An archive import
and software emulation can still take time. **At `ORCAOS READY`, the starter
pins the host key and opens a private shell as `orca`.** There’s no password
to set or key to copy. You can [try a project](#try-a-first-project) right away.

Repeat the same start command to reconnect or restart. Preserve the same
host account, checkout, Docker engine, image, volume and private receipt
directory (`~/.orcaos-developer/` or `~/.orcaos-minimal/`). A new build never
upgrades a saved VM. To launch a second VM use `bin/orcaos-start --name lab`
and keep using that name. See [private SSH](docs/distribution.md#private-ssh-access)
for manually managed keys and [refresh a build](UPDATING.md#refresh-the-next-build)
for reviewed lock changes.

To sign in or pair a phone, run [`orcaos connect`](#sign-in-to-orca-and-pair-your-phone)
in that shell. Orca Relay uses outbound connections. Leave Orca Server
on guest loopback without forwarding ports.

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
In the private, unrecorded SSH shell, install it with `sudo orcaos add tailscale`.
Installation leaves the VM disconnected from your tailnet. Keep NAT enabled.
Tailnet access is outbound only. Every agent in the VM can use that access,
so limit this device to the destinations it needs.

Run these commands in the same shell **without `sudo` or redirection**.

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

Run `sudo poweroff` in the guest. For a downloaded image, reuse the
[original launch command and saved VM state](docs/distribution.md#first-boot-and-reuse).
For a local preinstalled build, run `bin/orcaos-start` on
the host from the same checkout. For an in-place reboot, use `sudo reboot`
and leave the starter running. Return to your project
with `cd ~/projects/hello`.

Preserve the original Docker image and named volume on the same engine.
The volume holds your projects. Back it up and avoid Docker pruning.

If Docker stops during setup, leave `~/.orcaos-developer/initializing.json`
in place and retry `bin/orcaos-start`. If the starter reports a missing or
mismatched image or volume, check your Docker context. Restore the matching
host state, image and volume from backup. Never substitute an empty volume.

### Check Internet access inside the guest

If something fails after setup, run `orcaos doctor --json` and
`orca-ide status --json` in the guest. Look for `"healthy": true` and a
reachable server. To diagnose connection problems, check the DHCP default
route, DNS, UTC time and HTTPS response. On Developer, also run `npm ping`.

```sh
ip -4 route show default
getent ahostsv4 registry.npmjs.org
date -u
curl -qfsS4 --max-time 30 https://registry.npmjs.org/-/ping
```

If you see `ORCAOS INTERNET UNAVAILABLE`, check the host connection,
Docker bridge and clock. Reboot the same guest after restoring connectivity.
On an enrolled Docker or QCOW2 guest, inspect
`sudo journalctl -b -u orcaos-firstboot.service`.
[See first boot and recovery](docs/distribution.md#first-boot-and-reuse).

## Choose an amd64 build

The [preinstalled build](docs/distribution.md#use-a-preinstalled-image) produces
`base.qcow2` and `runtime.tar` together. The [manual build guide](docs/distribution.md#build-the-portable-archive)
also covers the following **source and installer** formats. In each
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
boot. The thin source-built QCOW2 and Docker guests fetch inputs on first boot
unless you supply a [matching cache](docs/distribution.md#optional-private-cache).
All profiles require `"network": "nat"` even with a cache. If you have an
older offline guest, keep its disk separate and create a fresh profile and VM.

## What’s been checked

The **0.0.1a preinstalled Developer build** reached `ORCAOS READY` in
41 seconds on a Linux KVM host. SSH, Orca Server, Internet access and
guest health checks passed after a reboot and a full stop and start.
The public downloads were checked during assembly. These timings apply
only to the preinstalled image.

**Earlier builds** used a different download catalog and login method.

On Linux amd64, both profiles reached `ORCAOS READY` on first boot under
QEMU software emulation. `orcaos doctor --json` reported both guests healthy.
Only the Developer guest included `bun` and `bunx`.

- **Developer in Docker** used `bin/orcaos-start`, 4 vCPUs and 16 GiB.
- **Minimal on a direct QCOW2 disk** used `--size minimal`, 2 vCPUs and
  8 GiB without a supplied cache. Tailscale stayed stopped after installation
  and was removed without signing in.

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

- [Use the desktop, browser, rootless Docker Compose and T3](docs/daily-use.md#projects-and-modules)
- [Review VM checks and remaining limits](docs/qualification.md)
- [Preview approved updates and recover existing VMs](UPDATING.md)

## License

OrcaOS is an independent derivative of [t3os](https://github.com/pingdotgg/t3os)
by T3 Tools Inc. The [MIT license](LICENSE) covers the source. Ubuntu packages
and third-party downloads have their own terms. See [NOTICE](NOTICE.md) for
attribution and redistribution limits.
