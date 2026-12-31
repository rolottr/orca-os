# Import OrcaOS into a hypervisor

These recipes follow the linked documentation. They have unit coverage
for guest detection and key enrollment, with no boot test on these hosts.
Use a verified QCOW2, ISO and matching installer kit built from this
revision or later. The 0.0.1b downloads predate this feature.
See [Proxmox VE](proxmox.md) for `qm` commands.

Use UEFI, persistent firmware variables, one DHCP Ethernet adapter with
outbound Internet and a serial console at 115200 baud. Match the image
architecture and expose the host CPU features (including SSE4.2 on x86).
Allocate **2 vCPUs and 8 GiB for Minimal** or **4 vCPUs and 16 GiB for
Developer**. Keep the 64 GiB boot disk. Use a private network and limit
TCP 22 to your workstation before starting.

## Make a seed ISO

Run the examples from the unpacked kit. Set `image` to your verified disk.
Use Python 3 and `xorriso` on Linux or the built-in `hdiutil` on macOS.
The helper writes a [NoCloud](https://cloudinit.readthedocs.io/en/latest/reference/datasources/nocloud.html)
CD labeled `cidata` containing one Ed25519 public key. Attach it read-only
for the first disk boot. Keep your private key on your workstation.

```sh
image=/path/to/orcaos.qcow2
key=$HOME/.ssh/id_ed25519.pub
python3 -m vm.seed_iso "$key" seed.iso
```

For tools that build their own drive, use this equivalent user-data file
instead of attaching `seed.iso`. OrcaOS reads only `ssh_authorized_keys`
and ignores scripts, passwords and other cloud-init settings.

```sh
python3 -m vm.seed_iso --files "$key" seed
```

## libvirt and virt-manager

On Linux with a running libvirt `default` NAT network, create a private
copy and let [virt-install](https://manpages.debian.org/testing/virt-install/virt-install.1.en.html)
supply the seed. Pick a new disk path and VM name. In virt-manager, use
**Import existing disk image**, select UEFI and add the seed CD and serial
console before starting.

```sh
sudo cp --no-clobber --sparse=always "$image" /var/lib/libvirt/images/orcaos.qcow2
sudo virt-install --connect qemu:///system --name orcaos --import \
  --memory 8192 --vcpus 2 --cpu host-passthrough --boot uefi --osinfo generic \
  --disk path=/var/lib/libvirt/images/orcaos.qcow2,format=qcow2,bus=virtio \
  --cloud-init user-data="$PWD/seed/user-data",meta-data="$PWD/seed/meta-data" \
  --network network=default,model=virtio --graphics none --console pty,target.type=serial
```

## UTM

In UTM's QEMU backend choose the matching CPU architecture and UEFI.
[Import](https://docs.getutm.app/settings-qemu/drive/drive/) the QCOW2 as
the only system disk, add the seed as a removable CD, use shared networking
and add a [serial terminal](https://docs.getutm.app/advanced/serial/).
Save the VM as `OrcaOS` before starting it.

```sh
open -a UTM
# After saving the VM
/Applications/UTM.app/Contents/MacOS/utmctl start OrcaOS
```

## VMware

For Workstation or Fusion, [convert](https://www.qemu.org/docs/master/system/images.html)
to a new VMDK. Create a Linux VM with UEFI, select this existing disk on
SATA, connect the seed CD at power-on and set the NIC to NAT. Send the
first serial port to a private file to read the fingerprint.

```sh
qemu-img convert -f qcow2 -O vmdk -o subformat=monolithicSparse "$image" orcaos.vmdk
```

## Cloud image upload

Use a provider with UEFI, a private network and a local NoCloud or
ConfigDrive disk. Metadata-service-only key injection cannot enroll this
image. For [OpenStack](https://docs.openstack.org/nova/latest/user/metadata.html),
choose a flavor with enough memory and disk and a security group permitting
outbound Internet and inbound SSH from your workstation. Request
[UEFI](https://docs.openstack.org/nova/latest/admin/uefi.html) and supply
`user-data` on a ConfigDrive.

```sh
openstack image create orcaos --private --disk-format qcow2 --container-format bare \
  --property hw_firmware_type=uefi --file "$image"
openstack server create orcaos --image orcaos --flavor "$FLAVOR" --network "$NETWORK" \
  --security-group "$GROUP" --use-config-drive --user-data seed/user-data
openstack console log show orcaos
```

## Installer ISO

For the published thin ISO, [verify and join the parts](distribution.md#start-a-download)
and make the matching private cache on Linux with Python 3, curl and
`xorriso`. Run this from the same kit as the installer. Allow about 5 GiB
for downloads plus space for the cache ISO. Keep it private.

```sh
arch=amd64    # or arm64, the architecture of the installer ISO
mkdir -m 700 installer-inputs
python3 -c 'import sys; from pathlib import Path; from vm.installer import prepare_cache; print(prepare_cache(Path("installer-inputs"), sys.argv[1]))' "$arch"
```

Attach the installer as the first CD and `installer-inputs/cache.iso` as
the second. Add **one new, completely blank 64 GiB virtual disk**. Never
pass through a host disk. Use a virtio NIC or leave the NIC disconnected
during the live installer to prevent mirror access. Choose **Install on
another hypervisor (blank disk)**. Check the target on the serial console
and type the fresh confirmation exactly. Return cancels.

At power-off, eject both CDs, attach the seed ISO, connect the DHCP NIC
and boot the installed disk. Keep the same firmware variables.

## Connect

At `ORCAOS READY`, compare the console's host fingerprint with the SSH
prompt. Use the printed guest address or the DHCP lease. A missing key
stops setup on the console with SSH closed. Correct the seed and reboot.
After enrollment, you can eject the seed. Later boots use the saved key.

```sh
ssh -o IdentitiesOnly=yes -i "${key%.pub}" orca@GUEST_IP
```
