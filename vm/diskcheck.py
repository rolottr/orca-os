"""A preliminary structural check of a guest's disk overlay and firmware variables.

A hash in a backup manifest only proves that a copy matches what was read.
An empty or cut-off disk matches its own hash. These checks read the
structure of the file itself, so they catch a zero-byte or foreign file and
the common truncations whatever its name and whatever any other record says,
though not every cut: one that removes nothing the check reads can pass. It
does not prove a consistent disk: overlapping or inconsistent tables can
pass, and only qemu-img check on a stopped disk examines those.

The QCOW2 check follows the on-disk format of QEMU's docs/interop/qcow2.txt.
It reads the header, the L1 table, every L2 table and the refcount table, and
requires every table, refcount block and allocated cluster they point to to
lie inside the file. QEMU writes whole clusters, so a file that ends inside
one was cut. The firmware check reads the UEFI firmware volume header of an
OVMF variable store and requires the file to hold the whole volume.

Standard library only: the Docker image runs it next to vm/launch.py, and
the starter runs it on macOS, where there is no qemu-img.
"""
import os
import stat
import struct
import uuid

QCOW2_MAGIC = b"QFI\xfb"
# Incompatible feature bits this checker understands and QEMU may set on our
# overlays: 0 dirty (lazy refcounts) and 3 compression type. Anything else,
# such as 1 corrupt, 2 external data file or 4 extended L2 entries, is refused.
KNOWN_INCOMPATIBLE = 1 << 0 | 1 << 3
OFFSET_MASK = 0x00fffffffffffe00
MAX_L1_BYTES = 32 << 20  # QEMU's own limit
NV_DATA_FV = uuid.UUID("fff12b8d-7696-4c8b-a985-2747075b4f50")


class Damaged(ValueError):
    pass


def read_at(stream, offset, length, what):
    stream.seek(offset)
    data = stream.read(length)
    if len(data) != length:
        raise Damaged(f"{what} ends early")
    return data


def inside(offset, length, size, what, align=1):
    if offset % align or offset < 0 or offset + length > size:
        raise Damaged(f"{what} lies outside the file")


def check_qcow2(stream, size, backing):
    """Check a QCOW2 overlay of size bytes. backing is the base path it must name,
    or None for a disk without a base."""
    if size < 72:
        raise Damaged("the file is empty or too short for a QCOW2 header")
    header = read_at(stream, 0, 72, "the QCOW2 header")
    (magic, version, backing_offset, backing_size, cluster_bits, virtual, crypt, l1_size, l1_offset,
     refcount_offset, refcount_clusters, snapshots, snapshots_offset) = struct.unpack(">4sIQIIQIIQQIIQ", header)
    if magic != QCOW2_MAGIC:
        raise Damaged("it is not a QCOW2 file")
    if version not in (2, 3) or not 9 <= cluster_bits <= 21 or crypt:
        raise Damaged("unsupported QCOW2 version, cluster size or encryption")
    cluster = 1 << cluster_bits
    if version == 3:
        if size < 104:
            raise Damaged("the QCOW2 header ends early")
        incompatible, _, _, refcount_order, header_length = struct.unpack(
            ">QQQII", read_at(stream, 72, 32, "the QCOW2 header"))
        if incompatible & ~KNOWN_INCOMPATIBLE:
            raise Damaged("the QCOW2 file is marked corrupt or uses features OrcaOS does not create")
        if refcount_order > 6 or not 104 <= header_length <= cluster:
            raise Damaged("the QCOW2 header is invalid")
    if virtual <= 0:
        raise Damaged("the QCOW2 disk has no size")
    if backing is None:
        if backing_offset or backing_size:
            raise Damaged("the disk names a base image it should not have")
    else:
        if not 0 < backing_size <= 1023:
            raise Damaged("the disk does not name its base image")
        inside(backing_offset, backing_size, min(cluster, size), "the base image name")
        name = read_at(stream, backing_offset, backing_size, "the base image name")
        if name != os.fsencode(backing):
            raise Damaged("the disk names another base image")

    entries = cluster // 8  # L2 entries per table
    needed = -(-virtual // (cluster * entries))
    if not needed <= l1_size <= MAX_L1_BYTES // 8:
        raise Damaged("the QCOW2 L1 table does not cover the disk")
    inside(l1_offset, l1_size * 8, size, "the QCOW2 L1 table", cluster)
    l1 = struct.unpack(f">{l1_size}Q", read_at(stream, l1_offset, l1_size * 8, "the QCOW2 L1 table"))
    compressed_bits = 62 - (cluster_bits - 8)
    refcount_end = refcount_offset + refcount_clusters * cluster
    for entry in l1:
        l2_offset = entry & OFFSET_MASK
        if not l2_offset:
            continue
        inside(l2_offset, cluster, size, "a QCOW2 L2 table", cluster)
        table = struct.unpack(f">{entries}Q", read_at(stream, l2_offset, cluster, "a QCOW2 L2 table"))
        for l2 in table:
            if l2 & 1 << 62:
                # Guest writes never compress, but qemu-img convert -c does. QEMU ends a
                # compressed cluster anywhere in its last 512-byte sector, so that sector
                # must only begin inside the file.
                start = l2 & ((1 << compressed_bits) - 1)
                sectors = (l2 >> compressed_bits & ((1 << (cluster_bits - 8)) - 1)) + 1
                inside(start & ~511, sectors * 512 - 511, size, "a compressed QCOW2 cluster")
                end = (start & ~511) + sectors * 512
            else:
                start = l2 & OFFSET_MASK
                if not start:
                    continue
                inside(start, cluster, size, "a QCOW2 data cluster", cluster)
                end = start + cluster
            if start < refcount_end and end > refcount_offset:
                raise Damaged("a QCOW2 data cluster overlaps the refcount table")

    inside(refcount_offset, refcount_clusters * cluster, size, "the QCOW2 refcount table", cluster)
    if not refcount_clusters:
        raise Damaged("the QCOW2 refcount table is missing")
    count = refcount_clusters * cluster // 8
    table = struct.unpack(f">{count}Q", read_at(stream, refcount_offset, count * 8, "the QCOW2 refcount table"))
    blocks = [block & ~0x1ff for block in table if block & ~0x1ff]
    if not blocks:
        raise Damaged("the QCOW2 file has no refcount blocks")
    for block in blocks:
        inside(block, cluster, size, "a QCOW2 refcount block", cluster)
    if snapshots:
        what = "the QCOW2 snapshot table"
        if snapshots > 65536:
            raise Damaged("too many QCOW2 snapshots")
        inside(snapshots_offset, snapshots * 40, size, what, cluster)
        offset = snapshots_offset
        for _ in range(snapshots):
            entry = read_at(stream, offset, 40, what)
            id_size, name_size, extra = struct.unpack_from(">HH20xI", entry, 12)
            length = 40 + extra + id_size + name_size
            inside(offset, length, size, what)
            offset += (length + 7) & ~7


def check_efi(stream, size):
    """Check an OVMF variable store: a UEFI firmware volume of NV data held whole."""
    if size < 72:
        raise Damaged("the file is empty or too short for UEFI variables")
    header = read_at(stream, 0, 72, "the UEFI variable header")
    volume_type = uuid.UUID(bytes_le=header[16:32])
    length, signature, _, header_length = struct.unpack_from("<Q4sIH", header, 32)
    if signature != b"_FVH" or volume_type != NV_DATA_FV:
        raise Damaged("it is not an OVMF variable store")
    if not 72 <= header_length <= length or header_length % 2:
        raise Damaged("the UEFI variable header is invalid")
    full = header + read_at(stream, 72, header_length - 72, "the UEFI variable header")
    if sum(struct.unpack(f"<{header_length // 2}H", full)) & 0xffff:
        raise Damaged("the UEFI variable header is damaged")
    if length > size:
        raise Damaged("the UEFI variable store ends early")
    store = read_at(stream, header_length, 20, "the UEFI variable store")
    store_size, = struct.unpack_from("<I", store, 16)
    if not 20 <= store_size <= length - header_length:
        raise Damaged("the UEFI variable store is invalid")


def check_path(path, kind, backing=None):
    """Check a regular file reached without following a final link. Raise ValueError naming it."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except OSError as error:
        raise ValueError(f"Cannot read {path}: {error.strerror}") from None
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode):
            raise ValueError(f"{path} is not a regular file.")
        check_stream(stream, meta.st_size, kind, backing, str(path))


def check_stream(stream, size, kind, backing=None, name=""):
    try:
        if kind == "disk":
            check_qcow2(stream, size, backing)
        else:
            check_efi(stream, size)
    except Damaged as error:
        what = "guest disk" if kind == "disk" else "UEFI variable file"
        raise ValueError(f"The {what} {name} is empty or damaged: {error}.") from None


def base_path(text):
    """The base path a guest's base record names (its second line), or None for a disk without one."""
    lines = text.splitlines()
    return lines[1] if len(lines) == 2 else None
