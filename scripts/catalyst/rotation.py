"""Rotating a file by time or size, zipping what it rotates (fw-STRUCTURE-000040, REQ-000140).

Shared by the command logs (`command_log`) and the journal (`journal`): a period names the span a file covers
(`2026-12-12` daily, `2026-W50` weekly, `2026-12` monthly, nothing for `none`), and a file is rotated when a new
period has started or it has reached its size limit, whichever comes first. Rotating zips the file: a `.zip` holding
it byte for byte, under its own name, so nothing it held is lost or changed.
"""

from __future__ import annotations

import contextlib
import os
import zipfile
from datetime import UTC, datetime
from pathlib import Path

MIB = 1024 * 1024


def period_key(when: datetime, period: str) -> str:
    """The span `when` falls in: `YYYY-MM-DD` daily, `YYYY-Www` (ISO week) weekly, `YYYY-MM` monthly, `""` for none."""
    when = when.astimezone(UTC) if when.tzinfo else when
    if period == "daily":
        return when.strftime("%Y-%m-%d")
    if period == "weekly":
        year, week, _ = when.isocalendar()
        return f"{year}-W{week:02d}"
    if period == "monthly":
        return when.strftime("%Y-%m")
    return ""


def due(size: int, started: datetime | None, now: datetime, period: str, max_mib: int) -> bool:
    """Whether a file of `size` bytes, started at `started`, is to be rotated at `now`."""
    if max_mib and size >= max_mib * MIB:
        return True
    if started is None or period not in ("daily", "weekly", "monthly"):
        return False
    return period_key(started, period) != period_key(now, period)


def zip_file(source: Path, archive: Path, name: str | None = None) -> Path:
    """Write `archive`, a zip holding `source` byte for byte as `name` (its own name by default), atomically."""
    temp = archive.with_name(archive.name + f".{os.getpid()}.tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(source, arcname=name or source.name)
    temp.replace(archive)
    return archive


def unzip_text(data: bytes) -> str:
    """The text of the one file a rotation archive holds (several: concatenated in name order)."""
    import io

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return "".join(zf.read(n).decode("utf-8") for n in sorted(zf.namelist()))


def unique(path: Path) -> Path:
    """`path`, or `<stem>-2<suffix>`, `-3`… when it is taken: a rotation never overwrites an archive."""
    if not path.exists():
        return path
    stem, suffix = path.name.split(".", 1) if "." in path.name else (path.name, "")
    n = 2
    while True:
        candidate = path.with_name(f"{stem}-{n}.{suffix}" if suffix else f"{stem}-{n}")
        if not candidate.exists():
            return candidate
        n += 1


def prune(archives: list[Path], keep: int) -> list[Path]:
    """Remove all but the newest `keep` of `archives` (sorted oldest first by name); 0 keeps all. Returns the removed."""
    if keep <= 0 or len(archives) <= keep:
        return []
    removed = archives[: len(archives) - keep]
    for old in removed:
        with contextlib.suppress(OSError):
            old.unlink()
    return removed
