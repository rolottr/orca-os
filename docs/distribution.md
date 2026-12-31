# Build and run the amd64 and arm64 downloads

For the [0.0.4 Alpha downloads](https://github.com/rolottr/orca-os/releases/tag/0.0.4),
choose the installer kit and the disk, ISO or Docker archive for your profile and architecture,
then [start the download](#start-a-download). To build locally with tools already installed, use the **private preinstalled image** below.
For a custom installer
ISO, a portable source archive, a custom username or a thin disk without
bundled tools, follow [the manual source route](#build-the-portable-archive).
All guests require NAT and Internet access. The enrolled account and its
agents have passwordless guest sudo. Use one trust domain per VM.

## Start a download

Put the installer kit, `SHA256SUMS` and your QCOW2 disk or Docker archive in
one folder, unpack the kit into `kit/` as shown in the
[README](../README.md#install-the-alpha) and run the starter from that folder.

```sh
kit/bin/orcaos-start --download orcaos-<rev12>-amd64.docker.tar.gz
kit/bin/orcaos-start --download orcaos-<rev12>-amd64-minimal.qcow2 --name lab
```

The shared kit keeps its `-amd64.builder.tar.gz` name. For ARM64 Linux,
replace `amd64` in the disk or Docker archive name with `arm64` to use KVM
where available. During 0.0.2 development, one ARM64 Developer guest on Docker Desktop for Mac
reached `ORCAOS READY` in 805 seconds (about 13 minutes) under software
emulation. ARM64 Minimal, ISO and Linux KVM boots remain untested. For
hardware acceleration on Apple silicon use the separate
[Apple Virtualization setup](setup-by-hand.md).

The starter does the following, and stops with an explanation on any mismatch.

- **Checks the download.** It needs the original release file name, an
  installer kit with the same revision and a matching line in `SHA256SUMS`
  next to the file. Pass `--sums FILE` if the list is elsewhere.
- **Docker archive.** It checks the archive against the engine architecture
  and checks the engine's RAM and CPUs before import. On ARM64 use
  `arm64` for an ARM64 guest or `amd64.runner-arm64` for x86-64. The starter imports the archive with `docker load`,
  tags the image for this VM, creates an SSH key in the VM folder and a
  named volume for the disk, and runs the container with the profile’s
  limits: 4 CPUs and 18 GiB for Developer, 2 CPUs and 10 GiB for Minimal. It
  publishes no ports and reaches SSH through `docker exec` and `nc`. On
  Linux hosts with `/dev/kvm` matching the guest architecture, it passes
  `/dev/kvm` for hardware acceleration. On macOS Docker Desktop there is no
  `/dev/kvm` in the engine VM, so Docker/QEMU uses software emulation even
  for an ARM64 guest.
- **QCOW2 disk (Linux only).** It copies the verified disk to a read-only
  `base.qcow2` in the VM folder and runs `vm/launch.py` with the profile’s size
  and a free loopback SSH port. The launcher keeps the SSH key, overlay and
  firmware variables under `qemu/guest/`. The disk architecture must match
  the Linux host: install QEMU for x86-64, `qemu-img` and Ubuntu’s OVMF
  firmware for `amd64`, or QEMU for ARM64, `qemu-img` and Ubuntu’s AAVMF
  firmware (`qemu-system-arm qemu-utils qemu-efi-aarch64`) for `arm64`.
- **Opens the shell.** At `ORCAOS READY` it pins the host key printed on the
  private console and opens a shell as `orca`. After you leave the shell,
  Ctrl+C shuts the VM down cleanly. A second Ctrl+C stops it at once.

**Restart and reconnect.** Repeat the same command. The starter then reuses
the saved VM and never re-imports or re-checks the download. Without
`--download`, `bin/orcaos-start` restarts the Developer VM, `--profile minimal`
the Minimal VM and `--name NAME` a named VM. While a VM runs, the same command
in a second terminal opens another shell. If the download and the saved VM
come from different revisions, omit `--download` to reopen the saved VM or
choose a fresh `--name` for the download.

**Docker names and inspection.** A new `--name lab` VM uses `orcaos-vm-lab`
for its container, volume and image tag. Unnamed VMs use `orcaos-<uuid>`.
Existing VMs and restores keep their original names. A [release upgrade](../UPDATING.md#upgrade-to-a-new-version)
that replaces a named VM appends `.upgrade-<rev12>` to its Docker name so
the fallback keeps its storage and tag. Helpers for a named VM
append `.memory`, `.kvm` (when probed), `.init`, `.backup` or `.restore`.
Pass `--keep-containers` to retain the stopped containers for inspection
with `docker ps -a`. Before repeating the command, free the retained names
with `docker rename OLD NEW`. Leave the separate holder container in place.

**If the first start stops.** If the first start stops before the VM
exists, for example because the terminal closed while the image was
imported, repeat the same command. The retry never deletes, overwrites or
untags anything the stopped start left. It moves those files and folders,
unchanged, into a new private folder in the VM folder,
`~/.orcaos-PROFILE/set-aside-ID` (or `~/.orcaos-vm-NAME/set-aside-ID`),
tells you its path, and starts again. Once the VM works, delete that folder
yourself, for example with `rm -rf ~/.orcaos-minimal/set-aside-ID`. It can
be as large as the download.

The retry refuses instead, and changes nothing, when the VM folder holds
something the stopped start did not make, or when a Docker tag it needs
names another image or Docker cannot say which image it names. The message
names the path and gives a command to run: an `mv -n` command that moves
the path to a new name in your home folder, or for a tag, how to give that
image another name and free the tag. Run it, check what you moved, then
repeat the same command. If moving into the set-aside folder itself fails
halfway, the starter stops at once and lists where every file now is;
nothing is moved back or deleted.

Every first start, not only a retry, checks the release's Docker tag before
it imports the archive: it reuses the tag when it already names the image
in the archive, and refuses, changing nothing, when it names another image.
The starter also refuses extra archive tags and checks the resulting image
ID. Avoid concurrent imports. Docker cannot reserve a free tag, so if it
reports displacing an image the starter prints the old ID and how to tag it.

**A downloaded ISO.** The release splits each ISO into 1 GiB
`.iso.part-*` files and lists them in `SHA256SUMS` with `NAME.iso.sha256`,
which holds the digest of the whole ISO. Download all parts and the
`.sha256` file into the folder, check them, join them and check the result
under its exact name:

```sh
kit/tools/verify-release .
name=orcaos-<rev12>-amd64          # orcaos-<rev12>-amd64-minimal for Minimal
arch=amd64                         # arm64 for an arm64 ISO
size=developer                     # minimal for a Minimal ISO
state="$HOME/orcaos-installation"  # the installed VM lives here; keep it
cat "$name.iso.part-"* > "$name.iso"
shasum -a 256 -c "$name.iso.sha256"
kit/tools/verify-release .
```

Both checks must pass. The second `verify-release` also checks the joined
ISO against `$name.iso.sha256`. `bin/orcaos-start` takes only Docker and
QCOW2 files, so boot the ISO from the kit on Linux with QEMU, OVMF (AAVMF
for arm64), curl and `xorriso`. The installer prepares its private cache
from the kit's lock files on the first run, which needs about 5 GiB:

```sh
iso="$PWD/$name.iso"
(cd kit && python3 -m vm.installer --arch "$arch" --size "$size" --state "$state" --media "$iso")
```

The installer menu works as in the
[installer steps](#boot-the-installer-as-optical-media-or-virtual-usb).
`--size` matters: without it the guest boots as Developer. After the
install shuts down, boot the installed VM without the ISO from the same
folder, with the same `arch` and `state`. Use this command on every later
boot; the size is saved with the guest:

```sh
(cd kit && python3 -m vm.installer --arch "$arch" --state "$state")
```

For Proxmox and other hypervisors, see [the installer ISO](hypervisors.md#installer-iso).

**What to keep.** The VM folder, `~/.orcaos-developer/`, `~/.orcaos-minimal/`
or `~/.orcaos-vm-NAME/`, holds the SSH key, the pinned host key and receipts.
For QCOW2 it also holds the disk. A Docker VM also needs its image tag and
named volume on the same engine.
Keep the downloaded Docker archive too, or a backup: it reloads the image
after a Docker prune.

## Start a QCOW2 download from inside a container

Use this when the Linux amd64 login can run Docker but cannot open KVM.
Use a trusted local Linux amd64 image with Python 3.9+, OpenSSH client,
QEMU for x86-64, `qemu-img`, OVMF and a passwd entry for UID 1000. Allow
4 CPUs and 18 GiB free for Developer. On the host, start in the download
folder with the verified kit unpacked in `kit/`, the QCOW2 and `SHA256SUMS`
readable by UID 1000. The example uses a login with UID and GID 1000.
Otherwise have the host owner prepare the private state directory for
1000:1000. Substitute your image and SSH host alias below.

Your workstation key authenticates only to the Docker host. The starter
creates its own Ed25519 keypair in `/state/.orcaos-vm-lab/qemu/guest/`
and enrolls its public key. It pins the host key from the private console
in `known` there before opening SSH. Keep the whole state folder private.
The commands use the saved key and pin, with no published ports or agent
forwarding. The noninteractive example calls the kit's attachment helper
because the starter itself requires a terminal.

```sh
# On the Docker host, outside Git, with the state directory outside the downloads.
image=local/orcaos-qemu:latest
state="$HOME/orcaos-dev-state"
test -d "$state" || mkdir -m 700 "$state"
rev12=$(cut -c1-12 kit/REVISION)
docker run --name orcaos-dev -it --init --stop-timeout 130 --log-driver none \
  --user 1000:1000 --device /dev/kvm --group-add "$(stat -c %g /dev/kvm)" \
  --network bridge --env HOME=/state --workdir /downloads/kit \
  --mount "type=bind,src=$state,dst=/state" \
  --mount "type=bind,src=$PWD,dst=/downloads,readonly" \
  --entrypoint /downloads/kit/bin/orcaos-start "$image" \
  --name lab --download "/downloads/orcaos-$rev12-amd64.qcow2"
# Watch for "OrcaOS using KVM hardware acceleration" and "ORCAOS READY".
# In the guest type exit. At "Waiting for shutdown or reboot", press Ctrl-P
# then Ctrl-Q to detach and leave the VM running.

# From the workstation, send commands to guest SSH over standard input/output.
printf 'uname -m\norcaos doctor\n' | ssh -aT docker-host \
  'docker exec -i --user 1000:1000 --workdir /downloads/kit orcaos-dev python3 -B -c "import sys; from pathlib import Path; from vm.downloads import direct_attach; sys.exit(direct_attach(Path(sys.argv[1])))" /state/.orcaos-vm-lab'

# Reattach from the workstation. Use exit to leave it running again.
ssh -at docker-host 'docker exec -it --user 1000:1000 orcaos-dev /downloads/kit/bin/orcaos-start --name lab'
# To stop cleanly, type sudo poweroff inside the guest shell instead of exit.
# Later, on the Docker host, restart the stopped VM with docker start -ai orcaos-dev.
```

If you replace the container, mount the same state at `/state` again.
Keep the kit and download folder in place for the commands above.

## Back up and restore a VM

Shut the VM down first with `sudo poweroff` in the guest. Then, on the host,
pass the same `--name` or `--profile minimal` you use to start it, and a new
folder:

```sh
kit/bin/orcaos-start --backup ~/orcaos-backups/2026-12-30
kit/bin/orcaos-start --profile minimal --backup ~/orcaos-backups/minimal-2026-12-30
```

The backup folder is private (mode 0700) and holds a `manifest.json` with the
SHA-256 of every file. Every file is read back and compared after it is
written, so a short write or a full disk fails the backup instead of
saving a damaged copy.

- **Docker VM.** The VM's receipt, SSH key and pinned host key, the guest
  folder from the named volume as `volume.tar` and the image as `image.tar`.
  Expect about the size of the image plus the disk.
- **QCOW2 VM.** The receipt, the read-only base disk and the launcher's
  guest folder: the overlay with your work, the firmware variables, the UUID
  and keys. Sparse disks stay sparse on Linux.

A backup fails, and leaves no folder, when the VM is open (including a QEMU
launcher that outlived its terminal), when a file of the VM is missing, when
the Docker volume is missing or belongs to another VM, or when the guest
folder in the volume is incomplete or names another VM.

A hash only proves that a copy matches what was read, and an empty disk
matches its own hash. So backup, restore and every VM start also run a
preliminary structural check of the guest disk and the UEFI variable file:
the disk must be a QCOW2 overlay of the VM's base image whose header, tables
and clusters lie inside the file, and the variable file an OVMF variable
store of full length. The check rejects truncated snapshot entries and data
clusters overlapping the refcount table. This catches an empty file and the common cut-short
files, not every one: a disk cut where no table or cluster it checks lies
beyond the cut can pass. What it catches fails the backup, is refused by a
restore before anything is imported, and stops the launcher before QEMU
starts. It is not a consistency check: a disk with
overlapping or inconsistent tables can pass it, and only `qemu-img check` on
a stopped disk examines those. Keep more than one backup.

The backup contains the VM's private SSH key and everything in the guest,
including any signed-in sessions. Store it like the VM itself. The hashes in
`manifest.json` detect damage but do not prove who made the backup. Restore
only backups you made or received from someone you trust.

To restore, use the backup folder. The starter checks that it holds exactly
the expected files, as regular files without links, copies them into a
private folder inside the new VM folder and verifies the copies. It restores
only from those copies, then recreates the VM under its original name, or
under `--name NAME`. A Docker restore needs free space for one extra copy of
the backup while it runs:

```sh
kit/bin/orcaos-start --restore ~/orcaos-backups/2026-12-30
kit/bin/orcaos-start --restore ~/orcaos-backups/2026-12-30 --name lab
```

A Docker restore needs an engine of the same platform (`linux/amd64` or
`linux/arm64`). It loads the image, creates a new volume and fills it. A
QCOW2 restore runs on a Linux host with QEMU. When restored to another folder
it points the overlay at the new base disk with `qemu-img rebase -u`. A
restore never replaces a VM: it needs an empty VM folder and, for Docker,
refuses a volume that already exists on the engine. If the restore fails
after it created the volume, it leaves the volume as it is. The receipt
`guest.json` is written last, so the starter never uses a half-restored VM.
If a restore stops abruptly, for example because the terminal closed,
repeat the same command. The retry never deletes or overwrites what the
stopped restore left. It moves those files and folders, unchanged, into a
new private folder `set-aside-ID` in the VM folder, tells you its path, and
restores again. Delete that folder yourself once the restored VM works. It
can be as large as the backup. It refuses instead, changing nothing, when
the VM folder holds something the restore did not make, and names the path
and the `mv -n` command that moves it aside.

A Docker restore never removes or reuses a Docker volume. If the volume's
restore label matches the unfinished attempt in `restoring.json`, the retry
leaves it untouched and uses a new volume with a suffix such as `.retry-1`.
The set-aside folder keeps the old volume name and `guest.json` records the
new one. Check either with `docker volume inspect NAME`. An unrecognized
volume still stops the restore. Before anything is
set aside or imported, and again just before tagging, a Docker restore
checks the VM's image tag: it reuses a tag that names the backup's image
and refuses, changing nothing, when the tag names another image or Docker
cannot say which image it names. If the restore stopped after its last
step, the retry says so and gives the command that starts the VM; that
start moves the restore's leftover record into a set-aside folder before
the VM runs.
A Minimal backup restores only as Minimal (`--profile minimal`) or under
`--name`, and a Developer backup only as Developer or under `--name`. Two
running copies of one VM would share its identity and SSH key, so restore a
copy only after the original is gone, for example on a new host or after a
lost volume. A Docker restore names its volume after the VM, also with
`--name`, so it refuses to run while the original's volume is still on the
same engine: restore on another engine, or after the original VM and its
volume are gone. Then start it with the usual command.

If the Docker volume is lost but the VM folder is still there, move the
folder aside, restore, and delete the old folder once the restored VM works:

```sh
mv ~/.orcaos-minimal ~/.orcaos-minimal.lost
kit/bin/orcaos-start --restore ~/orcaos-backups/minimal-2026-12-30
kit/bin/orcaos-start --profile minimal
```

### Docker prunes

The starter keeps a stopped container, `orcaos-<uuid>-keep` or
`orcaos-vm-NAME.keep`, that is never
started. Because it uses the VM's image and volume, `docker image prune -a`
and `docker volume prune -a` leave them alone, and `docker volume rm` refuses
to delete the volume. Leave this container in place.

If a container with that name exists but uses another image or volume, the
starter stops and asks you to check and remove it.

`docker container prune` and `docker system prune` remove that container.
After that:

- If only the image is gone, the volume with your work is unchanged. Repeat
  the start command with `--download FILE` for the original archive, or keep
  the local `bin/orcaos-build` folder for a preinstalled build (or pass it
  with `--image`). The starter reloads the image, checks that its ID matches
  the VM's receipt and starts the VM. The next start creates the holder
  again. A download is checked against the name and digest the VM recorded
  when it was created, so an archive from an older release still reloads
  with a newer kit and needs no `SHA256SUMS`. The VM keeps its original
  image: a newer kit does not update the guest, its launcher or its
  features.
- If the volume is gone too, for example after
  `docker system prune -a --volumes` or `docker volume prune -a`, the guest
  disk is lost. Move the VM folder aside and restore it from a backup with
  `--restore`, as shown above.

To delete a Docker VM on purpose, check the names in `guest.json` first.
Remove the VM's retained containers, holder, volume, image tag and VM folder.

## Use a preinstalled image

Follow the [host requirements](../README.md#build-and-start-a-vm). Use a
clean, reviewed Git checkout and a local Linux Docker engine with Buildx.
Developer on `amd64` is the default. The native container architecture can
be ARM64 or amd64. Pass `--arch arm64` to both `bin/orcaos-build` and
`bin/orcaos-start` on a `linux/arm64` engine to build and run a native
ARM64 guest.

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
clean commit and start with a fresh `--name`. Never repoint an existing guest
at another build. Creating a VM needs the clean checkout that matches the
build. Restarting it doesn’t: the starter trusts the receipt saved in the VM
folder and checks the Docker image, its labels and the volume against it.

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
QEMU and firmware. It installs every runner package from signed indexes
of a dated Ubuntu snapshot, so later archive updates cannot remove the
pinned QEMU and firmware builds.
Keep the inventory. The guest starts from a Canonical-signed checksum list
and a pinned cloud disk. Locked package archives come from signed Ubuntu
indexes. Vendor assurance varies by pin, as described in [security](security.md).
The builder streams the reviewed export and matching inputs to a temporary
Docker volume. It runs the factory without a network or host devices in a
non-root container with capabilities dropped. A temporary build VM copies the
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
and retry after correcting an interruption. Legacy Developer state from
before saved receipts can resume with its original runtime. Keep its
original checkout for recovery. A backup of such a VM restores into the
Developer folder or, with `--name NAME`, into a named one, and starts there.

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
below use 4 vCPUs, 16 GiB RAM plus host overhead, and a 64 GiB growable
disk. Use a current RTC and, for x86-64, SSE4.2. The Docker
engine must run Linux natively on amd64 or ARM64.
The launcher uses KVM automatically when `/dev/kvm` is usable, which needs a
Linux host matching the guest architecture (`x86-64` for `amd64`, `ARM64` for
`arm64`) with working virtualization and permission on `/dev/kvm`.
Otherwise it prints that it is using software emulation, which is several
times slower. On macOS Docker Desktop, the Linux engine VM has no `/dev/kvm`,
so Docker/QEMU uses software emulation even for an `arm64` guest.
Pass `--arch arm64` to `vm.distribute`, `vm.installer`
or `vm/launch.py` (when the base disk is not already marked for `arm64`), and
`--build-arg ORCAOS_ARCH=arm64` when packaging an `arm64` Docker runtime. `--accel kvm` refuses to start without KVM and `--accel tcg`
always emulates. Under emulation the guest waits longer before it gives up:
3 minutes instead of 1 for DHCP and for Internet checks on first boot,
three times longer for each HTTPS probe, 5 minutes per skills install
attempt and 10 minutes instead of 3 for Orca Server to answer.
Native Linux launches below require QEMU with a `user` network backend,
qemu-img and the Ubuntu OVMF layout with both `/usr/share/OVMF/OVMF_CODE_4M.fd` and
`/usr/share/OVMF/OVMF_VARS_4M.fd`. Use the Docker image where these paths
are unavailable.

From a clean checkout of the reviewed commit, use a private path without
commas. Run the sections in order in one Bash shell. Set `preset` to
`developer` or `minimal`. File names and Docker tags follow from the revision
and the profile, as `python3 -B -m vm.release names` prints them.
`tools/export` gives the same bytes for the same commit, so two builders
can compare the builder archive digests before they build.

```bash
set -euo pipefail
umask 077
lab=$(mktemp -d "$HOME/orcaos.XXXXXXXX")
mkdir "$lab"/{src,out,inputs,context}
rev=$(git rev-parse --verify HEAD)
preset=developer                  # or minimal
arch=amd64                        # or arm64
names=$(python3 -B -m vm.release names "$rev" "$preset" "linux/$arch" "$arch")
read -r name kit _ _ <<< "$names"
tools/export "$lab/out/$kit" > "$lab/builder.sha256"
(cd "$lab/out" && shasum -a 256 -c "$lab/builder.sha256")
tar -xzf "$lab/out/$kit" -C "$lab/src"
cd "$lab/src"
test "$(cat REVISION)" = "$rev"
python3 -B -m unittest discover -t . -s tests
python3 -IB bin/orcaos plan --arch "$arch" --profile "profiles/$preset.json"
```

The unit tests fail throughout when their temporary folder is inside a Git
checkout, because the starter refuses VM folders there. If `TMPDIR` points
into one, run them with `TMPDIR=$(mktemp -d /tmp/orcaos-tests.XXXXXX)`.

`$name` is `orcaos-<rev12>-<arch>` for Developer and
`orcaos-<rev12>-<arch>-minimal` for Minimal. The disk is `$name.qcow2` and the
ISO `$name.iso`. The kit `$kit` and the optional private cache are the same
for both profiles.

The version is the first 12 digits of the source commit. For an archive
transfer, verify the expected full revision and digest independently before
extracting. See the [complete source verification procedure](qualification.md).
The dependency manifest comprises [Ubuntu media](../locks/media.json),
[cloud images](../locks/images.json), [packages](../locks/amd64/apt.json)
with their [archive snapshot ID](../locks/amd64/apt-snapshot.json) and
[planning index](../locks/amd64/apt-index.json),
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
fetch download --arch "$arch"
offline cat /usr/share/orcaos-tools.tsv > "$lab/packages.tsv"
offline python3 -m vm.distribute iso --arch "$arch" --profile "profiles/$preset.json"
offline python3 -m vm.distribute disk --arch "$arch" --profile "profiles/$preset.json"
offline qemu-img check -f qcow2 "/out/$name.qcow2"
```

For an ISO-only build, splitting and reassembly still require `SHA256SUMS`
even when you skip Docker runtime packaging. In a fresh workspace replace
the `iso` line above with these commands and skip the disk steps.

```bash
offline python3 -m vm.distribute iso --arch "$arch" --profile "profiles/$preset.json" > "$lab/out/SHA256SUMS"
(cd "$lab/out" && shasum -a 256 -c SHA256SUMS)
```

For personalization, add the same `--user tester` to both `iso` and `disk`
in a fresh output directory. Review the selected plan
first. Keep customized builds separate from the generic artifacts.

### Choose the guest size

The disk build names an internal QCOW2 snapshot after the profile size, for
example `orcaos-size-minimal-8192` for plain Minimal (see `qemu-img snapshot -l`). Guests never
start from it. `vm/launch.py` reads it on the first boot of a new guest and
saves the size as `size.json` in the guest state. Later boots reuse the saved
size. An explicit `--size` or `--memory` takes precedence and is saved too.
The ISO and installer cannot carry the size, so pass `--size minimal` to the
first `vm.installer` command. Disks from 0.0.1a and older carry no size.
Started directly by this `vm/launch.py`, such a disk defaults to Developer
until you pass `--size` once, which is then saved. A Docker image from
0.0.1a or older runs its own older launcher inside the container. That
launcher defaults to Developer and saves no size, so pass `--size minimal`
on every run of such an image. `bin/orcaos-start` passes the size on every
start itself. It uses the profile size, or a local build's own size, unless
you give `--memory GIB` once on a stopped VM, for example `--memory 12` for
Minimal with the desktop or Docker. It saves that value in the VM folder
only after the resource checks pass, uses it on later starts, and keeps it
in backups and upgrades. For Docker, put options after the image name. This changes only the VM resources. The build
determines the installed tools.

| Build | Guest | Launcher arguments (recorded builds need none) | Docker limits before the image name |
| --- | --- | --- | --- |
| Developer | 4 vCPUs, 16 GiB | `--size developer` | `--cpus 4 --memory 18g` |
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
fetch acquire --arch "$arch"
offline python3 -m vm.distribute cache --arch "$arch" > "$lab/cache.sha256"
(cd "$lab/out" && shasum -a 256 -c "$lab/cache.sha256")
cache="orcaos-${rev:0:12}-$arch.cache.iso"
```

Append `--cache "$lab/out/$cache"` to the initial optical, USB or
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
python3 -m vm.installer --arch "$arch" --state "$lab/installation" --media "$lab/out/$name.iso"
```

For a virtual USB drive, make a verified image file and run

```bash
sum=$(shasum -a 256 "$lab/out/$name.iso" | cut -d' ' -f1)
offline stick/flash.sh "/out/$name.iso" --scratch /out --sha256 "$sum" --image-file usb.img
cmp "$lab/out/$name.iso" "$lab/out/usb.img"
python3 -m vm.installer --arch "$arch" --state "$lab/installation" --media "$lab/out/usb.img" --usb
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
KVM is used automatically when available.

```bash
python3 -m vm.installer --arch "$arch" --state "$lab/installation"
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
an overlay, firmware variables and VM UUID in the private directory.

**Stopping from the host.** Prefer `sudo poweroff` in the guest. The
launcher stays in charge of QEMU and listens on a private QMP socket,
`qmp.sock`, in the guest state. On SIGTERM or SIGINT, for example
`kill PID` from another terminal, `docker stop`, Docker Desktop's Stop
button or Ctrl+C in `bin/orcaos-start`, it presses the virtual power
button and waits up to 90 seconds for the guest to shut down. A second
signal or the timeout stops QEMU at once and the launcher then exits with
a failure status. SIGHUP, for example from a closed terminal, counts as a
signal too, and a lost terminal or output pipe never stops the shutdown.
QEMU runs in its own process group, which a forced stop ends as a whole:
TERM to the group, then KILL to any member still running once QEMU has
exited or after 10 seconds, and the launcher waits until none is left.
On Linux QEMU also stops if the launcher is killed, and the launcher that
`bin/orcaos-start` runs shuts the guest down if the starter is killed. Change the wait with
`--stop-timeout SECONDS`. Docker sends SIGKILL after its own stop timeout,
which defaults to 10 seconds, so start containers with `--stop-timeout 120`
(the starter does this) or use `docker stop -t 120`. Ctrl+C typed in the
direct QEMU console goes to the guest serial line, not to the launcher.
Images from 0.0.1a and older run QEMU without this supervisor, so stopping
them from the host still ends QEMU without a guest shutdown. Use a new
directory for each new guest. KVM is used automatically when available.
The cloud disk uses a single ext4 root. LVM snapshot commands apply only to
the separate installer layout.

## Package and start Docker

For a [preinstalled image](#use-a-preinstalled-image) or a
[download](#start-a-download), use `bin/orcaos-start` and skip this section.
`bin/orcaos-start --download "$lab/out/$archive"` also starts an archive you
package below, because `SHA256SUMS` sits next to it. The manual guest commands
further down are needed only to attach an optional cache. The following recipe
builds the thin source image manually. Keep each receipt and volume together on their
original engine. Resume older images that reject `--size` with the checkout
that built them.

For manual packaging, start with a fresh context containing only the
launcher, QEMU builder, firmware lock, key and disk check helpers and clean base.
The QEMU process must run on the Docker engine’s native Linux platform.
Use `linux/arm64` on Apple silicon and `linux/amd64` on x86-64. An ARM64
guest needs an ARM64 engine. For custom builds, match the
[guest size and container limits](#choose-the-guest-size). The container runs as UID
1000. The guest handles downloads on first boot.

```bash
cp vm/launch.py vm/qemu.py vm/firmware.lock vm/keys.py vm/diskcheck.py "$lab/context/"
cp "$lab/out/$name.qcow2" "$lab/context/base.qcow2"
names=$(python3 -B -m vm.release names "$rev" "$preset" "$platform" "$arch")
read -r _ _ archive tag <<< "$names"
cat vm/runner.Dockerfile vm/runtime.Dockerfile | \
  docker build --build-arg ORCAOS_ARCH="$arch" --provenance=false --platform "$platform" -t "$tag" -f - "$lab/context"
docker save "$tag" | gzip -n > "$lab/out/$archive"
artifacts=("$kit" "$name.qcow2" "$archive")
if [[ -f $lab/out/$name.iso ]]; then artifacts+=("$name.iso"); fi
(cd "$lab/out" && shasum -a 256 "${artifacts[@]}" > SHA256SUMS && shasum -a 256 -c SHA256SUMS)
docker load -i "$lab/out/$archive"
```

This `SHA256SUMS` is for your own test build. A release folder is
prepared with `tools/release-files` instead (see [releasing](releasing.md)).

For matching architectures the tag is `orcaos:<rev12>-<arch>` for Developer or
`orcaos:<rev12>-<arch>-minimal` for Minimal, and the archive is
`$name.docker.tar.gz`. Only an amd64 guest on an ARM64 engine adds
`-runner-arm64` to the tag and uses `$name.runner-arm64.docker.tar.gz`.
The starter reads the profile
and platform from these names, so keep them. Build the portable
`$name.docker.tar.gz` for amd64 users on a native `linux/amd64` engine. The
separate `$name.runner-arm64.docker.tar.gz` requires a native ARM64 engine. To switch platforms, use the same verified
clean QCOW2 and matching launcher to build the runtime on the destination
engine. Never run the x86-64 container under emulation on an ARM host.
Keep locally generated archives private. For a downloaded Docker archive,
check it with `tools/verify-release` first. After `docker load`, set `lab`
to the absolute workspace path, `rev` to the 12-character revision in the
archive's file name and `tag` to the tag `docker load` printed. It matches
the tag `python3 -B -m vm.release names "$rev" PRESET PLATFORM ARCH` prints for
the profile and engine in the file name. Run the following commands in Bash from the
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
     --stop-timeout 120 -e "ORCAOS_PUBLIC_KEY=$public"
     --memory 18g --cpus 4 -v "$volume:/state")
"${run[@]}" "$tag"
```

For plain Minimal, use `--memory 10g --cpus 2` in the array above. The
image records its size, so the guest starts at 2 vCPUs and 8 GiB. A
Minimal image from 0.0.1a or older records no size, and its own older
launcher neither reads nor saves one. Start it with
`"${run[@]}" "$tag" --size minimal` on every run, including after
`sudo poweroff`; without the option it starts as Developer. Keep guest
options after `"$tag"` when adding a cache.

**Optional cache for Docker.** If you built a private cache, replace just
the final command above for the first boot with this block. It streams the
verified file to a separate private volume with networking disabled for the
copy, preserving mode 0600 on the host. The runtime mounts it read-only.

```bash
docker volume create "$volume-cache"
expected=$(shasum -a 256 "$lab/out/$cache" | cut -d' ' -f1)
docker run --rm -i --network=none "${safe[@]}" -v "$volume-cache:/state" --entrypoint /bin/sh "$tag" \
  -ec 'umask 077; set -C; cat > /state/cache.iso; chmod 0400 /state/cache.iso
       printf "%s  /state/cache.iso\n" "$1" | sha256sum -c -' sh "$expected" \
  < "$lab/out/$cache"
"${run[@]}" -v "$volume-cache:/inputs:ro" "$tag" --cache /inputs/cache.iso
```

On Linux with KVM and matching guest and host architectures, add `--device=/dev/kvm --group-add "$(stat -c %g /dev/kvm)"`
before the image. The launcher then uses KVM automatically. `bin/orcaos-start`
adds these options itself when a quick probe shows the engine can use them.
Never grant privileged mode. Named
volumes persist across container removal. Anyone controlling the Docker
daemon can access them. Keep one trusted operator per daemon.

Both the installer and the private cache may exceed a 2 GiB file limit.
For transport through a size-limited store, record the whole-ISO digest,
split the installer locally, then join the parts in an empty directory and
check the joined file under its exact name before booting. Never upload the
private cache. For a release, `tools/release-files` does the split and
writes the digest file.

```bash
mkdir "$lab/parts" "$lab/joined"
(cd "$lab/out" && shasum -a 256 "$name.iso" > "$lab/parts/$name.iso.sha256")
split -b 1073741824 "$lab/out/$name.iso" "$lab/parts/$name.iso.part-"
cat "$lab/parts/$name.iso.part-"* > "$lab/joined/$name.iso"
(cd "$lab/joined" && shasum -a 256 -c "$lab/parts/$name.iso.sha256")
```

## Private SSH access

The [starter](#start-a-download) opens the shell for you, for downloads and
local builds alike. These instructions cover only the manual launches above. Keep the console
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

Without a supplied cache, a thin QCOW2 or Docker guest first asks APT which
locked packages its profile installs, using the control fields in
`locks/amd64/apt-index.json`. It then checks DHCP, DNS, trusted HTTPS and time
and downloads only those archives and the profile’s own tools. Minimal skips
the Developer tools and every optional module. `sudo orcaos add MODULE` later
downloads what that module needs, with the same locked SHA-256 checks, so the
VM needs Internet access then too. The guest verifies each file’s digest
before installation.

**If setup fails.** The console prints `ORCAOS SETUP FAILED while STEP:`
with the reason. A failed download names every URL it tried. Setup then
waits on the same console, which still offers no shell or login. Type
`d` and Enter for details and hints, `r` to retry at once or `p` to power
off. Without an answer the guest powers off after 10 minutes. Starting it
again with the same command and state also retries. Finished downloads and
the disk are kept. The bin/orcaos-start window shows the failure but cannot
answer, so press Ctrl+C there to shut the guest down and repeat the same command. Each failure
is appended to `/var/lib/orcaos/setup-failures.log` (root only) for a later
SSH session. SSH stays closed until setup finishes.

If a download stops, fix the connection or clock and retry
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
After an earlier failed attempt, check
`sudo cat /var/lib/orcaos/setup-failures.log`. Try the [first project](../README.md#first-boot-and-reuse).
Use `sudo reboot` to test persistence and `sudo poweroff` to exit. Restart
with the same state and base. Once setup succeeds you can omit the cache.
Reconnect with the same SSH identity and check doctor again.
Never distribute generated images, initialized disks, EFI state, overlays,
volumes, console logs or the private cache.
