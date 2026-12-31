# Virtual installation media

For normal amd64 setup, the [installer launcher](../docs/distribution.md#boot-the-installer-as-optical-media-or-virtual-usb) prepares the matching private cache and attaches it read-only.

For the separate **Install on another hypervisor (blank disk)** menu entry,
follow the [two-CD setup](../docs/hypervisors.md#installer-iso). The checks
below for the runner's virtio serial apply to the bundled launcher.

Run the build and regular-file writer only in a private tool container as described in [qualification](../docs/qualification.md). The builder checks Canonical's signed release sums, the pinned ISO digest and the minimized installation source, then replays EFI boot entries. The default menu runs diagnostics and refuses installation. The manual path accepts only the runner's solitary blank virtio target. It reads all target bytes before and after the fresh typed confirmation. A signature, partition or arbitrary nonzero byte blocks installation. Keep the virtio NAT device attached during installation and subsequent boots. The live installer suppresses its network driver to prevent mirror downloads. The installed VM uses DHCP and has separate root and home LVs and an EFI partition. After installation, boot the same state without media for [private SSH access](../docs/distribution.md#private-ssh-access). Keep the original host keypair. Serial login is disabled. Check [guest Internet access](../README.md#check-internet-access-inside-the-guest) before use. Keep a stopped disk and matching firmware backup before any test.

For a root-only recovery rehearsal use `sudo orcaos snapshot create`, check `sudo orcaos snapshot status`, then use `sudo orcaos snapshot merge --confirm SNAPSHOT_UUID` only in the same guest. The merge occurs on the next activation. A missing, changed or nearly full snapshot must stop the rehearsal. Detached home, boot files, EFI and post-checkpoint application changes need separate backup. Check a sentinel under home after boot and recover from the intact newer clone if anything is missing. This path is unqualified.

The writer accepts only a new regular filename inside a private directory. No real-device writer is provided. Any future physical design must separately recheck system-disk exclusion, capacity, removable status, stable controller and serial identity, holders, mounts and signatures right before a fresh explicit authorization, then verify the complete readback. This project grants no authorization for that work.
