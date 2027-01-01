# OrcaOS

![OrcaOS — Linux OS for coding agents](docs/assets/orca-os-social.png)

OrcaOS runs coding agents in an Ubuntu 26.04 VM. Keep the VM and its disk
to pick up your projects where you left off.

**[Download OrcaOS 0.0.5 Alpha](https://github.com/rolottr/orca-os/releases/tag/0.0.5)** ·
[Choose an installation method](#install-the-alpha) · [Build with tools preinstalled](#build-and-start-a-vm)

## Sign in to Orca and pair your phone

After `ORCAOS READY`, run this **inside the VM** as your regular user, without
`sudo`. Use the private SSH shell that `bin/orcaos-start` opens for you.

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

Keep the terminal private and unrecorded, and run `orcaos connect` outside
tmux or screen. A paired phone has administrator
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

Minimal needs **12 GiB** with the desktop or Docker installed. Shut the VM
down after adding either one. For the Docker format, raise Docker's memory
to **15 GiB** first (a QCOW2 VM needs 14 GiB free on the host). Then start
it once with `kit/bin/orcaos-start --profile minimal --memory 12` (add
`--name NAME` for a named VM). The starter saves that size with the VM once
it fits and uses it on later starts. To go back to 8 GiB, start once with
`--memory 8`. See the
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
If the install fails, a notice at each login and `orcaos doctor` give the
command below to finish it.

**The 0.0.1a alpha predates automatic installation.** In an existing VM, run
this as the guest operator without `sudo` to [add the skills](docs/daily-use.md#bundled-orca-skills)
and keep custom files in place.

```sh
orca-ide skills install --all --agent claude,codex,grok,antigravity,opencode2
```

## Install the alpha

### Quick start for your computer

Each block makes a new folder, downloads the release's `SHA256SUMS`, the
shared installer kit and one **Minimal** download, checks both and starts
the VM. It stops before unpacking if a checksum does not match. For
Developer, drop `-minimal` from the `file=` line and check
[what your computer needs](#what-your-computer-needs). Release notes
from 0.0.4 on carry the same blocks with each file's digest filled in.

**Linux x86-64: QCOW2 with KVM.** This is the route each release
boot-checks. Install QEMU, `qemu-img` and OVMF first, on Ubuntu or Debian
with `sudo apt install qemu-system-x86 qemu-utils ovmf`.

```sh
mkdir orcaos && cd orcaos && url=https://github.com/rolottr/orca-os/releases/download/0.0.5
curl -fLO "$url/SHA256SUMS" && rev=$(awk '$2 ~ /-amd64[.]builder[.]tar[.]gz$/ {print substr($2, 8, 12)}' SHA256SUMS)
kit=orcaos-$rev-amd64.builder.tar.gz file=orcaos-$rev-amd64-minimal.qcow2
curl -fLO "$url/$kit" && curl -fLO "$url/$file" &&
awk -v a="$kit" -v b="$file" '$2 == a || $2 == b' SHA256SUMS | shasum -a 256 -c - &&
mkdir kit && tar -xzf "$kit" -C kit && kit/bin/orcaos-start --download "$file"
```

**macOS on Apple silicon: arm64 Docker archive.** The guest runs under
software emulation in Docker Desktop, so it is slow: during 0.0.2
development, a Developer start took about 13 minutes to `ORCAOS READY`. Give Docker Desktop 11 GiB of
memory first.

```sh
mkdir orcaos && cd orcaos && url=https://github.com/rolottr/orca-os/releases/download/0.0.5
curl -fLO "$url/SHA256SUMS" && rev=$(awk '$2 ~ /-amd64[.]builder[.]tar[.]gz$/ {print substr($2, 8, 12)}' SHA256SUMS)
kit=orcaos-$rev-amd64.builder.tar.gz file=orcaos-$rev-arm64-minimal.docker.tar.gz
curl -fLO "$url/$kit" && curl -fLO "$url/$file" &&
awk -v a="$kit" -v b="$file" '$2 == a || $2 == b' SHA256SUMS | shasum -a 256 -c - &&
mkdir kit && tar -xzf "$kit" -C kit && kit/bin/orcaos-start --download "$file"
```

**Windows: inside WSL 2.** Use Docker Desktop with its WSL 2 back end and
WSL integration on, and set its memory in `.wslconfig` as described under
[what your computer needs](#what-your-computer-needs). Then run this in a
WSL 2 Linux terminal:

```sh
mkdir orcaos && cd orcaos && url=https://github.com/rolottr/orca-os/releases/download/0.0.5
curl -fLO "$url/SHA256SUMS" && rev=$(awk '$2 ~ /-amd64[.]builder[.]tar[.]gz$/ {print substr($2, 8, 12)}' SHA256SUMS)
kit=orcaos-$rev-amd64.builder.tar.gz file=orcaos-$rev-amd64-minimal.docker.tar.gz
curl -fLO "$url/$kit" && curl -fLO "$url/$file" &&
awk -v a="$kit" -v b="$file" '$2 == a || $2 == b' SHA256SUMS | shasum -a 256 -c - &&
mkdir kit && tar -xzf "$kit" -C kit && kit/bin/orcaos-start --download "$file"
```

The releases are unsigned: compare `SHA256SUMS` with the checksums in the
release notes, as described under [other downloads](#other-downloads).

### Other downloads

Open the [0.0.5 release](https://github.com/rolottr/orca-os/releases/tag/0.0.5)
and download the shared **installer kit** (`-amd64.builder.tar.gz` for both
architectures), **SHA256SUMS** and the files for your profile and guest
architecture into one empty folder. Both profiles have `amd64` and `arm64`
downloads. The shared `orcaos-tools.json` is for guest tool updates.

| If you want to… | Choose |
| --- | --- |
| Run a VM through Docker on macOS or Linux, or on Windows inside WSL 2 | **Docker/QEMU** with `amd64` or `arm64` matching your engine. Use `amd64.runner-arm64` for an x86-64 guest on ARM64. |
| Run a VM directly on Linux | **QCOW2** for your CPU. Install QEMU, `qemu-img` and OVMF (amd64) or AAVMF (arm64). |
| Import a new build into your own VM | **QCOW2 or ISO**. Earlier bundled QEMU builds were boot-tested. [Proxmox](docs/proxmox.md) and [other hypervisors](docs/hypervisors.md) are documentation-based, with unit tests only. |
| Install on a rented VPS that only accepts an ISO | **VPS ISO** (`-amd64-vps.iso`, one file). See [a VPS that only accepts an ISO](#a-vps-that-only-accepts-an-iso). |
| Install onto a blank virtual disk | **Bootable ISO**. Get the kit, `SHA256SUMS`, every `.iso.part-*` and the `.iso.sha256` for your image. The starter does not take an ISO. See [a downloaded ISO](docs/distribution.md#start-a-download). |
| Build a native ARM64 guest from source | Use [ARM64 build instructions](docs/distribution.md) for Docker, QCOW2 or ISO, or the [Apple Virtualization guide](docs/setup-by-hand.md) on Apple silicon. |

On ARM64 Linux, use the arm64 files for KVM acceleration. During 0.0.2
development, one ARM64 Developer Docker start on Docker Desktop for Mac reached `ORCAOS READY`
in about 13 minutes under software emulation (no KVM). ARM64 Minimal,
the ARM64 ISO and KVM on ARM64 Linux have not been tested. For speed on
Apple silicon, use [Apple Virtualization](docs/setup-by-hand.md).

For Docker or direct QCOW2, check and unpack the kit in that folder and start the download. Use Python 3.9+, the OpenSSH client and, for the Docker format, a
local Docker engine. The starter runs on macOS and Linux. On Windows, run
it inside WSL 2. `<rev12>` is the 12-character revision in the file names.
The example uses the amd64 Developer archive for an x86-64 engine. On an
ARM64 engine, such as Docker Desktop on Apple silicon, use
`orcaos-<rev12>-arm64.docker.tar.gz` instead.

```sh
awk -v f=orcaos-<rev12>-amd64.builder.tar.gz '$2 == f' SHA256SUMS | shasum -a 256 -c -
mkdir kit && tar -xzf orcaos-<rev12>-amd64.builder.tar.gz -C kit
kit/bin/orcaos-start --download orcaos-<rev12>-amd64.docker.tar.gz
```

The first line must print `OK`. If it prints nothing or fails, stop.

**0.0.5 is unsigned**, like 0.0.1a, 0.0.1b, 0.0.2, 0.0.3 and 0.0.4. There is no OrcaOS
release key or `SHA256SUMS.sig`. Take `SHA256SUMS` from the release page
and compare it with the checksums in the release notes. The starter checks
file integrity. To verify the GitHub build attestation before unpacking,
run `gh attestation verify FILE --repo rolottr/orca-os` for each download.
See [check a release](docs/releasing.md#check-a-release).

Pass the QCOW2 file instead of the Docker archive to run it directly on Linux.
For Minimal, pass the file with `-minimal` in its name. The starter checks the
download against `SHA256SUMS`, creates the VM’s private SSH key and state in
`~/.orcaos-developer/` or `~/.orcaos-minimal/`, starts the VM and opens a
private shell at `ORCAOS READY`. **Repeat the same command to reconnect or
restart.** It then reuses the saved VM. Keep the Docker archive anyway: it
reloads the VM’s image if a Docker prune removes it. Keep the QCOW2’s VM
folder: it holds a private copy of the disk. Back up a stopped Developer VM
with `kit/bin/orcaos-start --backup DIR`, a Minimal one with
`kit/bin/orcaos-start --profile minimal --backup DIR` and a named one with
`--name NAME --backup DIR`. Restore it with `--restore DIR`
([backups and Docker prunes](docs/distribution.md#back-up-and-restore-a-vm)). Add `--name lab` for a second VM and keep using that name.
`kit/bin/orcaos-start --list` shows your VMs and the command that starts each.
Use the kit from the same release as the download. [Details and manual
commands](docs/distribution.md#start-a-download).

### A VPS that only accepts an ISO

Use the small `orcaos-<rev12>-amd64-vps.iso` when your provider lets you
attach an ISO but gives you no access to the host. It writes the OrcaOS
disk to the VPS's disk and restarts into the normal first boot, which
downloads the tools.

You need an x86-64 VPS with at least 2 vCPUs and 8 GiB of memory for
Minimal, or 4 vCPUs and 16 GiB for Developer. The disk must be 16 GiB or
more; 20 GiB or more is better. The VPS must get its address from DHCP
and its virtual CPU must have SSE4.2. You also need one Ed25519 SSH key,
on GitHub, at an `https://` address, or typed in full. Both BIOS and UEFI
VPSes work.

1. On the release page, copy the link of `orcaos-<rev12>-amd64-vps.iso`
   and add the ISO from that link in your provider's panel. Releases
   before this feature do not have it. Compare its checksum with
   `SHA256SUMS` if the panel shows one.
2. Attach the ISO, restart the VPS and open its web console.
3. In the menu, choose **Install OrcaOS on this VPS**. The first entry,
   which starts after 20 seconds, writes nothing and boots the disk.
4. The writer checks the VPS and lists its disks. **Everything on the disk
   you choose is erased.** Type the disk name followed by `ERASE`, for
   example `vda ERASE`. Press Enter alone to stop.
5. If the VPS fits Developer, type `minimal` or `developer`.
6. Type your GitHub user name, an `https://` address that lists your keys,
   or a whole `ssh-ed25519` key line. Compare the fingerprints shown with
   `ssh-keygen -lf ~/.ssh/id_ed25519.pub` on your computer and type the
   number of your key.
7. The VPS restarts into OrcaOS and installs its tools on the console you
   used. You can detach the ISO now or later.
8. At `ORCAOS READY` the console shows the SSH host key fingerprint and the
   address. Connect with `ssh -i ~/.ssh/id_ed25519 orca@ADDRESS` and
   compare the fingerprint before accepting it.

Only SSH (TCP 22, keys only) is reachable from the Internet. If your
provider's panel has a firewall, allow only TCP 22 inbound. Static
addresses, IPv6-only VPSes and arm64 are not supported yet.

### What your computer needs

The VM runs in QEMU, which needs about 2 GiB of RAM beyond the guest's own.
Docker adds at least 1 GiB more in the engine. Raise Docker Desktop's
resource settings to the engine size below. Docker Desktop reports a few
percent less memory than its setting, and the starter allows for that. A
computer with 16 GB of RAM can run Minimal through Docker, but not Developer.

On Windows, Docker Desktop's WSL 2 back end takes its memory and CPUs from
WSL 2, which by default gets half of the PC's RAM. Set them under `[wsl2]`
in `%UserProfile%\.wslconfig`, for example `memory=20GB` and `processors=4`
for Developer, or `memory=12GB` (`16GB` with the desktop or Docker) and
`processors=2` for Minimal. Then run `wsl --shutdown` and start Docker
Desktop again.

| Format | Profile | CPUs | Memory | Disk |
| --- | --- | --- | --- | --- |
| Docker/QEMU | Developer | 4 | Engine with 19 GiB, 18 GiB free at start | Download plus up to 64 GiB guest disk in Docker storage |
| Docker/QEMU | Minimal | 2 | Engine with 11 GiB, 10 GiB free (15 and 14 GiB with desktop or Docker) | Download plus up to 64 GiB guest disk in Docker storage |
| QCOW2 on Linux | Developer | 4 | 18 GiB free on the host | Download plus up to 64 GiB guest disk in the VM folder |
| QCOW2 on Linux | Minimal | 2 | 10 GiB free (14 GiB with desktop or Docker) | Download plus up to 64 GiB guest disk in the VM folder |
| Bootable ISO | Either | As QCOW2 | As QCOW2 | As QCOW2 plus about 5 GiB for the package cache |
| [Build from source](#build-and-start-a-vm) | Either | 2 for the build, then as above | 6 GiB for the build container, then as above | 30 GiB free plus Docker storage |

The guest disk is a growable 64 GiB file, so it starts small and grows as you
use it. On Linux x86-64 hosts, KVM makes the VM several times faster. Without
it the VM still works, but [first boot takes much longer](docs/distribution.md#build-the-portable-archive).
[Guest sizes and options](docs/distribution.md#choose-the-guest-size).

QCOW2 and Docker downloads install tools on first boot. The ISO launcher
prepares a local package cache before installation. To start multiple VMs
with the tools already installed, build a private image once as shown below.

## Build and start a VM

This option builds from source. Keep the resulting image private because
it contains installed Ubuntu packages, verified tools and cached archives.

Use a regular macOS or Linux account, a private unrecorded terminal, Git,
Python 3.9+, OpenSSH client tools and local Docker with Buildx and a Unix
socket. Use native Linux containers on amd64 or ARM64. The default guest
architecture is `amd64`; pass `--arch arm64` to `bin/orcaos-build` and
`bin/orcaos-start` on a `linux/arm64` engine to build and run an ARM64 guest.
Allow 30 GiB free on the host plus Docker storage for builds and VM state.
Keep your home directory outside Git and avoid commas or colons in its path.

Run these commands **on the host** to build the alpha from a clean checkout.

```sh
git clone --branch 0.0.5 --single-branch https://github.com/rolottr/orca-os.git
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

For a download or a local build, `bin/orcaos-start` creates a private SSH keypair on the host. The guest receives
only the public key. First boot creates the user, machine identity, SSH
host key and Orca profile, then activates services and checks connectivity.
A local preinstalled build runs no package install, download or tool
extraction. A download fetches and installs its tools once. An archive import
and software emulation can still take time. **At `ORCAOS READY`, the starter
pins the host key and opens a private shell as `orca`.** There’s no password
to set or key to copy. You can [try a project](#try-a-first-project) right away.

Repeat the same start command to reconnect or restart. Preserve the same
host account, Docker engine, image, volume and private VM folder
(`~/.orcaos-developer/` or `~/.orcaos-minimal/`). A saved VM restarts from the
receipts in that folder, so `git pull`, another branch or untracked files in
the checkout don’t block it. A new build never upgrades a saved VM. To launch a second VM use `bin/orcaos-start --name lab`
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
`up` and `status` also refuse tmux, screen and zellij, because they can show
a login link. `down` and `logout` work there too.

- Use `orcaos tailscale up` to connect. The VM then reconnects by itself
  after each reboot with the same locked-down settings. Keep any approval
  link private.
- Check the connection with `orcaos tailscale status`. Before the first
  `up` and after `down`, `TAILSCALE-STOPPED` is expected.
- Disconnect with `orcaos tailscale down`. It stops Tailscale, which stays
  off after a reboot until you run `orcaos tailscale up` again. It works
  even while Tailscale is starting or failed to start.
- Before removing Tailscale, run `orcaos tailscale logout` while it is up.

After logout, uninstall with `sudo orcaos remove tailscale`.
See [outbound access and removal](docs/daily-use.md#join-a-tailnet-optional).

### Shut down and return

Run `sudo poweroff` in the guest. From the host, Ctrl+C in the starter,
`docker stop -t 120` or Docker Desktop's Stop button also shut the guest
down cleanly, waiting up to 90 seconds
([details](docs/distribution.md#start-the-clean-disk-directly)).
To return, repeat the same `bin/orcaos-start` command on the host. For an in-place reboot, use `sudo reboot`
and leave the starter running. Return to your project
with `cd ~/projects/hello`.

Preserve the original Docker image and named volume on the same engine.
The volume holds your projects. Back it up with `bin/orcaos-start --backup DIR`
(add the same `--profile minimal` or `--name NAME` you start it with)
while the VM is shut down. A stopped `orcaos-<uuid>-keep` container protects the
image and volume from `docker image prune -a` and `docker volume prune -a`.
`docker system prune` removes it: [see Docker prunes](docs/distribution.md#docker-prunes).

If Docker stops during setup, leave `~/.orcaos-developer/initializing.json`
in place and retry `bin/orcaos-start`. If the starter reports a missing or
mismatched image or volume, check your Docker context. Restore the matching
host state, image and volume from backup. Never substitute an empty volume.

### Security updates

Every OrcaOS VM installs Ubuntu security updates on its own once a day,
between 06:00 and 07:00 guest time or at the next start if the VM was off,
from the Ubuntu security pocket only. It never restarts by itself. When
an update needs a restart, such as a new kernel or C library, you see a
notice at login and `orcaos doctor` lists the packages under
`security_updates.restart_required`. Run `sudo reboot` when it suits you and
leave the starter running.

```sh
sudo less /var/log/unattended-upgrades/unattended-upgrades.log   # what was installed
sudo orcaos security-update                                      # run now
sudo systemctl disable --now apt-daily-upgrade.timer             # turn off
```

Turn it back on with `sudo systemctl enable --now apt-daily-upgrade.timer`.
[Details](docs/daily-use.md#security-updates).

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

If first boot fails, the console shows `ORCAOS SETUP FAILED while STEP:`
and the reason, including any URL that failed. Under `bin/orcaos-start` the
window cannot answer the console: press Ctrl+C to shut the VM down, then
repeat the same command to retry. On a hypervisor console you can type into,
type `d` and Enter for details, `r` to retry or `p` to power off. It never
opens a shell or password login, and SSH stays closed until setup finishes.
Without an answer the guest powers off after 10 minutes. For `ORCAOS INTERNET UNAVAILABLE`, check the
host connection, Docker bridge and clock first. After setup succeeds,
`sudo cat /var/lib/orcaos/setup-failures.log` lists earlier failures.
[See first boot and recovery](docs/distribution.md#first-boot-and-reuse).

## Upgrade to a new version

Save your work, close managed sessions and run `sudo poweroff` inside the VM.
Keep a [stopped backup](docs/distribution.md#back-up-and-restore-a-vm).
Follow [Install the alpha](#install-the-alpha) to check and unpack the new
kit. Keep its archive, checksums and matching profile download together.
From that folder, run the following command with the actual download name.

```sh
kit/bin/orcaos-start --upgrade orcaos-<rev12>-amd64.docker.tar.gz
```

Use the QCOW2 file for a direct VM. Include your usual `--name NAME` if
you use one. The starter applies compatible pins in place. Otherwise it
moves your work into a new VM and keeps the previous VM and a **private
archive containing credentials** on this host. Repeat the command if
interrupted. Start the upgraded VM as usual without a download argument.
See [upgrade and recovery](UPDATING.md#upgrade-to-a-new-version).

## Fix common problems

Every OrcaOS error has a short code, such as `STALE-PLAN`, followed by what
went wrong and the next step. Keep the code when you report a problem.

| Symptom | What to do |
| --- | --- |
| The starter says the guest needs a Docker engine with more CPUs or RAM | Raise Docker's CPU and memory settings to the [sizes above](#what-your-computer-needs), or use Minimal. |
| First boot shows `ORCAOS INTERNET UNAVAILABLE` | Check the host's Internet access and clock. For Docker, keep the default bridge network. Then press Ctrl+C and repeat the same start command, or type `r` and Enter on a hypervisor console. |
| First boot shows `ORCAOS SETUP FAILED` and a menu | Under the starter, press Ctrl+C and repeat the same command to retry. On a hypervisor console, type `d` and Enter for details, then `r` to retry. `sudo cat /var/lib/orcaos/setup-failures.log` lists earlier failures. |
| First boot is very slow or times out on Linux | Check that `/dev/kvm` exists and that your account can open it (often the `kvm` group). Without KVM, QEMU emulates the CPU and runs several times slower. |
| `The VM is already open` | Another starter is running this VM. Return to its terminal, or use `--name` for a second VM. |
| The starter can't find the VM's image after a Docker prune | Run the start command again with `--download` and the original archive, or `--restore` a backup ([Docker prunes](docs/distribution.md#docker-prunes)). |
| `orcaos connect` refuses the terminal | Run it at the plain SSH prompt, outside tmux, screen or an Orca terminal, without sudo or redirects. Its message names the cause. |
| The login message says the Orca skills are incomplete | As the guest operator without sudo, run `orca-ide skills install --all --agent claude,codex,grok,antigravity,opencode2`, then `orcaos doctor`. |
| `orcaos doctor` reports `unit` or `rpc_loopback` | Run `systemctl --user status orcaos-server.service` and read `~/.local/state/orcaos/server.log`. |
| The login message says security updates need a restart | Save your work, then run `sudo reboot`. |
| `SECURITY-UPDATE-FAILED` | A package list could not be refreshed, so nothing was installed from old lists, or an update failed. Check the network and `sudo less /var/log/unattended-upgrades/unattended-upgrades.log`, then retry `sudo orcaos security-update`. |
| `SECURITY-POLICY` | The OrcaOS update policy is missing or changed, so nothing was run. `orcaos doctor` names the problem. Put it back with `sudo python3 -I /opt/orcaos/rescue/orcaos/updates.py restore`, then retry. |
| `SECURITY-UPDATE-RUNNING` | Ubuntu security updates ran for over 30 minutes. Check `sudo systemctl status apt-daily-upgrade.service`, then retry. |
| `WRITER-BUSY` | Another OrcaOS change is running. Wait for it to finish, then retry. |
| `TAILSCALE-STOPPED` | Tailscale is off, for example after `orcaos tailscale down`. Run `orcaos tailscale up`. |
| `TAILSCALE-START` | The Tailscale service refused to start, for example because saved settings were not the lock-down. Run `orcaos tailscale up` again. |
| `HW-SSE42-REQUIRED` or another `HW-` code | The virtual CPU lacks features the tools need. Use KVM on Linux x86-64 or Apple silicon. |
| `ARTIFACT-DIGEST` | A download didn't match its locked checksum. Don't bypass the check. Retry later, and report it if it repeats. |

## Choose a build

The [preinstalled build](docs/distribution.md#use-a-preinstalled-image) produces
`base.qcow2` and `runtime.tar` together (default `amd64`, or `--arch arm64`
on a `linux/arm64` engine). The [manual build guide](docs/distribution.md#build-the-portable-archive)
also covers the following **source and installer** formats. In each
filename, `<rev12>` is the first 12 hexadecimal characters of the Git commit
and `<arch>` is `amd64` (default) or `arm64`.
Minimal builds add `-minimal` after `<arch>`, for example
`orcaos-<rev12>-amd64-minimal.qcow2` or `orcaos-<rev12>-arm64-minimal.qcow2`.
The installer builder is the same for both profiles and both architectures.

| Format | Use it to | Local output (Developer) |
| --- | --- | --- |
| [Installer builder](docs/distribution.md#build-the-portable-archive) | Choose the profile, architecture and username from a portable source archive. | `orcaos-<rev12>-amd64.builder.tar.gz` |
| [Bootable ISO](docs/distribution.md#boot-the-installer-as-optical-media-or-virtual-usb) | Install from a virtual DVD or USB drive. | `orcaos-<rev12>-<arch>.iso`, published as `.iso.part-*` files and `.iso.sha256` |
| [QCOW2 disk](docs/distribution.md#start-the-clean-disk-directly) | Start in QEMU with a private overlay for each guest. | `orcaos-<rev12>-<arch>.qcow2` |
| [Docker image](docs/distribution.md#package-and-start-docker) | Run QEMU in a Linux container. | `orcaos-<rev12>-amd64.docker.tar.gz` (x86-64 engine), `orcaos-<rev12>-amd64.runner-arm64.docker.tar.gz` (x86-64 guest on ARM64 engine), or `orcaos-<rev12>-arm64.docker.tar.gz` (ARM64 guest on ARM64 engine) |

The Docker runtime matches the engine’s native architecture, `linux/amd64`
or `linux/arm64`. On ARM64 Linux, the `arm64` QCOW2 and Docker image use KVM
hardware acceleration when `/dev/kvm` is usable. On macOS Docker Desktop, the
Linux engine VM does not expose `/dev/kvm`, so Docker/QEMU runs under QEMU
software emulation (TCG) even for an ARM64 guest. For hardware-accelerated
ARM64 on Apple silicon, use the
[separate native ARM64 setup](docs/setup-by-hand.md) with Apple Virtualization.

QCOW2 disks and Docker images built from this revision record their
profile size, so a Minimal download starts with 2 vCPUs and 8 GiB without
extra options. A local Minimal build with the desktop or Docker records
12 GiB. For a published Minimal download that later gets the desktop or
Docker, give `bin/orcaos-start` `--memory 12` once, as above. The launcher saves the
size with each guest and reuses it on later boots. An explicit `--size` or
`--memory` overrides it and is saved too. The ISO cannot carry the size:
pass `--size minimal` to `vm.installer` once, at the first boot, and later
boots reuse it. Images from 0.0.1a and older record no size and default to
Developer (4 vCPUs, 16 GiB). For a Minimal one, a QCOW2 disk started
directly by this launcher needs `--size minimal` once, at its first boot,
and then saves it. A Docker image from 0.0.1a or older runs its own older
launcher, which saves no size, so pass `--size minimal` after the image
name on every run. `bin/orcaos-start` passes the size on every start
itself, including a size chosen with its `--memory`. For a Docker image, put guest options after the image name and
match the [container limits](docs/distribution.md#package-and-start-docker).
The build determines which tools you get.

**Virtual disks only.** Use one blank virtual target disk and never attach
a host disk. The VM is persistent, so keep its disk and state. The ISO launcher prepares and attaches a private cache before
boot. The thin source-built QCOW2 and Docker guests fetch inputs on first boot
unless you supply a [matching cache](docs/distribution.md#optional-private-cache).
All profiles require `"network": "nat"` even with a cache. If you have an
older offline guest, keep its disk separate and create a fresh profile and VM.

## What’s been checked

The timing below is from an earlier release. For the ARM64 Developer
emulation result, see [Install the alpha](#install-the-alpha).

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
- [Sign and check releases](docs/releasing.md)
- [Report a security problem privately](SECURITY.md)

## License

OrcaOS is an independent derivative of [t3os](https://github.com/pingdotgg/t3os)
by T3 Tools Inc. The [MIT license](LICENSE) covers the source. Ubuntu packages
and third-party downloads have their own terms. See [NOTICE](NOTICE.md) for
attribution and redistribution limits.
