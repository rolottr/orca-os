# Set up a private VM (native Apple silicon with Apple Virtualization)

This guide uses Apple's Virtualization framework (`vm/boot.swift` and
`bin/orcaos-vm`) for hardware-accelerated ARM64 guests on Apple silicon.
For the [ARM64 downloads](distribution.md#start-a-download), use
`bin/orcaos-start --download` with the QCOW2 on ARM64 Linux or the Docker
archive on an ARM64 engine. Linux can use KVM. Docker Desktop for Mac
emulates the guest in software. One ARM64 Developer start took about
13 minutes. ARM64 Minimal, ISO and Linux KVM boots remain untested.

Follow [qualification](qualification.md) through the offline input build (using `arches=(arm64)` to prepare only ARM64 inputs). This route does not use the Ubuntu live-server ISO that the download block also fetches: only `vm/distribute.py`, for installer ISO builds, reads it. To skip that 2.9 GiB download, leave out the loop's last six lines, from `live = dest/arch` to the ISO `fetch`. For this Apple silicon example, prepare the [native helper](qualification.md#native-arm64) and use the same `SRC`, `LAB`, `ORCAOS_HOME` and `ORCAOS_IMAGES` in both terminals. Use a new VM ID and private output path. The wizard requires a terminal and only saves the profile on the host. Review the plan before creating the VM.

```bash
cd "$SRC"
bin/orcaos install --arch arm64 --output "$LAB/intent.json"
bin/orcaos plan --arch arm64 --profile "$LAB/intent.json"
```

After review, run `bin/orcaos-vm create manual --profile "$LAB/intent.json" --arch arm64` and `bin/orcaos-vm start manual`. When the first terminal shows `ORCAOS READY` and the private shell command, run `bin/orcaos-vm ssh manual` from the extracted source in the second terminal. The launcher pins the guest host key from its private serial stream. Keep the profile outside the source directory. Use the [Linux runner](qualification.md#linux-replay-after-review) for the automated QEMU scenarios.

For managed access, add `--public-key /private/operator.pub` to create and `--identity /private/operator` to ssh. Use one trusted OpenSSH Ed25519 public key per guest. Keep the private key on the connecting host. For local access the launcher creates and reuses the keypair automatically.

Require a healthy doctor result and run the [Internet checks](../README.md#check-internet-access-inside-the-guest) inside the VM. Repeat after detaching the seed and restarting. The wizard always selects NAT. Rebuild the helper and create a fresh VM if you have an older offline profile. The serial console is for diagnostics. Leave SSH with `exit`. Check `sudo -k` then `sudo -n id -u` in a fresh managed terminal and expect 0.

In the guest, use `orcaos profile export --output replay` to save the profile, inventory and locks in a new directory. Compare `orcaos plan --profile replay/profile.json` with the saved resolution. Package and vendor selections can differ across architectures. Close managed sessions before making changes from the private SSH shell. Run `sudo orcaos install` for interactive changes or `sudo orcaos apply --profile replay/profile.json` to replay the reviewed guest profile. Discard and rebuild legacy installations after independently verifying backups.

Before package changes take a [stopped checkpoint](../UPDATING.md). Check `orcaos list` and `orcaos doctor --json` before and after commands such as `sudo orcaos add go` or `sudo orcaos remove go`. Removing tools retains caches and shared dependencies. Blood installs under the operator's own `.blood` directory and requires x86-64-v3 or ARM64 dot product and LSE support. Reconcile a different default manually. See [guest workflows](daily-use.md) for optional services.
