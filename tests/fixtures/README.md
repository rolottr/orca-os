# Test fixtures

Real files for the disk and firmware checks in `vm/diskcheck.py`, made in a
throwaway Ubuntu 26.04 container and stored with `gzip -9 -n`.

- `overlay.qcow2.gz`: `qemu-img create -f qcow2 -F qcow2 -u -b /opt/base.qcow2
  overlay.qcow2 64M`, then two 64 KiB writes with `qemu-io` (QEMU
  10.2.1). `qemu-img check` reports no errors. Tests rename its base with
  `tests.support.set_backing`, like `qemu-img rebase -u`.
- `OVMF_VARS_4M.fd.gz`: `/usr/share/OVMF/OVMF_VARS_4M.fd` from the ovmf
  package 2025.11-3ubuntu7.4, the empty UEFI variable store `vm/launch.py`
  copies for a new guest. It holds no code. EDK II is under the
  BSD-2-Clause-Patent license.
