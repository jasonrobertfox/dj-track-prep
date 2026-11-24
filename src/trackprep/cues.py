"""Pick up to eight cue points from a track analysis.

Pads 1 to 4 are what a 4-pad controller shows. Pads 5 to 8 are only seen on a bigger
controller, so they are decided after pads 1 to 4 and can never move or remove them.
"""
from __future__ import annotations

import math

from trackprep.models import Analysis, Cue, Section

MIN_DURATION = 30.0  # seconds; shorter tracks get pads 1 and 8 only
MAX_DURATION = 15 * 60.0  # seconds; longer tracks get pads 1 and 8 only
MIN_SECTIONS = 2
MIN_ENERGY_CHANGE_DB = 3.0
SNAP_TO_DOWNBEAT_BEATS = 2
MIN_GAP_BARS = 4
BEATS_PER_BAR = 4

PADS: dict[int, tuple[str, str]] = {
    1: ("Start", "#CCCCCC"),
    2: ("Drop", "#CC0000"),
    3: ("Break", "#0000CC"),
    4: ("Outro", "#00CC00"),
    5: ("Build", "#CCCC00"),
    6: ("Drop 2", "#CC8800"),
    7: ("Break 2", "#00CCCC"),
    8: ("End", "#8800CC"),
}

_DROP_LABELS = ("chorus",)
_BREAK_LABELS = ("break", "bridge")


def pick_cues(a: Analysis) -> list[Cue]:
    """Choose cue points for `a`, sorted by pad, at most one per pad."""
    grid = a.downbeats or a.beats
    kept: dict[int, float] = {1: grid[0] if grid else 0.0}
    if grid:
        kept[8] = grid[-1]

    if a.bpm <= 0:  # no tempo: no bar lengths to space or snap cues with
        return _to_cues(kept)
    if a.duration < MIN_DURATION or a.duration > MAX_DURATION or len(a.sections) < MIN_SECTIONS:
        return _to_cues(kept)

    sections = sorted(a.sections, key=lambda s: s.start)
    curve = sorted(a.energy_curve)
    min_gap = MIN_GAP_BARS * BEATS_PER_BAR * 60.0 / a.bpm
    spots: dict[int, float] = {}  # unsnapped spot each kept pad was chosen from

    def keep(pad: int, spot: float | None) -> None:
        if spot is None:
            return
        seconds = _snap(spot, a)
        if any(abs(seconds - other) < min_gap for other in kept.values()):
            return
        kept[pad] = seconds
        spots[pad] = spot

    # Pad 2: first chorus, else the biggest energy rise.
    chorus = _first(sections, _DROP_LABELS, after=-math.inf)
    rise_block = None
    if chorus is not None:
        keep(2, chorus.start)
    else:
        rise_block = _biggest_change(curve, rising=True, after=-math.inf)
        keep(2, curve[rise_block][0] if rise_block is not None else None)

    # Pad 3: first break or bridge after pad 2, else the biggest energy fall after it.
    if 2 in kept:
        brk = _first(sections, _BREAK_LABELS, after=spots[2])
        if brk is not None:
            keep(3, brk.start)
        else:
            fall_block = _biggest_change(curve, rising=False, after=spots[2])
            keep(3, curve[fall_block][0] if fall_block is not None else None)

    # Pad 4: outro, else the start of the last section.
    outro = _first(sections, ("outro",), after=-math.inf)
    keep(4, outro.start if outro is not None else sections[-1].start)

    # Pad 5: the section just before pad 2, or the energy block before the rise.
    if 2 in kept:
        if chorus is not None:
            before = next((s for s in sections if math.isclose(s.end, chorus.start, abs_tol=1e-6)), None)
            keep(5, before.start if before is not None else None)
        else:
            keep(5, curve[rise_block - 1][0])

    # Pad 6: next chorus after pad 3. Pad 7: next break or bridge after pad 6.
    if 3 in kept:
        drop2 = _first(sections, _DROP_LABELS, after=spots[3])
        keep(6, drop2.start if drop2 is not None else None)
    if 6 in kept:
        break2 = _first(sections, _BREAK_LABELS, after=spots[6])
        keep(7, break2.start if break2 is not None else None)

    return _to_cues(kept)


def _first(sections: list[Section], labels: tuple[str, ...], after: float) -> Section | None:
    """The first section with one of `labels` that starts after `after` seconds."""
    return next((s for s in sections if s.label in labels and s.start > after), None)


def _biggest_change(curve: list[tuple[float, float]], rising: bool, after: float) -> int | None:
    """Index of the block that starts the biggest rise (or fall) of at least 3 dB.

    Only blocks starting after `after` seconds count. Ties go to the earliest block.
    """
    best: int | None = None
    best_change = MIN_ENERGY_CHANGE_DB
    for i in range(1, len(curve)):
        start, db = curve[i]
        if start <= after:
            continue
        change = db - curve[i - 1][1] if rising else curve[i - 1][1] - db
        if change >= best_change and (best is None or change > best_change):
            best, best_change = i, change
    return best


def _snap(spot: float, a: Analysis) -> float:
    """Nearest downbeat within 2 beats of `spot`, otherwise the nearest beat."""
    if a.downbeats:
        downbeat = min(a.downbeats, key=lambda d: abs(d - spot))
        if abs(downbeat - spot) <= SNAP_TO_DOWNBEAT_BEATS * 60.0 / a.bpm:
            return downbeat
    grid = a.beats + a.downbeats
    if not grid:
        return spot
    return min(grid, key=lambda b: abs(b - spot))


def _to_cues(kept: dict[int, float]) -> list[Cue]:
    return [Cue(pad, kept[pad], *PADS[pad]) for pad in sorted(kept)]
