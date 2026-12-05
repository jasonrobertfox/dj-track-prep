"""When each track came into the library (R116).

A track processed from now on gets the time it was saved. A track processed before this
was kept gets it filled in once, from the copy in `Originals`: that copy is made when the
track comes in and is never written again, so the time Windows says it was created is the
day it was added. The track's own file in `Set Bucket` is no good for this, because every
tag change saves it anew. A track whose original cannot be found gets its own file's date
instead, and one with neither stays blank (shown last when sorting by date).

Only reads files; changes nothing on disk.
"""
from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)


def added_now() -> str:
    """Now, local time, to the second: `2026-12-05T21:14:03`."""
    return datetime.now().replace(microsecond=0).isoformat()


def created(path: Path) -> str | None:
    """When the file at `path` was created (Windows; elsewhere its last change), or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    when = getattr(st, "st_birthtime", None) or st.st_ctime
    return datetime.fromtimestamp(when).replace(microsecond=0).isoformat()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def backfill(store, originals: Path) -> int:
    """Fill in the date added of every track that has none. Returns how many were filled.
    Reads each original once (to match it to its track by content) only when some track
    needs it."""
    missing = store.tracks_without_added()
    if not missing:
        return 0
    by_hash: dict[str, str] = {}
    try:
        files = sorted(Path(originals).glob("*.mp3"))
    except OSError:
        files = []
    for f in files:
        try:
            when = created(f)
            if when:
                digest = _sha256(f)
                # Two copies of one file: the earlier is when it came in.
                if digest not in by_hash or when < by_hash[digest]:
                    by_hash[digest] = when
        except OSError:
            continue
    filled = 0
    for track in missing:
        when = by_hash.get(track["file_hash"]) or created(track["path"])
        if when:
            store.set_added(track["id"], when)
            filled += 1
    log.info("date added filled in for %d of %d tracks", filled, len(missing))
    return filled
