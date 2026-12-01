"""Changes made in Serato come back into the tool's record (R113).

Jason asked for "two way saving for adjustments ... you already have a convention to flag
cues that i manualy set, you could do the same for serato". Until now a file whose cues
had been changed in Serato was only left alone: the review page went on showing the
tool's own older cues for it and refused to edit it. Now the record takes what the file
holds:

- a cue moved, renamed or recolored in Serato is his: marked placed by hand (`edited`),
  marked as set in Serato (`by = "serato"`), keeping the pick it stood in for, so no later
  cue model moves it, and its color is kept (a Serato color is never painted over);
- a cue added in Serato on an empty pad is his, standing in for no pick (`ADDED`);
- a cue taken off in Serato is gone, and a pick of the tool's is remembered as deleted so
  no later cue model puts it back.

**An older copy is not an edit.** A file can come back holding cues the tool wrote before:
a Google Drive sync conflict, or Serato writing back the cues it remembered from an
earlier load. Taken as his edits, that would pin old picks as his and delete newer ones.
So the record keeps every cue the tool has had for the track (`written`: each as pad,
milliseconds, name, color), and a cue in the file that is one of those, but not the one
the record has now, is old, not his. A file holding nothing new is an older copy
(`STALE`): it is not taken in, and the callers put the current cues back. Only removing
cues, with everything else as the record has it, is his. Names from cue models before
R106 ("Start" on a pad, "Bridge", "Highs in") also count as the tool's own.

The start marker is the tool's own (Serato has none) and is never touched. Loops already
come from the file each time. The file itself is never written here: only the record.
"""
from __future__ import annotations

from dataclasses import replace

from trackprep.cues import ADDED, OLD_NAMES, START, START_PAD, UNSURE, stands_in
from trackprep.models import Cue

SERATO = "serato"
STALE = "stale"


def key(c: Cue) -> tuple[int, int, str, str]:
    """A hot cue as a file holds it: pad, time in whole milliseconds, name, color."""
    return (c.pad, round(c.seconds * 1000), c.name, c.color.upper())


def _the_tools(k: tuple[int, int, str, str], written: set) -> bool:
    base = k[2].removesuffix(UNSURE).rstrip("0123456789").rstrip()
    return k in written or base == START or base in OLD_NAMES


def adopt(saved: list[Cue], in_file: list[Cue], written=frozenset()):
    """What to do about the file's hot cues, against the record's (`saved`):

    - None: they are the record's already;
    - STALE: they are an older set the tool wrote (nothing new, nothing only removed);
    - (cues, removed): his changes, as the record should now be, and where each pick he
      took off was (so no later cue model puts it back).
    """
    record = {c.pad: c for c in saved if c.pad != START_PAD}
    there = {c.pad: c for c in in_file if 1 <= c.pad <= 8}
    mine_keys = {key(c) for c in record.values()}
    file_keys = {key(c) for c in there.values()}
    if file_keys == mine_keys:
        return None
    new = [k for k in file_keys - mine_keys if not _the_tools(k, written)]
    if not new and not file_keys <= mine_keys:
        return STALE  # nothing of his in it, and cues the record no longer has: an old copy
    out = [c for c in saved if c.pad == START_PAD]
    removed: list[float] = []
    only_removed = not new  # every cue in the file is one the record has: he took some off
    for pad in range(1, 9):
        mine, theirs = record.get(pad), there.get(pad)
        if theirs is None:
            if mine is not None:
                if only_removed or not any(_the_tools(k, written) and k not in mine_keys for k in file_keys):
                    if stands_in(mine):
                        removed.append(round(mine.origin if mine.origin is not None and mine.origin >= 0
                                             else mine.seconds, 3))
                    continue
                out.append(mine)  # an older copy is mixed in: not taken as his removal
            continue
        k = key(theirs)
        if mine is not None and k == key(mine):
            out.append(mine)
            continue
        if _the_tools(k, written):
            if mine is not None:
                out.append(mine)  # an old cue of the tool's: the record's stands
            continue
        if mine is None:
            origin = ADDED
        elif mine.origin is not None:
            origin = mine.origin  # it still stands in for the pick it did
        else:
            origin = mine.seconds if stands_in(mine) else ADDED
        out.append(replace(theirs, edited=True, origin=origin, by=SERATO))
    return sorted(out, key=lambda c: c.pad), removed
