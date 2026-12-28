#!/usr/bin/python3
"""Saved settings on a virtual floppy or a small virtual disk.

The appliance itself is diskless.  Settings are written raw (no partitions, no
file system) to /dev/fd0, or, on machines without a floppy drive such as
Hyper-V Generation 2, to a small virtual disk.

Two slots are written in turn, each with a sequence number and a checksum, so
a power cut during a save leaves the previous save intact.  A disk is only ever
used when it already carries our header or is small and completely empty.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

MAGIC = b"PROXYMENOW-SETTINGS-1\n"
# Small on purpose: an emulated floppy is as slow as a real one (some 40 KB/s).
SLOT_SIZE = 32 * 1024
SLOTS = 2
DISK_HEAD = 1024 * 1024  # how much of a disk must be empty, besides its end
TAIL = 16 * 1024
FLOPPY = Path("/dev/fd0")
FLOPPY_BYTES = 1_474_560
# Hyper-V Manager cannot create a disk smaller than 1 GB; stay close to that so
# a real data disk is never a candidate.
MAX_DISK_BYTES = 4 * 1024 ** 3
DISK_PREFIXES = ("sd", "vd", "nvme", "xvd")

OURS, BLANK, LEGACY, OTHER, UNREADABLE = "ours", "blank", "legacy", "other", "unreadable"


class StoreError(RuntimeError):
    """Raised when settings cannot be saved safely."""


@dataclass
class Medium:
    path: Path
    is_floppy: bool
    kind: str
    sequence: int = 0
    saved_at: float = 0.0
    settings: str = ""  # JSON text of the newest valid save

    def label(self) -> str:
        return "virtual floppy" if self.is_floppy else f"virtual disk {self.path.name}"


def has_header(data: bytes) -> bool:
    """True when either slot of the raw data starts with our header."""
    return any(data[index * SLOT_SIZE:index * SLOT_SIZE + len(MAGIC)] == MAGIC for index in range(SLOTS))


def _encode(settings_json: str, sequence: int, saved_at: float) -> bytes:
    payload = json.dumps({"saved_at": saved_at, "settings": json.loads(settings_json)}).encode("utf-8")
    head = MAGIC + f"{sequence} {len(payload)} {hashlib.sha256(payload).hexdigest()}\n".encode("ascii")
    data = head + payload + b"\0"
    if len(data) > SLOT_SIZE:
        raise StoreError("the settings are too large to save")
    # Whole sectors, so nothing of an older, longer save is left behind the end.
    return data + b"\0" * (-len(data) % 512)


def _decode(slot: bytes) -> tuple[int, float, str] | None:
    if not slot.startswith(MAGIC):
        return None
    try:
        head, _, rest = slot[len(MAGIC):].partition(b"\n")
        sequence, length, digest = head.decode("ascii").split()
        payload = rest[:int(length)]
        if hashlib.sha256(payload).hexdigest() != digest:
            return None
        data = json.loads(payload.decode("utf-8"))
        return int(sequence), float(data["saved_at"]), json.dumps(data["settings"])
    except (ValueError, KeyError, TypeError):
        return None


def _size(handle) -> int:
    handle.seek(0, os.SEEK_END)
    size = handle.tell()
    handle.seek(0)
    return size


def inspect(path: Path, is_floppy: bool) -> Medium:
    """What is on this medium?  Never writes."""
    try:
        with open(path, "rb", buffering=0) as handle:
            size = _size(handle)
            data = _read(handle, SLOT_SIZE * SLOTS if is_floppy else DISK_HEAD)
            tail = b""
            if size > len(data) and not has_header(data) and not data.strip(b"\0"):
                handle.seek(max(len(data), size - TAIL))
                tail = _read(handle, TAIL)
    except OSError:
        return Medium(path, is_floppy, UNREADABLE)
    if len(data) < SLOT_SIZE * SLOTS:
        return Medium(path, is_floppy, OTHER if data else UNREADABLE)
    saves = [item for item in (_decode(data[i * SLOT_SIZE:(i + 1) * SLOT_SIZE]) for i in range(SLOTS)) if item]
    if saves:
        sequence, saved_at, settings = max(saves)
        return Medium(path, is_floppy, OURS, sequence, saved_at, settings)
    if has_header(data):
        return Medium(path, is_floppy, OURS)  # ours, but no intact save
    if not data.strip(b"\0") and not tail.strip(b"\0"):
        return Medium(path, is_floppy, BLANK)
    if b"<settings" in data[:4096]:
        return Medium(path, is_floppy, LEGACY)
    return Medium(path, is_floppy, OTHER)


def _read(handle, count: int) -> bytes:
    parts, remaining = [], count
    while remaining > 0:
        part = handle.read(min(remaining, 256 * 1024))
        if not part:
            break
        parts.append(part)
        remaining -= len(part)
    return b"".join(parts)


def _small_disks(sys_block: Path, dev: Path) -> list[Path]:
    """Small, writable, unpartitioned disks: the only ones we ever look at."""
    result = []
    try:
        names = sorted(item.name for item in sys_block.iterdir())
    except OSError:
        return []
    for name in names:
        if not name.startswith(DISK_PREFIXES):
            continue
        base = sys_block / name
        try:
            size = int((base / "size").read_text(encoding="ascii")) * 512
            read_only = (base / "ro").read_text(encoding="ascii").strip() == "1"
        except (OSError, ValueError):
            continue
        partitioned = any((item / "partition").exists() for item in base.glob(name + "*"))
        in_use = (base / "holders").is_dir() and any((base / "holders").iterdir())
        if DISK_HEAD <= size <= MAX_DISK_BYTES and not (read_only or partitioned or in_use):
            result.append(dev / name)
    return result


def scan(floppy: Path = FLOPPY, sys_block: Path = Path("/sys/block"), dev: Path = Path("/dev")) -> list[Medium]:
    media = [inspect(floppy, True)] if floppy.exists() else []
    media += [inspect(path, False) for path in _small_disks(sys_block, dev)]
    return media


def newest(media: list[Medium]) -> Medium | None:
    """The medium with the most recent valid save."""
    saves = [item for item in media if item.kind == OURS and item.settings]
    return max(saves, key=lambda item: (item.saved_at, item.sequence)) if saves else None


def target(media: list[Medium]) -> Medium | None:
    """Where a save goes: where the settings already are, else a floppy, else an empty disk."""
    current = newest(media)
    if current is not None:
        return current
    for wanted in (
        lambda item: item.kind == OURS,
        lambda item: item.is_floppy and item.kind == BLANK,
        lambda item: item.kind == BLANK,
        # An old configuration or a formatted floppy: only after the user confirms.
        lambda item: item.is_floppy and item.kind in (LEGACY, OTHER),
    ):
        found = next((item for item in media if wanted(item)), None)
        if found is not None:
            return found
    return None


def write(medium: Medium, settings_json: str, overwrite: bool = False) -> Medium:
    """Save, then read back and compare.  Refuses anything that is not ours or empty."""
    now = inspect(medium.path, medium.is_floppy)
    replacing = now.kind in (LEGACY, OTHER)
    if replacing and not (medium.is_floppy and overwrite):
        raise StoreError(f"the {medium.label()} holds something else; it was not changed")
    if now.kind == UNREADABLE:
        raise StoreError(f"the {medium.label()} cannot be read")
    sequence = now.sequence + 1
    data = _encode(settings_json, sequence, time.time())
    slot = sequence % SLOTS
    try:
        with open(medium.path, "r+b", buffering=0) as handle:
            if replacing:
                handle.write(b"\0" * (SLOT_SIZE * SLOTS))
            handle.seek(slot * SLOT_SIZE)
            view = memoryview(data)
            while view:
                view = view[handle.write(view):]
            os.fsync(handle.fileno())
            if hasattr(os, "posix_fadvise"):
                # Check the medium, not the page cache.
                os.posix_fadvise(handle.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    except OSError as exc:
        raise StoreError(f"writing to the {medium.label()} failed: {exc.strerror or exc}") from exc
    after = inspect(medium.path, medium.is_floppy)
    if after.sequence != sequence or json.loads(after.settings or "null") != json.loads(settings_json):
        raise StoreError(f"the {medium.label()} did not return what was written")
    return after
