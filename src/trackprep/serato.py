"""Serato hot cues inside the mp3, and the optional Serato `Set Bucket` crate.

Cues are written to the "Serato Markers2" GEOB frame, the frame Serato DJ reads hot cues,
saved loops and the track color from. The older "Serato Markers_" frame is read too, so a
hot cue in either frame counts as an existing cue that must not be overwritten.

serato-tools parses and encodes the frame contents; mutagen adds the frame and saves the
file, so the file's ID3 version and every other frame stay as they were. The save goes through
`atomic.save_atomically`, the one way the tool changes an existing music file.
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from mutagen.id3 import GEOB
from mutagen.mp3 import MP3
from serato_tools.crate import Crate
from serato_tools.track_cues_v1 import TrackCuesV1
from serato_tools.track_cues_v2 import TrackCuesV2

from trackprep.atomic import save_atomically
from trackprep.config import Settings
from trackprep.cues import START_PAD, hot_cues
from trackprep.models import Cue
from trackprep.tags import set_start

CRATE_NAME = "Set Bucket"
PADS = range(1, 9)  # controller pad n is Serato hot cue index n - 1

_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")


def has_cues(path: Path) -> bool:
    """True when the file holds any hot cue, in either Serato marker frame."""
    mp3 = _load(path)
    return bool(_v2_cue_entries(TrackCuesV2(mp3))) or bool(_v1_set_cue_slots(TrackCuesV1(mp3)))


def read_cues(path: Path) -> list[Cue]:
    """Hot cues from the "Serato Markers2" frame, ordered by pad."""
    entries = _v2_cue_entries(TrackCuesV2(_load(path)))
    return sorted((_to_cue(e) for e in entries), key=lambda c: c.pad)


class OldMarkersOnly(ValueError):
    """The file's hot cues are only in the older "Serato Markers_" frame, which the tool
    does not merge into: it would have to rewrite them."""


def cue_pads(path: Path) -> list[int]:
    """The pads that hold a hot cue now, in either Serato marker frame, in order."""
    mp3 = _load(path)
    pads = {e.index + 1 for e in _v2_cue_entries(TrackCuesV2(mp3))}
    pads |= {slot + 1 for slot in _v1_set_cue_slots(TrackCuesV1(mp3))}
    return sorted(pads)


def empty_pads(path: Path, saved: list[Cue]) -> list[Cue]:
    """The cues in `saved` whose pad holds no hot cue in the file now, in either frame
    (the `cue_pads` rule).

    Raises OldMarkersOnly when the file's cues are only in the older frame.
    """
    mp3 = _load(path)
    current = _v2_cue_entries(TrackCuesV2(mp3))
    old_slots = _v1_set_cue_slots(TrackCuesV1(mp3))
    if not current and old_slots:
        raise OldMarkersOnly(f"{Path(path).name}: its cues are only in Serato's older cue block")
    taken = {e.index + 1 for e in current} | {slot + 1 for slot in old_slots}
    return [c for c in hot_cues(saved) if c.pad not in taken]


def fill_empty_pads(path: Path, saved: list[Cue]) -> list[int]:
    """Add each cue in `saved` whose pad is empty; return the pads filled.

    A pad that already has a hot cue, whoever set it, keeps it byte for byte; the older
    "Serato Markers_" frame, loops, the track color and every other frame are left alone.
    Nothing is written when no pad needs filling ([] is returned). Raises OldMarkersOnly
    when the file's cues are only in the older frame.
    """
    saved = hot_cues(saved)
    _validate(saved)
    missing = empty_pads(path, saved)
    if not missing:
        return []
    mp3 = _load_for_writing(path)
    v2 = TrackCuesV2(mp3)
    cues = _v2_cue_entries(v2) + [_to_entry(c) for c in missing]
    _put_cue_entries(mp3, v2, cues)
    _save(mp3, path)
    return sorted(c.pad for c in missing)


def write_cues(path: Path, cues: list[Cue], replace: bool = False) -> bool:
    """Write hot cues into the file.

    With replace=False, a file that already has any hot cue is left untouched and False is
    returned. With replace=True, existing hot cues (in both marker frames) are removed first.
    Saved loops, the track color, BPM lock and every other frame are kept. A start marker
    among `cues` (pad 0) takes no pad: it goes into the file's TRACKPREP_START tag.
    """
    start = next((c.seconds for c in cues if c.pad == START_PAD), None)
    cues = hot_cues(cues)  # the start marker is not a hot cue (R106)
    _validate(cues)
    mp3 = _load_for_writing(path)
    v2 = TrackCuesV2(mp3)
    v1 = TrackCuesV1(mp3)
    old_v1_cues = _v1_set_cue_slots(v1)
    if (_v2_cue_entries(v2) or old_v1_cues) and not replace:
        return False

    _put_cue_entries(mp3, v2, [_to_entry(c) for c in cues])
    if old_v1_cues:
        _put_geob(mp3, TrackCuesV1.GEOB_KEY, _blank_v1_cues(v1.raw_data, old_v1_cues))
    if start is not None:
        set_start(mp3.tags, start)  # kept beside the cues as a plain tag (R107), in the same save
    _save(mp3, path)
    return True


def add_to_set_bucket_crate(path: Path, settings: Settings) -> None:
    """In "crate" mode add the track to Serato's `Set Bucket` crate; in "folder" mode do nothing."""
    if settings.setbucket_mode == "folder":
        return
    if settings.setbucket_mode != "crate":
        raise ValueError(f"unknown setbucket_mode {settings.setbucket_mode!r}")
    crate_file, entry = crate_paths(path, settings)
    crate_file.parent.mkdir(parents=True, exist_ok=True)
    is_new = not crate_file.exists()
    log = logging.getLogger("serato-tools")
    level = log.level
    log.setLevel(logging.ERROR)  # silence "file does not exist" for a crate we are creating
    try:
        crate = Crate(str(crate_file))
    finally:
        log.setLevel(level)
    if is_new:
        crate.data = _new_crate_data()
    crate.add_track(entry)
    crate.save()


def crate_paths(path: Path, settings: Settings) -> tuple[Path, str]:
    """Where the `Set Bucket` crate lives and how the track is written inside it.

    Not yet verified against Serato on real hardware. Assumptions:
    - The crate is `_Serato_/Subcrates/Set Bucket.crate` in the folder that holds the
      TrackPrep root (the default root is ~/Music/TrackPrep, so ~/Music/_Serato_).
    - Serato stores a track path relative to its drive root with `/` separators and no
      drive letter, so a WSL path /mnt/c/Users/x/a.mp3 becomes Users/x/a.mp3.
    """
    crate_file = settings.root.parent / "_Serato_" / "Subcrates" / f"{CRATE_NAME}.crate"
    parts = Path(os.path.abspath(path)).parts
    if len(parts) > 3 and parts[1] == "mnt" and len(parts[2]) == 1:
        rel = parts[3:]  # WSL view of a Windows drive
    else:
        rel = parts[1:]
    return crate_file, "/".join(rel)


# --- internals ------------------------------------------------------------------

def _validate(cues: list[Cue]) -> None:
    pads = [c.pad for c in cues]
    if len(set(pads)) != len(pads):
        raise ValueError(f"two cues on one pad: {pads}")
    for c in cues:
        if c.pad not in PADS:
            raise ValueError(f"pad must be 1..8, got {c.pad}")
        if not c.seconds >= 0:
            raise ValueError(f"cue position must be >= 0 seconds, got {c.seconds}")
        if not _COLOR_RE.fullmatch(c.color):
            raise ValueError(f"cue color must be #RRGGBB, got {c.color!r}")


def _to_entry(cue: Cue) -> TrackCuesV2.CueEntry:
    return TrackCuesV2.CueEntry(
        b"\x00", cue.pad - 1, round(cue.seconds * 1000), b"\x00",
        bytes.fromhex(cue.color[1:]), b"\x00\x00", cue.name,
    )


def _to_cue(entry: TrackCuesV2.CueEntry) -> Cue:
    return Cue(entry.index + 1, entry.position / 1000, entry.name, "#" + entry.color.hex().upper())


def _v2_cue_entries(v2: TrackCuesV2) -> list[TrackCuesV2.CueEntry]:
    return [e for e in v2.entries if isinstance(e, TrackCuesV2.CueEntry)]


def _v1_set_cue_slots(v1: TrackCuesV1) -> list[int]:
    """Indexes of the entries in a "Serato Markers_" frame that hold a hot cue."""
    return [
        i for i, e in enumerate(v1.entries)
        if type(e) is TrackCuesV1.Entry and e.type == TrackCuesV1.EntryType.CUE and e.start_position_set
    ]


def _new_crate_data() -> list:
    """A fresh copy of serato-tools' empty-crate data.

    Copied because a new Crate otherwise appends to the library's shared DEFAULT_DATA list,
    and fixed because that list stores the "brev" flag as a str its own encoder rejects.
    """
    return [
        (field, [(k, False if k == "brev" else v) for k, v in value]) if isinstance(value, list)
        else (field, value)
        for field, value in Crate.DEFAULT_DATA
    ]


# "Serato Markers_" layout: 2 version bytes, a 4-byte entry count, then 22-byte entries.
_V1_HEADER = 6
_V1_ENTRY = 0x16
_V1_UNSET = b"\x7f" * 5  # position-set flag (0x7F = unset) plus a 4-byte blank position


def _blank_v1_cues(raw: bytes, slots: list[int]) -> bytes:
    """Mark the given cue slots unset, byte for byte; everything else in the frame is kept.

    Edited on the raw bytes because serato-tools 2.4.0 cannot encode an entry with an unset
    position, and every real "Serato Markers_" frame has some.
    """
    data = bytearray(raw)
    for slot in slots:
        start = _V1_HEADER + _V1_ENTRY * slot
        data[start:start + len(_V1_UNSET)] = _V1_UNSET
    return bytes(data)


def _load_for_writing(path: Path) -> MP3:
    mp3 = _load(path)
    if mp3.tags is not None and mp3.tags.version[:2] not in ((2, 3), (2, 4)):
        raise ValueError(f"cannot write cues into an ID3v{mp3.tags.version[0]}.{mp3.tags.version[1]} tag")
    return mp3


def _put_cue_entries(mp3: MP3, v2: TrackCuesV2, cues: list[TrackCuesV2.CueEntry]) -> None:
    """Make `cues` the frame's hot cues, sorted by pad; every other entry is kept in place."""
    unsafe = [e for e in v2.entries if isinstance(e, (TrackCuesV2.UnknownEntry, TrackCuesV2.FlipEntry))]
    if unsafe:
        # serato-tools 2.4.0 cannot re-encode these (it drops an unknown entry's name and
        # raises on FLIP), so rewriting the frame would lose them.
        raise ValueError(f"Serato Markers2 holds entries that cannot be rewritten safely: {unsafe}")
    kept = [e for e in v2.entries if not isinstance(e, TrackCuesV2.CueEntry)]
    # Serato lists the track color first, then cues, then loops.
    at = next((i for i, e in enumerate(kept) if not isinstance(e, TrackCuesV2.ColorEntry)), len(kept))
    v2.entries = kept[:at] + sorted(cues, key=lambda e: e.index) + kept[at:]
    v2._dump()  # serato-tools' encoder; it has no public method for adding entries
    if mp3.tags is None:
        mp3.add_tags()
    _put_geob(mp3, TrackCuesV2.GEOB_KEY, v2.raw_data)


def _save(mp3: MP3, path: Path) -> None:
    """Save through the tool's one atomic save, at the tag's own version (2.3 or 2.4)."""
    version = 3 if mp3.tags.version[:2] == (2, 3) else 4
    save_atomically(Path(path), lambda copy: mp3.save(str(copy), v2_version=version))


def _load(path: Path) -> MP3:
    # translate=False keeps v2.3 frames (TYER, TDAT, ...) as stored, so saving the tag back at
    # its own version writes every other frame unchanged.
    return MP3(str(path), translate=False)


def _put_geob(mp3: MP3, key: str, data: bytes) -> None:
    mp3.tags.add(GEOB(encoding=0, mime="application/octet-stream", desc=key, data=data))
