#!/usr/bin/env python3
"""Unpack an original-Xbox disc image (XDVDFS): an xiso, or a full Redump image with the video partition.

    python xiso.py IMAGE OUT_DIR        unpack everything
    python xiso.py IMAGE --list         list files and sizes

Written for this builder from the published description of the format; no other code.
"""
import os
import pathlib
import struct
import sys

SECTOR = 2048
MAGIC = b"MICROSOFT*XBOX*MEDIA"
# where the game partition starts: an xiso, then full images of the three disc layouts
OFFSETS = (0, 0x18300000, 0x0FD90000, 0x02080000)


class XisoError(Exception):
    pass


def find_partition(f):
    for off in OFFSETS:
        f.seek(off + 32 * SECTOR)
        if f.read(20) == MAGIC:
            return off
    raise XisoError("this is not an original Xbox disc image (no XDVDFS volume found)")


def read_volume(f):
    off = find_partition(f)
    f.seek(off + 32 * SECTOR + 20)
    root_sector, root_size = struct.unpack("<II", f.read(8))
    return off, root_sector, root_size


def walk(f, off, sector, size, prefix=""):
    """Yield (path, start byte, size, is_dir) for one directory table, in no particular order."""
    if size == 0:
        return
    f.seek(off + sector * SECTOR)
    table = f.read(size)
    seen = set()
    stack = [0]
    while stack:
        pos = stack.pop()
        if pos in seen or pos + 14 > len(table):
            continue
        seen.add(pos)
        left, right, start, length, attr, nlen = struct.unpack_from("<HHIIBB", table, pos)
        if left == 0xFFFF and right == 0xFFFF and start == 0xFFFFFFFF:
            continue  # padding
        name = table[pos + 14:pos + 14 + nlen].decode("latin-1")
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise XisoError(f"bad file name in the image near {prefix!r}")
        if left not in (0, 0xFFFF):
            stack.append(left * 4)
        if right not in (0, 0xFFFF):
            stack.append(right * 4)
        path = prefix + name
        if attr & 0x10:
            yield path, 0, 0, True
            yield from walk(f, off, start, length, path + "/")
        else:
            yield path, off + start * SECTOR, length, False


def entries(image):
    with open(image, "rb") as f:
        off, root_sector, root_size = read_volume(f)
        return sorted(walk(f, off, root_sector, root_size), key=lambda e: e[0].lower())


def extract(image, out, progress=None, only=None):
    """Unpack into `out`. progress(done_bytes, total_bytes, path). only: a set of lower-case paths."""
    out = pathlib.Path(out)
    items = entries(image)
    if only is not None:
        items = [e for e in items if e[0].lower() in only or e[3]]
    total = sum(e[2] for e in items if not e[3])
    done = 0
    with open(image, "rb") as f:
        for path, start, length, is_dir in items:
            dest = out.joinpath(*path.split("/"))
            if is_dir:
                if only is None:
                    dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_file() and dest.stat().st_size == length:
                done += length  # already there from an earlier run
                continue
            f.seek(start)
            left = length
            with open(dest, "wb") as w:
                while left:
                    chunk = f.read(min(left, 8 << 20))
                    if not chunk:
                        raise XisoError(f"the image ends inside {path}: is it complete?")
                    w.write(chunk)
                    left -= len(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total, path)
    return total


def read_file(image, name):
    """One file's bytes (case-insensitive path), e.g. default.xbe, without unpacking the rest."""
    for path, start, length, is_dir in entries(image):
        if not is_dir and path.lower() == name.lower():
            with open(image, "rb") as f:
                f.seek(start)
                return f.read(length)
    raise XisoError(f"{name} is not on this disc")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[2] == "--list":
        for p, s, n, d in entries(sys.argv[1]):
            print(("<dir> " if d else f"{n:>12} ") + p)
    elif len(sys.argv) == 3:
        extract(sys.argv[1], sys.argv[2])
    else:
        sys.exit(__doc__)
