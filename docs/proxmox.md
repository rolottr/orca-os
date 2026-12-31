# Run OrcaOS on Proxmox VE

Use a fresh OrcaOS QCOW2 built from this revision or later. The older
0.0.1b images still need the bundled launcher. These steps follow the
[Proxmox Cloud-Init guide](https://github.com/proxmox/pve-docs/blob/master/qm-cloud-init.adoc)
and [qm reference](https://pve.proxmox.com/pve-docs/qm.1.html). They have
not been boot-tested on Proxmox.

Choose an image matching the host CPU and the profile you want. Both
profiles use a 64 GiB virtual disk. Keep the disk and EFI variables together.

| Image | vCPUs | Memory | Shell values |
| --- | ---: | ---: | --- |
| Minimal | 2 | 8 GiB | `cores=2 memory=8192` |
| Developer | 4 | 16 GiB | `cores=4 memory=16384` |

## Import the disk

Verify the download against the release checksums before importing it.
Copy the QCOW2 and **only your public** Ed25519 key to the Proxmox node.
Keep the private key on your workstation. Use a private bridge with DHCP,
DNS and outbound Internet. Restrict inbound TCP 22 to your workstation
at the network firewall before starting the VM. SSH will use the guest's
network address.

In a root Bash shell on the node, set an unused VM ID, the actual paths,
storage and bridge. The example uses Minimal. Change both sizing variables
for Developer. The import reads the assigned volume ID from the new VM's
configuration so storage-specific disk names work.

```bash
set -euo pipefail
id=901
image=/root/orcaos-minimal.qcow2
key=/root/operator.pub
store=local-lvm
bridge=vmbr0
cores=2 memory=8192
test -f "$image"
ssh-keygen -lf "$key"
qm create "$id" --name orcaos --ostype l26 --cpu host --cores "$cores" \
  --memory "$memory" --balloon 0 --net0 "virtio,bridge=$bridge" \
  --bios ovmf --scsihw virtio-scsi-pci --serial0 socket --vga serial0
qm disk import "$id" "$image" "$store"
volume=$(qm config "$id" | awk -F '[ ,]+' '/^unused0: / {print $2}')
test -n "$volume"
qm set "$id" --scsi0 "$volume" --boot order=scsi0 \
  --efidisk0 "$store:0,efitype=4m,pre-enrolled-keys=0"
qm set "$id" --ide2 "$store:cloudinit" --citype nocloud --ciuser orca \
  --sshkeys "$key" --ipconfig0 ip=dhcp
qm cloudinit update "$id"
qm start "$id"
qm terminal "$id"
```

`qm importdisk` is an alias for `qm disk import`. The EFI disk keeps OVMF
settings across reboots. The Cloud-Init CD can also use `--citype configdrive2`.
OrcaOS reads one top-level `ssh_authorized_keys` entry from the
[generated user data](https://github.com/proxmox/qemu-server/blob/master/src/PVE/QemuServer/Cloudinit.pm).
It ignores passwords, scripts, custom users and network settings on the drive.

## First boot and SSH

Allow time for the first download and installation. The serial console
prints `ORCAOS READY`, the SSH host key fingerprint and the guest address
when available. You can also find the lease by matching the MAC from
`qm config "$id"` to your DHCP server. Leave `qm terminal` with Ctrl+O.

From your workstation, substitute that address and the matching private key.
Compare the fingerprint with the one on the trusted console before accepting.

```sh
ssh -o IdentitiesOnly=yes -i ~/.ssh/id_ed25519 orca@GUEST_IP
```

The account has passwordless sudo. SSH stays closed until setup completes.
If the console reports a missing key, check `qm cloudinit dump "$id" user`
privately, correct the key or drive, run `qm cloudinit update "$id"` and
restart the VM. After enrollment the key stays on the disk. Changing the
Cloud-Init drive does not rotate it. Back up the VM before making changes.

For a new blank disk instead of an import, follow the
[installer ISO instructions](hypervisors.md#installer-iso). Attach the
Cloud-Init drive only after the installer powers off.
