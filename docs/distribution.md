# Build and run the amd64 preview

For the [0.0.1a Alpha downloads and launch commands](https://github.com/rolottr/orca-os/releases/tag/0.0.1a),
choose the installer kit and the disk, ISO or Docker archive for your profile.
To build locally with tools already installed, use the **private preinstalled image** below.
For a custom installer
ISO, a portable source archive, a custom username or a thin disk without
bundled tools, follow [the manual source route](#build-the-portable-archive).
All guests require NAT and Internet access. The enrolled account and its
agents have passwordless guest sudo. Use one trust domain per VM.

## Use a preinstalled image

Follow the [host requirements](../README.md#build-and-start-a-vm). Use a
clean, reviewed Git checkout and a local Linux Docker engine with Buildx.
Developer is the default. The native container architecture can be ARM64
or amd64. The guest is always amd64.

```sh
bin/orcaos-build
bin/orcaos-start
```

The builder prints the image directory and SHA-256 of `build.json`. The
starter discovers the exact matching build in `~/.orcaos-images`. On the
original engine it can use the installed image ID directly. If absent, it
checks and loads the Docker archive locally. The starter has no build or
download fallback. There is no registry push or published port.

**Profiles.** Use `--profile minimal` on both commands for a smaller VM.
For selected options, use a reviewed JSON file with the same fields as
[Developer](../profiles/developer.json). Keep custom files outside Git or
commit them before building. For example, from a private host shell run

```bash
umask 077
lab=$(mktemp -d "$HOME/orcaos.XXXXXXXX")
printf '%s\n' '{"schema":1,"preset":"minimal","languages":["go"],"modules":["browser"],"network":"nat"}' > "$lab/profile.json"
bin/orcaos-build --profile "$lab/profile.json" --output "$lab/image"
bin/orcaos-start --image "$lab/image" --name browser
```

Use a new output directory. Repeating a build checks all existing
checksums and the complete revision, profile, platform and locks. An
incompatible directory is refused. Choose another path for a different
build. Tailscale is acquired only on selection and stays disconnected.
Blood's installer requires a user home. Add it later with
`sudo orcaos add blood` or use the thin manual route.

**Acquisition and refresh.** The builder retains downloaded inputs under
`~/.orcaos-images`. To supply an existing private input directory, add
`--inputs "$lab/inputs"` to the build. Its `cloud/` directory should contain
the locked image, `SHA256SUMS` and `SHA256SUMS.gpg`. Package and vendor
archives use digest filenames in `cache/amd64/`. The builder copies only
matching inputs and leaves the originals untouched. It fetches missing
inputs and stops on a bad archive digest. For new locks, [preview with bin/orcaos-refresh](../UPDATING.md#refresh-the-next-build),
review, apply and commit them locally. Run `bin/orcaos-build` from that
clean commit and start with a fresh `--name`. Keep the old checkout and VM
together. Never repoint an existing guest at another build.

**Contents and trust.** The private directory contains the following files.

| File | Purpose |
| --- | --- |
| `base.qcow2` | Unbooted 64 GiB growable disk with the chosen packages installed, selected tools extracted and the verified cache for later changes |
| `runtime.tar` | Local Docker import archive containing the same disk and the native QEMU runner |
| `build.json` | Full source revision, guest and engine architectures, profile, lock and cloud digests, tool and runtime image IDs and artifact hashes |
| `packages.tsv` | Actual tool container package inventory |
| `SHA256SUMS` | Checksums for the other four files |

For a private transfer keep mode 0700 on the directory and 0600 on its
files. Obtain the expected receipt hash independently from the trusted
builder. A checksum stored beside an artifact cannot authenticate it.
On the destination use the matching Git revision and native Docker
architecture. Set `image` and `expected` to the trusted path and digest.

```bash
set -euo pipefail
(cd "$image" && printf '%s  build.json\n' "$expected" | shasum -a 256 -c -)
python3 -B -c 'from pathlib import Path
import sys
from orcaos.common import read, sha
from vm.prebuilt import FILES, regular
folder = Path(sys.argv[1])
pins = read(folder/"build.json")["sha256"]
if not all(sha(regular(folder/key)) == pins[key] for key in FILES):
    raise SystemExit("Artifact digest mismatch")' "$image"
bin/orcaos-start --image "$image" --name imported
```

For direct Linux QEMU, verify the same hashes, then follow
[the standalone launch prerequisites](#start-the-clean-disk-directly)
and [size table](#choose-the-guest-size). For Developer use
`python3 vm/launch.py --base "$image/base.qcow2" --state "$lab/direct"`.
Never attach a cache to a preinstalled guest. Keep the disk immutable.
Use a fresh private overlay for every new guest.

**How the build works.** The tool recipe pins the Ubuntu base digest,
QEMU and firmware. Other runner dependencies use signed Ubuntu indexes.
Keep the inventory. The guest starts from a Canonical-signed checksum list
and a pinned cloud disk. Locked package archives come from signed Ubuntu
indexes. Vendor assurance varies by pin, as described in [security](security.md).
The builder streams the reviewed export and matching inputs to a temporary
Docker volume. It runs the factory without a network or host devices in a
non-root container with capabilities dropped. A disposable VM copies the
clean disk to a separate blank virtual target, expands it and installs
the offline plan in a chroot. SSH keys and machine identity stay outside
the target. The factory checks the resulting inventory, tool digests and
absence of enrollment state before shutting down. Only the target disk
goes into the runtime. Neither a booted VM nor the appliance is exported.

**First boot and timing.** Use a new `--name` and a private terminal.
Measure elapsed time from invoking the starter to `ORCAOS READY` and to
the first usable SSH prompt. Record the platform and whether an archive
import was needed. Keep the build time separate. First boot generates the
guest identity and operator account, activates the prepared tools, applies
the firewall and sudo rules and checks Orca Server, SSH and connectivity.
It runs no APT install, package download or extraction. Require the actual
READY message and run `orcaos doctor --json` and `orca-ide status --json`
inside the guest. The recovery shell may also open if networking fails.
A shell without READY is not a successful health check.

Repeat the same command or just `bin/orcaos-start --name imported` for the
saved example. Keep `~/.orcaos-vm-imported/`, its host keys, the tagged
image and named volume on that engine. Default Developer and Minimal
use `~/.orcaos-developer/` and `~/.orcaos-minimal/`. A saved guest always
uses its recorded disk and identity. The starter refuses an incompatible
image or a missing initialized volume. Preserve any `initializing.json`
and retry after correcting an interruption. Legacy Developer state can
resume with its original runtime. Keep its original checkout for recovery.

The [license and supplier notices](../NOTICE.md) apply. Do not publish
vendor archives, generated images, recordings or enrolled state.

## Build the portable archive

The remaining sections describe the separate source route. Its disk and
Docker image install their packages at first boot. The ISO prepares an
installed target under the live installer.

Use a regular account with Bash, Git, Python 3.9+, OpenSSH client tools, Docker with Linux containers,
tar, gzip, cmp, split, grep, cut and `shasum` (Perl Digest::SHA on Linux).
Allow 30 GiB free in the private workspace plus Docker storage for images
and volumes. The disk builder stages its raw image and filesystem in the
output directory. Allow additional room for VM state. The Developer launches
below use 4 vCPUs, 16 GiB RAM plus host overhead, SSE4.2 and a 64 GiB
growable disk. Use a current RTC. The guest is x86-64 only. The Docker
engine must run Linux natively on amd64 or ARM64.
Software emulation is slower and can exceed service timeouts. KVM requires
a Linux x86-64 host with working virtualization and permission on `/dev/kvm`.
Native Linux launches below require QEMU with a `user` network backend,
qemu-img and the Ubuntu OVMF layout with both `/usr/share/OVMF/OVMF_CODE_4M.fd` and
`/usr/share/OVMF/OVMF_VARS_4M.fd`. Use the Docker image where these paths
are unavailable.

From a clean checkout of the reviewed commit, use a private path without
commas. Run the sections in order in one Bash shell.

```bash
set -euo pipefail
umask 077
lab=$(mktemp -d "$HOME/orcaos.XXXXXXXX")
mkdir "$lab"/{src,out,inputs,context}
rev=$(git rev-parse --verify HEAD)
name="orcaos-${rev:0:12}-amd64"
tools/export "$lab/out/$name.builder.tar.gz" > "$lab/builder.sha256"
(cd "$lab/out" && shasum -a 256 -c "$lab/builder.sha256")
tar -xzf "$lab/out/$name.builder.tar.gz" -C "$lab/src"
cd "$lab/src"
test "$(cat REVISION)" = "$rev"
python3 -B -m unittest vm.test_distribution
python3 -IB bin/orcaos plan --arch amd64 --profile profiles/developer.json
```

The version is the first 12 digits of the source commit. For an archive
transfer, verify the expected full revision and digest independently before
extracting. See the [complete source verification procedure](qualification.md).
The dependency manifest comprises [Ubuntu media](../locks/media.json),
[cloud images](../locks/images.json), [packages](../locks/amd64/apt.json),
[vendor inputs](../locks/amd64/vendor.json) and the
[tool recipe](../vm/runner.Dockerfile). Review the downloads before acquisition.
The runner also uses e2fsprogs from its Ubuntu base. Retain the tool inventory.
Check shared cache counts and byte totals against the full package and vendor
lists, including optional packages. The [Tailscale pin](../locks/tailscale.json)
is separate. The guest fetches Tailscale only when you select it.

## Acquire dependencies and build offline

Tool builds and acquisition use the Internet. Assembly runs without network
access. All guests need outbound access at runtime. The first download
fetches the Ubuntu cloud disk and live media. For a disk alone use
`fetch cloud` instead of `fetch download` and skip the ISO step. Retry
interrupted downloads with the same inputs directory. Use a Docker engine
that preserves your numeric UID and private permissions on bind mounts.
If the container cannot access a directory, check the engine’s file sharing
and ownership mapping. Keep directories at mode 0700 and capabilities dropped.

```bash
platform=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')
case "$platform" in linux/arm64|linux/amd64) ;; *) exit 1 ;; esac
docker build --platform "$platform" --iidfile "$lab/tool.id" - < vm/runner.Dockerfile
tool=$(cat "$lab/tool.id")
box=(docker run --rm --platform "$platform" --pull=never --cap-drop ALL --security-opt no-new-privileges
     --user "$(id -u):$(id -g)" -v "$lab/src:/src:ro")
fetch() {
  "${box[@]}" -v "$lab/inputs:/inputs" "$tool" python3 -m vm.distribute "$@"
}
offline() {
  "${box[@]}" --network none -v "$lab/inputs:/inputs:ro" -v "$lab/out:/out" "$tool" "$@"
}
fetch download
offline cat /usr/share/orcaos-tools.tsv > "$lab/packages.tsv"
offline python3 -m vm.distribute iso
offline python3 -m vm.distribute disk
offline qemu-img check -f qcow2 "/out/$name.qcow2"
```

For an ISO-only build, splitting and reassembly still require `SHA256SUMS`
even when you skip Docker runtime packaging. In a fresh workspace replace
the `iso` line above with these commands and skip the disk steps.

```bash
offline python3 -m vm.distribute iso > "$lab/out/SHA256SUMS"
(cd "$lab/out" && shasum -a 256 -c SHA256SUMS)
```

For personalization, pass the same `--user tester --profile profiles/minimal.json`
to both `iso` and `disk` in a fresh output directory. Review the selected plan
first. Keep customized builds separate from the generic artifacts.

### Choose the guest size

The standalone launchers cannot read the profile from a disk or ISO.
They default to Developer. For a custom Minimal build, append `--size minimal`
to every `vm.installer` or `vm/launch.py` command, including restarts
without media. For Docker, put the same option after the image name.
This changes only the VM resources. The build determines the installed tools.

| Build | Guest | Launcher arguments | Docker limits before the image name |
| --- | --- | --- | --- |
| Developer | 4 vCPUs, 16 GiB | `--size developer` (default) | `--cpus 4 --memory 18g` |
| Minimal | 2 vCPUs, 8 GiB | `--size minimal` | `--cpus 2 --memory 10g` |
| Minimal with desktop or Docker | 2 vCPUs, 12 GiB | `--size minimal --memory 12288` | `--cpus 2 --memory 14g` |

The launcher’s `--memory` can raise guest RAM up to 32768 MiB. It cannot
lower the allocation set by `--size`. Allow 2 GiB beyond guest RAM for
QEMU in the container and at least 1 GiB more in the Docker engine.
The engine needs the full container allowance available at launch.

## Optional private cache

Skip this section for normal setup. For repeated installs you can prepare
one cache for either profile. Like the installer’s cache, it contains all
files listed in `apt.json` and `vendor.json`, including Developer tools and
files for optional modules. The profile controls which tools are installed.
Keep the cache with this revision and rebuild it when either lock changes.
Never publish it.

```bash
fetch acquire
offline python3 -m vm.distribute cache > "$lab/cache.sha256"
(cd "$lab/out" && shasum -a 256 -c "$lab/cache.sha256")
```

Append `--cache "$lab/out/$name.cache.iso"` to the initial optical, USB or
direct QEMU launch to attach this copy read-only. See below for Docker.

## Boot the installer as optical media or virtual USB

From the matching extracted source on Linux with QEMU, OVMF, curl and
xorriso, start a new guest with **one** of the commands below. Check the
ISO digest against your build output first. The launcher creates a blank
64 GiB virtual target and prepares the private cache from the lock files.
Allow about 5 GiB extra in the state directory for downloads and the cache
image. Retry a failed download with the same command. Downloads are
removed once the verified image and receipt are saved. Reuse requires
`cache.iso` to match `cache.json` and both source locks. If they disagree,
restore the matching pair or supply a verified `--cache` explicitly. Keep
both images read-only and never attach a host disk.

For optical media run

```bash
python3 -m vm.installer --state "$lab/installation" --media "$lab/out/$name.iso"
```

For a virtual USB drive, make a verified image file and run

```bash
sum=$(shasum -a 256 "$lab/out/$name.iso" | cut -d' ' -f1)
offline stick/flash.sh "/out/$name.iso" --scratch /out --sha256 "$sum" --image-file usb.img
cmp "$lab/out/$name.iso" "$lab/out/usb.img"
python3 -m vm.installer --state "$lab/installation" --media "$lab/out/usb.img" --usb
```

The default menu entry runs diagnostics. Select **Install on blank virtual disk**
only after checking the empty target, then type the guest's fresh confirmation.
Return cancels. The installer checks the cache against its own manifest.
The live installer suppresses the virtio network driver so Subiquity uses
local media. The installed OS enables DHCP from its first boot. The installer uses the
verified cache to install packages and stage selected tools in the target
before shutdown. The operator key, per-instance setup, service activation and
health checks remain on the installed VM's first boot. Profiles selecting
Blood or Tailscale keep the original first-boot install because they need
the operator home or a separate online download. The ISO still performs a
full Ubuntu installation. It does not import the preinstalled QCOW2.

After a successful install and shutdown, enroll without either image.
Keep the whole state directory. Use this same command on subsequent boots.
Append `--kvm` to each launch for hardware acceleration.

```bash
python3 -m vm.installer --state "$lab/installation"
```

The installed guest enrolls the public key automatically. Use
[private SSH](#private-ssh-access) after setup. If setup fails, save the
console error privately. Keep the disk and retry without installer media.
The [qualification guide](qualification.md) tracks remaining installer checks.

## Start the clean disk directly

On Linux with Python, QEMU, qemu-img and OVMF, from the extracted source use

```bash
python3 vm/launch.py --base "$lab/out/$name.qcow2" --state "$lab/my-vm"
```

Keep the original base file unchanged at the same path. The launcher creates
an overlay, firmware variables and VM UUID in the private directory. Use a new
directory for each new guest. Append `--kvm` for hardware acceleration.
The cloud disk uses a single ext4 root. LVM snapshot commands apply only to
the separate installer layout.

## Package and start Docker

For a [preinstalled image](#use-a-preinstalled-image), use
`bin/orcaos-start` and skip this section. The following recipe builds the
thin source image manually. Keep each receipt and volume together on their
original engine. Resume older images that reject `--size` with the checkout
that built them.

For manual packaging, start with a fresh context containing only the
launcher, key helper and clean base.
The QEMU process must run on the Docker engine’s native Linux platform.
Use `linux/arm64` on Apple silicon and `linux/amd64` on x86-64. In both
cases QEMU runs the same x86-64 guest. For custom builds, match the
[guest size and container limits](#choose-the-guest-size). The container runs as UID
1000. The guest handles downloads on first boot.

```bash
cp vm/launch.py vm/keys.py "$lab/context/"
cp "$lab/out/$name.qcow2" "$lab/context/base.qcow2"
tag="orcaos:${rev:0:12}-amd64"
archive="$name.docker.tar.gz"
if [[ $platform == linux/arm64 ]]; then
  tag="$tag-runner-arm64"
  archive="$name.runner-arm64.docker.tar.gz"
fi
cat vm/runner.Dockerfile vm/runtime.Dockerfile | \
  docker build --provenance=false --platform "$platform" -t "$tag" -f - "$lab/context"
docker save "$tag" | gzip -n > "$lab/out/$archive"
artifacts=("$name.builder.tar.gz" "$name.qcow2" "$archive")
if [[ -f $lab/out/$name.iso ]]; then artifacts+=("$name.iso"); fi
(cd "$lab/out" && shasum -a 256 "${artifacts[@]}" > SHA256SUMS && shasum -a 256 -c SHA256SUMS)
docker load -i "$lab/out/$archive"
```

Build the portable `$name.docker.tar.gz` for amd64 users on a native
`linux/amd64` engine. The separate `$name.runner-arm64.docker.tar.gz`
requires a native ARM64 engine. To switch platforms, use the same verified
clean QCOW2 and matching launcher to build the runtime on the destination
engine. Never run the x86-64 container under emulation on an ARM host.
Keep locally generated archives private. For a downloaded Docker archive,
use the tag from the [release page](https://github.com/rolottr/orca-os/releases/tag/0.0.1a).
After `docker load`, set `lab` to the absolute workspace path, `rev=fc5f28bf3f63`
and `tag` to the loaded tag. Run the following commands in Bash from the
extracted installer kit (`cd "$lab/src"`) so Python can import `vm.keys`.

Run this block once per new guest. Keep the printed receipt path. Repeating
the block creates a different guest, even under the same account and revision.

```bash
guest=$(mktemp -d "$lab/guest.XXXXXXXX")
ssh-keygen -q -t ed25519 -N '' -C '' -f "$guest/identity"
volume="orcaos-$(id -u)-${rev:0:12}-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
docker volume create "$volume" > "$guest/volume"
printf 'Keep this receipt for restarts %s\n' "$guest/volume"
printf '%s\n' "$tag" > "$guest/tag"
```

For a managed guest, skip `ssh-keygen` and use the operator’s trusted
public key file below. The private key stays on the connecting host.
Keep Docker logging disabled and use a private, unrecorded terminal.
QEMU uses user-mode NAT through Docker’s bridge. Do not publish ports or
use host networking. Keep stdin attached across `sudo reboot`. After
`sudo poweroff` restart from this block with `guest` set to the directory
containing the saved receipt. Verify the volume exists so a missing disk
cannot silently be replaced.

```bash
set -euo pipefail
platform=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')
tag=$(cat "$guest/tag")
safe=(--platform "$platform" --pull=never --read-only --cap-drop ALL
      --security-opt no-new-privileges --pids-limit 128)
volume=$(cat "$guest/volume")
docker volume inspect "$volume" > /dev/null
public=$(python3 -B -c 'from pathlib import Path; import sys; from vm.keys import read_public; print(read_public(Path(sys.argv[1])))' "$guest/identity.pub")
run=(docker run --rm -it --name "$volume" --log-driver=none --network=bridge "${safe[@]}"
     -e "ORCAOS_PUBLIC_KEY=$public"
     --memory 18g --cpus 4 -v "$volume:/state")
"${run[@]}" "$tag"
```

For plain Minimal, use `--memory 10g --cpus 2` in the array above and
run `"${run[@]}" "$tag" --size minimal`. Keep the size arguments after
`"$tag"` when adding a cache or KVM.

**Optional cache for Docker.** If you built a private cache, replace just
the final command above for the first boot with this block. It streams the
verified file to a separate private volume with networking disabled for the
copy, preserving mode 0600 on the host. The runtime mounts it read-only.

```bash
docker volume create "$volume-cache"
expected=$(shasum -a 256 "$lab/out/$name.cache.iso" | cut -d' ' -f1)
docker run --rm -i --network=none "${safe[@]}" -v "$volume-cache:/state" --entrypoint /bin/sh "$tag" \
  -ec 'umask 077; set -C; cat > /state/cache.iso; chmod 0400 /state/cache.iso
       printf "%s  /state/cache.iso\n" "$1" | sha256sum -c -' sh "$expected" \
  < "$lab/out/$name.cache.iso"
"${run[@]}" -v "$volume-cache:/inputs:ro" "$tag" --cache /inputs/cache.iso
```

Only on native Linux x86-64 with KVM, add `--device=/dev/kvm --group-add "$(stat -c %g /dev/kvm)"`
before the image and `--kvm` after it. Never grant privileged mode. Named
volumes persist across container removal. Anyone controlling the Docker
daemon can access them. Keep one trusted operator per daemon.

Both the installer and the private cache may exceed a 2 GiB file limit.
For transport through a size-limited store, split the installer locally,
then reassemble in an empty directory and compare the original digest
before booting. Never upload the private cache.

```bash
mkdir "$lab/parts"
split -b 1073741824 "$lab/out/$name.iso" "$lab/parts/$name.iso.part-"
cat "$lab/parts/$name.iso.part-"* > "$lab/parts/$name.iso"
(cd "$lab/parts" && grep -F "  $name.iso" "$lab/out/SHA256SUMS" | shasum -a 256 -c -)
```

## Private SSH access

The [starter](../README.md#build-and-start-a-vm) opens the shell for you.
These instructions cover the manual launches above. Keep the console
running. The guest creates its own host key on first boot and prints its
SHA256 fingerprint. Open a second private terminal after `ORCAOS READY`.
On the first connection compare the fingerprint before accepting it.
Stop if it differs. Preserve the resulting `known` file for future boots.

**Direct QCOW2 and installer.** Each new state directory gets a separate
keypair by default. To use a managed key, add
`--public-key /private/operator.pub` on every launch, including installation.
Supply one plain OpenSSH Ed25519 public key. If port 2222 is busy, choose
another loopback port with `--ssh PORT` and match it below.

Set `state` to the same absolute state path as the launch command. Use
`$lab/installation` for the installer or `$lab/my-vm` for a direct disk.
Substitute the corresponding host private key path for a managed guest
and the selected username for a custom build.

```bash
state="$lab/my-vm"
ssh -F /dev/null -o IdentitiesOnly=yes -o IdentityAgent=none -o ForwardAgent=no \
  -o "UserKnownHostsFile=$state/guest/known" -o GlobalKnownHostsFile=/dev/null \
  -i "$state/guest/identity" -p 2222 orca@127.0.0.1
```

**Manual Docker.** Set `guest` to the private receipt directory. SSH
connects via the same local Docker engine without publishing any ports.

```bash
volume=$(cat "$guest/volume")
ssh -F /dev/null -o IdentitiesOnly=yes -o IdentityAgent=none -o ForwardAgent=no \
  -o "UserKnownHostsFile=$guest/known" -o GlobalKnownHostsFile=/dev/null \
  -o "ProxyCommand=docker exec -i $volume nc 127.0.0.1 2222" \
  -i "$guest/identity" orca@127.0.0.1
```

For unattended operation pin the guest host public key from the trusted
private serial stream (`ORCAOS SSH USER ssh-ed25519 …`) under a unique
`HostKeyAlias` and use `StrictHostKeyChecking=yes` with that known-hosts
file. Never accept an unverified network key. Keep all private keys and
guest state outside the source and build context. See [security](security.md).

## First boot and reuse

Passwords stay locked and the installed serial console provides no shell.
The VM creates its own machine ID, instance UUID and SSH host key.
On QCOW2 and Docker, an interruption just after `useradd` succeeds but
before the enrollment marker is written leaves an account that setup
cannot identify as its own. A retry refuses the existing user. Start a
fresh guest with a new state directory or volume in that case.

Without a supplied cache, a thin source-built QCOW2 or Docker guest checks DHCP, DNS,
trusted HTTPS and time before downloading inputs. Developer fetches all
pinned packages and vendor files (about 2 GiB). Minimal skips Bun, pnpm
and uv. Both profiles fetch shared inputs, including the private Node.js runtime
for the browser. The guest verifies each file’s digest before installation.

If a download stops, fix the connection or clock and reboot
the same guest to reuse verified inputs. An invalid supplied cache fails
setup. Replace it with a verified copy. Never substitute newer releases
if a pinned file is unavailable.

Wait for `ORCAOS READY` and use [private SSH](#private-ssh-access). Check the online CPU count with
`getconf _NPROCESSORS_ONLN` and usable RAM with `grep ^MemTotal: /proc/meminfo`.
Expect the count in the [size table](#choose-the-guest-size) and slightly
less RAM than the allocation because Linux reserves some memory.
Run `orcaos doctor --json` and `orca-ide status --json`.
A failed apply is incomplete. Check the console.
`ORCAOS INTERNET UNAVAILABLE` means setup could not confirm connectivity.
Use the [guest Internet checks](../README.md#check-internet-access-inside-the-guest)
before using the VM and after restart. A configured guest must also pass
doctor. Check the host connection, Docker bridge or QEMU user network if
DHCP, DNS, UTC time or verified HTTPS fails. Sign in only inside an authorized
guest with your own provider account. For Orca account sign-in or mobile
pairing, run `orcaos connect` as your regular guest user in the private
SSH terminal. Keep links and QR codes private. See [security](security.md).
On an enrolled QCOW2 or Docker guest, also check
`sudo journalctl -b -u orcaos-firstboot.service`. Try the [first project](../README.md#first-boot-and-reuse).
Use `sudo reboot` to test persistence and `sudo poweroff` to exit. Restart
with the same state and base. Once setup succeeds you can omit the cache.
Reconnect with the same SSH identity and check doctor again.
Never distribute generated images, initialized disks, EFI state, overlays,
volumes, console logs or the private cache.
