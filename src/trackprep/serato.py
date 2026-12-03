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
import struct
from pathlib import Path

from mutagen.id3 import GEOB
from mutagen.mp3 import MP3
from serato_tools.crate import Crate
from serato_tools.track_cues_v1 import TrackCuesV1
from serato_tools.track_cues_v2 import TrackCuesV2

from trackprep.atomic import save_atomically
from trackprep.config import Settings
from trackprep.cues import START_PAD, hot_cues
from trackprep.models import Cue, Loop
from trackprep.tags import set_start

CRATE_NAME = "Set Bucket"
PADS = range(1, 9)  # controller pad n is Serato hot cue index n - 1
LOOP_SLOTS = range(1, 9)  # saved loop n is Serato loop index n - 1
# The fixed bytes of a saved loop in "Serato Markers2", as Serato writes them: four 0xFF,
# then the loop's color (Serato's own blue for a new loop).
_LOOP_PAD = b"\xff\xff\xff\xff"
_LOOP_COLOR = b"\x00\x27\xaa\xe1"
_V1_CUE_SLOTS = 5  # the older "Serato Markers_" frame: five cues, then the loops

_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")


class _Markers2(TrackCuesV2):
    """serato-tools' reader and writer for the "Serato Markers2" frame, made safe for a long
    frame.

    serato-tools 2.4.0 pads the frame with zero bytes up to 470 bytes and finds the end of
    its text by the first zero byte. A frame longer than that gets no padding from it, so
    it has no zero byte, and serato-tools then cannot read back what it wrote: every cue
    in the file would look unreadable. Hot cues alone never reach 470 bytes; four saved
    loops beside seven cues do. Here a long frame always ends in one zero byte, a frame
    without one (from other software) is still read, and nothing is handed back to be
    saved unless it reads back exactly as it was meant.
    """

    def _parse(self, data: bytes):
        if b"\x00" not in data[self.VERSION_LEN:]:
            data = bytes(data) + b"\x00"
        try:
            return list(super()._parse(data))
        except (AssertionError, struct.error) as e:  # how serato-tools fails on a damaged frame
            raise ValueError(f"Serato Markers2 cannot be read: {e!r}") from e

    def _dump(self) -> None:
        super()._dump()
        if not self.raw_data.endswith(b"\x00"):
            self.raw_data += b"\x00"
        back = [e.dump() for e in _Markers2(self.raw_data).entries]
        if back != [e.dump() for e in self.entries]:
            raise ValueError("the cue frame would not read back as written; nothing was saved")


def has_cues(path: Path) -> bool:
    """True when the file holds any hot cue, in either Serato marker frame."""
    mp3 = _load(path)
    return bool(_v2_cue_entries(_Markers2(mp3))) or bool(_v1_set_cue_slots(TrackCuesV1(mp3)))


def read_cues(path: Path) -> list[Cue]:
    """Hot cues from the "Serato Markers2" frame, ordered by pad."""
    entries = _v2_cue_entries(_Markers2(_load(path)))
    return sorted((_to_cue(e) for e in entries), key=lambda c: c.pad)


def read_loops(path: Path) -> list[Loop]:
    """Saved loops from the "Serato Markers2" frame, ordered by slot."""
    entries = _v2_loop_entries(_Markers2(_load(path)))
    return sorted((_to_loop(e) for e in entries), key=lambda l: l.slot)


def loop_slots(path: Path) -> list[int]:
    """The slots that hold a saved loop now, in either Serato marker frame, in order."""
    mp3 = _load(path)
    return sorted(_used_loop_slots(_Markers2(mp3), TrackCuesV1(mp3)))


class LoopSlotTaken(ValueError):
    """The slot already holds a saved loop. The tool never writes over one."""


def add_loop(path: Path, loop: Loop) -> None:
    """Write one saved loop into its slot. A slot that already holds a loop, in either
    marker frame, is never written over: that raises LoopSlotTaken and leaves the file as
    it was. Hot cues, the other loops, the track color and every other frame are kept.

    A file Serato has saved also carries the older "Serato Markers_" frame, and Serato goes
    by that one where the two differ. So when the file has it, the loop is set there too,
    in the same save; a file without it is not given one."""
    _validate_loop(loop)
    mp3 = _load_for_writing(path)
    v2 = _Markers2(mp3)
    v1 = TrackCuesV1(mp3)
    if loop.slot in _used_loop_slots(v2, v1):
        raise LoopSlotTaken(f"loop slot {loop.slot} is already in use")
    older = _v1_with_loop(v1, loop)  # raises, before anything is changed, if it cannot hold it
    _put_loop_entries(mp3, v2, _v2_loop_entries(v2) + [_to_loop_entry(loop)])
    if older is not None:
        _put_geob(mp3, TrackCuesV1.GEOB_KEY, older)
    _save(mp3, path)


def remove_loop(path: Path, loop: Loop) -> bool:
    """Take out the saved loop in `loop.slot`, but only when it is this very loop: same
    start and end. False, with nothing written, when the slot is empty or holds another
    loop, so a loop set or changed in the DJ software is never removed."""
    mp3 = _load_for_writing(path)
    v2 = _Markers2(mp3)
    v1 = TrackCuesV1(mp3)
    loops = _v2_loop_entries(v2)
    keep = [e for e in loops if not _to_loop(e).same_as(loop)]
    older = _v1_without_loop(v1, loop)  # its copy in the older frame, when it is the same loop
    if len(keep) == len(loops) and older is None:
        return False
    if len(keep) != len(loops):
        _put_loop_entries(mp3, v2, keep)
    if older is not None:
        _put_geob(mp3, TrackCuesV1.GEOB_KEY, older)
    _save(mp3, path)
    return True


def move_loop(path: Path, old: Loop, new: Loop) -> bool:
    """Put `new` in place of `old`, in the same slot, in one save. Only when that slot holds
    this very `old` loop: otherwise False and nothing is written, so a loop changed in the
    DJ software is never replaced."""
    if new.slot != old.slot:
        raise ValueError("a moved loop keeps its slot")
    _validate_loop(new)
    mp3 = _load_for_writing(path)
    v2 = _Markers2(mp3)
    v1 = TrackCuesV1(mp3)
    loops = _v2_loop_entries(v2)
    keep = [e for e in loops if not _to_loop(e).same_as(old)]
    if len(keep) == len(loops):
        return False
    older = None
    if v1.raw_data:
        cleared = _v1_without_loop(v1, old)
        base = TrackCuesV1(cleared) if cleared is not None else v1
        i = _v1_loop_index(base, new.slot)
        if i is not None and base.entries[i].start_position_set:
            return False  # the older frame holds another loop in that slot: not the tool's
        older = _v1_with_loop(base, new)
    _put_loop_entries(mp3, v2, keep + [_to_loop_entry(new)])
    if older is not None:
        _put_geob(mp3, TrackCuesV1.GEOB_KEY, older)
    _save(mp3, path)
    return True


class OldMarkersOnly(ValueError):
    """The file's hot cues are only in the older "Serato Markers_" frame, which the tool
    does not merge into: it would have to rewrite them."""


def cue_pads(path: Path) -> list[int]:
    """The pads that hold a hot cue now, in either Serato marker frame, in order."""
    mp3 = _load(path)
    pads = {e.index + 1 for e in _v2_cue_entries(_Markers2(mp3))}
    pads |= {slot + 1 for slot in _v1_set_cue_slots(TrackCuesV1(mp3))}
    return sorted(pads)


def empty_pads(path: Path, saved: list[Cue]) -> list[Cue]:
    """The cues in `saved` whose pad holds no hot cue in the file now, in either frame
    (the `cue_pads` rule).

    Raises OldMarkersOnly when the file's cues are only in the older frame.
    """
    mp3 = _load(path)
    current = _v2_cue_entries(_Markers2(mp3))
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
    v2 = _Markers2(mp3)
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
    v2 = _Markers2(mp3)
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


def _validate_loop(loop: Loop) -> None:
    if loop.slot not in LOOP_SLOTS:
        raise ValueError(f"loop slot must be 1..8, got {loop.slot}")
    if not (0 <= loop.start < loop.end):
        raise ValueError(f"a loop must start at 0 or later and end after it starts, got "
                         f"{loop.start}..{loop.end}")
    if round(loop.end * 1000) <= round(loop.start * 1000) or round(loop.end * 1000) >= 2 ** 32:
        raise ValueError(f"loop {loop.start}..{loop.end} cannot be held in the file")


def _to_loop_entry(loop: Loop) -> TrackCuesV2.LoopEntry:
    return TrackCuesV2.LoopEntry(
        b"\x00", loop.slot - 1, round(loop.start * 1000), round(loop.end * 1000),
        _LOOP_PAD, _LOOP_COLOR, 0, False, loop.name,
    )


def _to_loop(entry: TrackCuesV2.LoopEntry) -> Loop:
    return Loop(entry.index + 1, entry.startposition / 1000, entry.endposition / 1000, entry.name)


def _v2_loop_entries(v2: TrackCuesV2) -> list[TrackCuesV2.LoopEntry]:
    return [e for e in v2.entries if isinstance(e, TrackCuesV2.LoopEntry)]


def _used_loop_slots(v2: TrackCuesV2, v1: TrackCuesV1) -> set[int]:
    """Slots holding a saved loop in either frame. The older frame lists its loops after
    its five cues."""
    used = {e.index + 1 for e in _v2_loop_entries(v2)}
    used |= {i - _V1_CUE_SLOTS + 1 for i, e in enumerate(v1.entries)
             if type(e) is TrackCuesV1.Entry and e.type == TrackCuesV1.EntryType.LOOP
             and e.start_position_set}
    return used


def _serato32(value: int) -> bytes:
    """A 24-bit number as the four 7-bit bytes the older frame keeps a position in."""
    a, b, c = value.to_bytes(3, "big")
    return bytes([a >> 5, ((b >> 6) | (a << 2)) & 0x7F, ((c >> 7) | (b << 1)) & 0x7F, c & 0x7F])


def _v1_loop_index(v1: TrackCuesV1, slot: int) -> int | None:
    """Where loop `slot` sits among the older frame's entries, or None when it has no such
    entry. That frame lists five cues, then its loops."""
    i = _V1_CUE_SLOTS + slot - 1
    if i < len(v1.entries):
        entry = v1.entries[i]
        if type(entry) is TrackCuesV1.Entry and entry.type == TrackCuesV1.EntryType.LOOP:
            return i
    return None


def _v1_with_loop(v1: TrackCuesV1, loop: Loop) -> bytes | None:
    """The older frame's bytes with `loop` set in its slot, or None when the file has no
    older frame. Only that entry's two positions change. Edited on the raw bytes, as
    `_blank_v1_cues` does, and read back before it is handed on."""
    if not v1.raw_data:
        return None
    i = _v1_loop_index(v1, loop.slot)
    start, end = round(loop.start * 1000), round(loop.end * 1000)
    if i is None or end >= 2 ** 24:
        raise ValueError(f'the file\'s older "Serato Markers_" frame cannot hold loop {loop.slot}')
    data = bytearray(v1.raw_data)
    at = _V1_HEADER + _V1_ENTRY * i
    data[at:at + len(_V1_LOOP_UNSET)] = b"\x00" + _serato32(start) + b"\x00" + _serato32(end)
    try:
        back = TrackCuesV1(bytes(data)).entries[i]
        good = (back.start_position_set and back.end_position_set
                and _v1_ms(back.start_position) == start and _v1_ms(back.end_position) == end)
    except (AssertionError, struct.error, IndexError, TypeError) as e:
        raise ValueError(f'the older "Serato Markers_" frame would not read back: {e!r}') from e
    if not good:
        raise ValueError('the older "Serato Markers_" frame would not read back as written')
    return bytes(data)


def _v1_without_loop(v1: TrackCuesV1, loop: Loop) -> bytes | None:
    """The older frame's bytes with `loop`'s slot unset, when that slot holds this very
    loop there; None when it does not, so a loop changed in the DJ software stays."""
    i = _v1_loop_index(v1, loop.slot) if v1.raw_data else None
    if i is None:
        return None
    entry = v1.entries[i]
    if not (entry.start_position_set and entry.end_position_set
            and _v1_ms(entry.start_position) == round(loop.start * 1000)
            and _v1_ms(entry.end_position) == round(loop.end * 1000)):
        return None
    data = bytearray(v1.raw_data)
    at = _V1_HEADER + _V1_ENTRY * i
    data[at:at + len(_V1_LOOP_UNSET)] = _V1_LOOP_UNSET
    return bytes(data)


def _v1_ms(position) -> int:
    """A position from the older frame as milliseconds, whether serato-tools hands it over
    as a number or as bytes."""
    return position if isinstance(position, int) else int.from_bytes(position, "big")


def _put_loop_entries(mp3: MP3, v2: TrackCuesV2, loops: list[TrackCuesV2.LoopEntry]) -> None:
    """Make `loops` the frame's saved loops, sorted by slot; every other entry is kept in
    place. Serato lists the track color first, then cues, then loops."""
    _refuse_unsafe(v2)
    kept = [e for e in v2.entries if not isinstance(e, TrackCuesV2.LoopEntry)]
    cues = [i for i, e in enumerate(kept) if isinstance(e, TrackCuesV2.CueEntry)]
    at = cues[-1] + 1 if cues else next(
        (i for i, e in enumerate(kept) if not isinstance(e, TrackCuesV2.ColorEntry)), len(kept))
    v2.entries = kept[:at] + sorted(loops, key=lambda e: e.index) + kept[at:]
    v2._dump()  # serato-tools' encoder; it has no public method for adding entries
    if mp3.tags is None:
        mp3.add_tags()
    _put_geob(mp3, TrackCuesV2.GEOB_KEY, v2.raw_data)


def _refuse_unsafe(v2: TrackCuesV2) -> None:
    unsafe = [e for e in v2.entries if isinstance(e, (TrackCuesV2.UnknownEntry, TrackCuesV2.FlipEntry))]
    if unsafe:
        # serato-tools 2.4.0 cannot re-encode these (it drops an unknown entry's name and
        # raises on FLIP), so rewriting the frame would lose them.
        raise ValueError(f"Serato Markers2 holds entries that cannot be rewritten safely: {unsafe}")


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
_V1_LOOP_UNSET = _V1_UNSET * 2  # a loop's start and its end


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
    _refuse_unsafe(v2)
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
