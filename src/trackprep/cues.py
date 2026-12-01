"""Pick up to eight cue points from a track analysis.

Pads 1 to 4 are what a 4-pad controller shows, so they hold the four most useful cues, in
time order: normally the start, the first drop, the first breakdown and the way out. Pads
5 to 8 hold the rest, also in time order. A repeat is numbered (Drop 2).

Names come from two places (R82). Where the kick and bass go is measured from the audio: a
section with them stripped out is a Breakdown, and the section where they come back is a
Drop. Every other section keeps the section model's own word (Verse, Chorus, Bridge, ...),
which is what fits a song with no breakdown in it. The first version gave each pad a fixed
job (2 Drop, 3 Break, 4 Outro, 5 Build, ...) and named sections for things they were not;
see R75 and R78 in docs/decisions.md.
"""
from __future__ import annotations

import re
import statistics

from trackprep.energy import band_changes
from trackprep.models import Analysis, Cue, Section

# The version of the way cues are chosen. Raise it by one whenever a change here, in
# `agreement.py` or in `energy.band_changes` would give a track different cues: every track
# records the version that chose its cues, and the background worker (`recue.py`) brings
# the ones behind up to date while the tool runs.
#   1  R96: the rules as of 2026-12-01 (drop and breakdown from the bass, band changes,
#      a drop is a return, cues placed by hand kept).
MODEL_VERSION = 1

MIN_DURATION = 30.0  # seconds; shorter tracks get the start cue only
MAX_DURATION = 15 * 60.0  # seconds; longer tracks get the start cue only
MIN_SECTIONS = 2
MIN_ENERGY_CHANGE_DB = 3.0
SNAP_TO_DOWNBEAT_BEATS = 2
MIN_GAP_BARS = 4
BEATS_PER_BAR = 4
MAX_CUES = 8
MAIN_PADS = 4  # the pads a small controller has
# A first beat later than this means the track opens without one: the start cue goes to the
# top of the file and the first bar gets a cue of its own.
LATE_FIRST_BEAT = 4.0  # seconds

START, BEAT_IN = "Start", "Beat in"
UNSURE = "?"  # ends the name of a cue no second listener agreed with
ENERGY_UP, ENERGY_DOWN = "Energy up", "Energy down"

DROP, BREAKDOWN, INTRO, OUTRO = "Drop", "Breakdown", "Intro", "Outro"
# A change in one range of the track that no section starts at (R89): the lows, mids or
# highs coming in or dropping out.
BAND_CUES = {("low", True): "Lows in", ("low", False): "Lows out",
             ("mid", True): "Mids in", ("mid", False): "Mids out",
             ("high", True): "Highs in", ("high", False): "Highs out"}
# The short code shown for a cue where there is no room for its name: S, B, D, D2.
SHORT = {"Start": "S", "Beat in": "BI", "Intro": "IN", "Verse": "V", "Chorus": "C",
         "Drop": "D", "Breakdown": "B", "Break": "BK", "Bridge": "BR", "Inst": "I",
         "Solo": "SO", "Outro": "O", "Energy up": "E+", "Energy down": "E-",
         "Lows in": "L+", "Lows out": "L-", "Mids in": "M+", "Mids out": "M-",
         "Highs in": "H+", "Highs out": "H-"}
# A section's start is moved to the bar where the bands actually change, when that is
# within this many bars of where the section model put it.
REFINE_BARS = 2

# Section label from the structure model -> the kind of cue it becomes when the audio does
# not say Drop or Breakdown.
KINDS: dict[str, str] = {
    "intro": INTRO, "verse": "Verse", "chorus": "Chorus", "break": "Break",
    "bridge": "Bridge", "inst": "Inst", "solo": "Solo", "outro": OUTRO,
}
COLORS: dict[str, str] = {
    START: "#CCCCCC", BEAT_IN: "#8800CC", INTRO: "#CCCCCC", "Verse": "#0000CC",
    DROP: "#CC0000", BREAKDOWN: "#00CCCC", "Chorus": "#CC00CC", "Break": "#0088CC",
    "Bridge": "#0088CC", "Inst": "#CC8800", "Solo": "#CCCC00", OUTRO: "#00CC00",
    ENERGY_UP: "#CC0000", ENERGY_DOWN: "#00CCCC",
    "Lows in": "#AA4444", "Lows out": "#AA4444", "Mids in": "#44AA44", "Mids out": "#44AA44",
    "Highs in": "#4466CC", "Highs out": "#4466CC",
}
# When a track has more sections than pads, the first of each kind is kept before the
# second of any, and within a round the kinds are taken in this order.
_PRIORITY = (DROP, BREAKDOWN, "Chorus", "Verse", "Bridge", "Break", "Inst", "Solo", INTRO,
             OUTRO)

# Telling a breakdown from a drop (R82). A section's bass is the median of its bars' bass
# level, set against the track's own full level (the 85th percentile of all its bars).
# Measured on 129 of Jason's tracks, sections fall into two clear heaps: within a decibel
# or two of full, or 10 to 25 dB under it.
FULL_PERCENTILE = 85
THIN_DB = -8.0  # this far under full, or further: the kick and bass are out
FULL_DB = -4.0  # this close to full, or closer: they are in
MIN_BARS = 4  # a section shorter than this is not judged
# A track whose bass band is this far under its overall level has no kick or bassline to
# speak of (a voice and a guitar, say), so nothing in it is called a drop or a breakdown.
MAX_BASS_UNDER_LEVEL = 12.0
_EDGE = 0.3  # seconds a section boundary may sit off a bar line and still own the bar
_THIN, _FULL = "thin", "full"
# A drop runs on through full sections the model calls by the name it started with, or
# by one of these, so the bars after a drop do not get a cue of their own.
_DROP_RUNS_THROUGH = ("chorus", "inst")
# The first full section of a track counts as a drop only when the model calls it one of
# these. Measured on Jason's library (R96): of 76 tracks with two or more "drops", 48 had
# a first one that nothing full came before, and loudness cannot rank them (every section
# of a modern master sits within a decibel).
_FIRST_ENTRY_IS_A_DROP = ("chorus", "inst")


def short_name(name: str) -> str:
    """The short code for a cue name: "Drop 2" is D2, "Breakdown?" is B?."""
    unsure = name.endswith(UNSURE)
    base, number = re.fullmatch(r"(.*?)(?: (\d+))?", name[:-1] if unsure else name).groups()
    return SHORT.get(base, base[:2].upper()) + (number or "") + (UNSURE if unsure else "")


def spots(a: Analysis) -> list[float]:
    """Where `a`'s sections change, in seconds, as cues would be placed: what
    `agreement.votes` is asked about."""
    if a.bpm <= 0 or len(a.sections) < MIN_SECTIONS:
        return []
    return sorted({_snap(start, a) for start, _, _ in groups(a)[1:]})


def drop_spots(a: Analysis) -> list[float]:
    """Where `a`'s drops start, in seconds, as cues would be placed: what
    `agreement.drop_beats` is asked about."""
    if a.bpm <= 0 or len(a.sections) < MIN_SECTIONS:
        return []
    return sorted({_snap(start, a) for start, _, kind in groups(a)[1:] if kind == DROP})


def pick_cues(a: Analysis, votes: dict[float, int | None] | None = None,
              moved: dict[float, float] | None = None) -> list[Cue]:
    """Choose cue points for `a`, at most eight: the best four on pads 1 to 4 in time
    order, the rest on pads 5 to 8 in time order.

    `votes` is what `agreement.votes` heard at each of `spots(a)`. A section change that
    got 0 votes is only the section model's word: it is chosen after every other one, and
    its name ends in "?". Without `votes`, or where a spot has None, nothing is marked.

    `moved` is what `agreement.drop_beats` found: for a drop whose first beat with the kick
    in is not where the section model put the section, the beat to use instead.
    """
    votes = votes or {}
    moved = moved or {}
    start, beat_in = _start(a)
    kept: list[tuple[float, str, str]] = [(start, START, START)]  # (seconds, name, kind)

    if a.bpm <= 0:  # no tempo: no bar lengths to space or snap cues with
        return _to_cues(kept)
    if a.duration < MIN_DURATION or a.duration > MAX_DURATION:
        return _to_cues(kept)

    min_gap = MIN_GAP_BARS * BEATS_PER_BAR * 60.0 / a.bpm

    def keep(spot: float, name: str, kind: str) -> None:
        if len(kept) >= MAX_CUES:
            return
        seconds = _snap(spot, a)
        if kind == DROP:
            seconds = moved.get(seconds, seconds)
        if seconds > a.duration - min_gap:  # too near the end to mix from
            return
        if any(abs(seconds - other) < min_gap for other, _, _ in kept):
            return
        kept.append((seconds, name + UNSURE if unsure(spot) else name, kind))

    def unsure(spot: float) -> bool:
        return votes.get(_snap(spot, a)) == 0

    if beat_in is not None:
        keep(beat_in, BEAT_IN, BEAT_IN)

    if len(a.sections) < MIN_SECTIONS:
        _keep_energy_changes(a, keep)
        return _to_cues(kept)

    later = groups(a)[1:]  # the first group is where the start cue already is
    if later:
        keep(*later[-1])  # the place to mix out from: the outro, or whatever comes last
    rounds: dict[str, list[tuple[float, str, str]]] = {}
    for group in later[:-1]:
        rounds.setdefault(group[2], []).append(group)
    for kind in rounds:  # stable: within a kind, the ones something else heard come first
        rounds[kind].sort(key=lambda g: unsure(g[0]))
    order = [rounds[kind][n]
             for n in range(max((len(g) for g in rounds.values()), default=0))
             for kind in _PRIORITY if n < len(rounds.get(kind, ()))]
    for group in sorted(order, key=lambda g: unsure(g[0])):  # stable: the unsure ones last
        keep(*group)
    for extra in _band_cues(a, later, min_gap):  # last: changes no section starts at
        keep(*extra)
    return _to_cues(kept)


def _band_cues(a: Analysis, taken: list[tuple[float, str, str]],
               min_gap: float) -> list[tuple[float, str, str]]:
    """(seconds, name, kind) for each bar where the lows, mids or highs come in or drop out
    and no section starts within four bars, biggest change first."""
    bars = a.bar_bands or []
    found, seen = [], {}
    for bar, band, db in sorted(band_changes(bars), key=lambda c: -abs(c[2])):
        seconds = bars[bar][0]
        if any(abs(seconds - start) < min_gap for start, _, _ in taken):
            continue
        if any(abs(seconds - other) < min_gap for other, _, _ in found):
            continue
        kind = BAND_CUES[(band, db > 0)]
        seen[kind] = seen.get(kind, 0) + 1
        found.append((seconds, kind if seen[kind] == 1 else f"{kind} {seen[kind]}", kind))
    return found


def _start(a: Analysis) -> tuple[float, float | None]:
    """Where the start cue goes, and where the beat comes in if that is later.

    Normally the start cue is the first bar. When the first beat is more than a few seconds
    in (a beatless opening), the start cue goes to the top of the file instead and the
    first bar is returned as the second value.
    """
    firsts = a.beats[:1] + a.downbeats[:1]
    if not firsts:
        return 0.0, None
    first_beat = min(firsts)
    first_bar = first_beat
    if a.downbeats and a.bpm > 0 and a.downbeats[0] - first_beat <= BEATS_PER_BAR * 60.0 / a.bpm:
        first_bar = a.downbeats[0]
    if first_beat > LATE_FIRST_BEAT:
        return 0.0, first_bar
    return first_bar, None


def groups(a: Analysis) -> list[tuple[float, str, str]]:
    """(start, name, kind) for each run of same-kind sections, in time order.

    The model splits a long chorus into several "chorus" sections; a run is one cue. A
    repeat of a kind is numbered: Drop, Drop 2, Drop 3.
    """
    found: list[tuple[float, str, str]] = []
    seen: dict[str, int] = {}
    last_kind = None
    for section, kind in _kinds(a):
        if kind is None or kind == last_kind:
            last_kind = kind if kind is not None else last_kind
            continue
        seen[kind] = seen.get(kind, 0) + 1
        name = kind if seen[kind] == 1 else f"{kind} {seen[kind]}"
        found.append((section.start, name, kind))
        last_kind = kind
    return _refined(a, found)


def _refined(a: Analysis, found: list[tuple[float, str, str]]) -> list[tuple[float, str, str]]:
    """`found` with each start after the first moved to the bar where the bands change,
    when the section model put it a bar or two off (R89).

    A start that already has a band change on its own bar stays. Otherwise the biggest
    change within `REFINE_BARS` bars is taken; for a drop that is the lows coming in, and
    for a breakdown or outro the lows going out, when there is one. A move never crosses
    the start before or the start after.

    A drop is never moved earlier (R92). What comes just before a drop is the build-up, and
    a bass riser in it reads as "the lows coming in" a bar or two before the drop itself:
    on Crave You (Adventure Club Remix) that put the cue two bars early, on the riser.
    """
    bars = a.bar_bands or []
    changes = band_changes(bars)
    if not changes:
        return found
    times = [bar[0] for bar in bars]
    wanted = {DROP: ("low", True), BREAKDOWN: ("low", False), OUTRO: ("low", False)}
    moved = list(found[:1])
    for n, (start, name, kind) in enumerate(found[1:], start=1):
        i = min(range(len(times)), key=lambda k: abs(times[k] - start))
        near = [c for c in changes if abs(c[0] - i) <= REFINE_BARS
                and not (kind == DROP and c[0] < i)]
        if near and not any(c[0] == i for c in near):
            best = [c for c in near if (c[1], c[2] > 0) == wanted.get(kind)] or near
            new = times[max(best, key=lambda c: abs(c[2]))[0]]
            before = moved[-1][0]
            after = found[n + 1][0] if n + 1 < len(found) else float("inf")
            if before < new < after:
                start = new
        moved.append((start, name, kind))
    return moved


def _kinds(a: Analysis) -> list[tuple[Section, str | None]]:
    """Each section, in time order, with what it is called (None for a label that gets no
    cue).

    The model's intro and outro keep their names. Of the rest: a section with the kick and
    bass out is a Breakdown, unless nothing full follows it before the end, when it is the
    Outro. A full section straight after a thin one is a Drop, and the drop runs on through
    the full sections after it (see `_DROP_RUNS_THROUGH`). Anything else keeps the model's
    word.

    A drop is a return, so the opening is treated apart: stripped sections before the
    first full one keep the model's word, and that first full section is a Drop only when
    the model calls it a chorus or an instrumental. Where the model hears a verse, the beat
    is only coming in.
    """
    sections = sorted(a.sections, key=lambda s: s.start)
    weights = _weights(a, sections)
    first_full = min((i for i, w in enumerate(weights) if w == _FULL), default=len(sections))
    last_full = max((i for i, w in enumerate(weights) if w == _FULL), default=-1)
    named: list[tuple[Section, str | None]] = []
    drop_label = None  # the model's label for the section the drop we are in began with
    for i, section in enumerate(sections):
        kind = KINDS.get(section.label)
        if kind in (None, INTRO, OUTRO):
            drop_label = None
        elif i < first_full:
            # The opening, before the kick and bass have been in at all: there is nothing
            # to break down from yet, so a stripped section here keeps the model's word.
            drop_label = None
        elif i == first_full and section.label not in _FIRST_ENTRY_IS_A_DROP:
            # The beat coming in for the first time is not a drop when the model hears a
            # verse there (R96): the song is starting, not paying off a build-up.
            drop_label = None
        elif weights[i] == _THIN:
            kind, drop_label = (OUTRO if i > last_full else BREAKDOWN), None
        elif weights[i] == _FULL and i > 0 and weights[i - 1] == _THIN:
            kind, drop_label = DROP, section.label
        elif weights[i] == _FULL and drop_label is not None and (
                section.label == drop_label or section.label in _DROP_RUNS_THROUGH):
            kind = DROP
        else:
            drop_label = None
        named.append((section, kind))
    return named


def _weights(a: Analysis, sections: list[Section]) -> list[str | None]:
    """For each section: thin (kick and bass out), full (in), or None (in between, too
    short to say, or a track with no bar levels or no bass to go by)."""
    nothing: list[str | None] = [None] * len(sections)
    bars = a.bar_levels or []
    if len(bars) < 2 * MIN_BARS:
        return nothing
    full_level = _percentile([level for _, level, _ in bars], FULL_PERCENTILE)
    full_bass = _percentile([bass for _, _, bass in bars], FULL_PERCENTILE)
    if full_level - full_bass > MAX_BASS_UNDER_LEVEL:
        return nothing
    weights = list(nothing)
    for i, section in enumerate(sections):
        inside = [bass for start, _, bass in bars
                  if section.start - _EDGE <= start < section.end - _EDGE]
        if len(inside) < MIN_BARS:
            continue
        under = statistics.median(inside) - full_bass
        if under <= THIN_DB:
            weights[i] = _THIN
        elif under >= FULL_DB:
            weights[i] = _FULL
    return weights


def _percentile(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * percent / 100.0
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _keep_energy_changes(a: Analysis, keep) -> None:
    """With no sections to go on: a cue at the biggest rise in level, and one at the
    biggest fall after it."""
    curve = sorted(a.energy_curve)
    rise = _biggest_change(curve, rising=True, after=float("-inf"))
    if rise is None:
        return
    keep(curve[rise][0], ENERGY_UP, ENERGY_UP)
    fall = _biggest_change(curve, rising=False, after=curve[rise][0])
    if fall is not None:
        keep(curve[fall][0], ENERGY_DOWN, ENERGY_DOWN)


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


def marks(cues: list[Cue]) -> list[tuple[int, float, str]]:
    """What identifies the hot cues in a set, whoever wrote them: pad, time to the hundredth
    and name, in order. This is what is compared between a file and the store."""
    return sorted((c.pad, round(c.seconds, 2), c.name) for c in cues if c.pad >= 1)


def with_edited(old: list[Cue], new: list[Cue], tolerance: float) -> list[Cue]:
    """The `new` picks, with each cue in `old` that the owner placed by hand standing in
    for the ONE pick it was moved from (R105).

    His cue keeps the time he gave it and stays marked as his. It takes the pad, name and
    color the model now gives that pick, so the pads keep their layout and no two cues
    share a name however the model renumbers. Every other pick keeps exactly the pad the
    model gave it, and none is dropped for being near his cue. So when the model picks the
    same cues as before, the track comes back exactly as it was saved.

    Which pick is "the one it was moved from": the pick nearest the cue's `origin` (the
    pick's own time when he moved it), within `tolerance` seconds (four bars: the model can
    shift a pick a bar or two between versions). A cue moved before origins were kept is
    matched by name, then by nearness to where it is now. Start always stands in for Start.

    A cue of his that matches no pick is still kept, on its own pad; a pick whose pad it
    holds moves to a free pad, or is left out when there is none.
    """
    mine = sorted((c for c in old if c.edited), key=lambda c: c.pad)
    if not mine:
        return new
    picks = sorted(new, key=lambda c: c.pad)
    used: set[int] = set()
    twins: list[int | None] = []
    for cue in mine:
        i = _twin(cue, picks, used, tolerance)
        if i is not None:
            used.add(i)
        twins.append(i)

    result: list[Cue] = []
    held: set[int] = set()
    for cue, i in zip(mine, twins):
        if i is None:
            continue
        pick = picks[i]
        result.append(Cue(pick.pad, cue.seconds, pick.name.removesuffix(UNSURE), pick.color,
                          True, pick.seconds))
        held.add(pick.pad)
    for cue, i in zip(mine, twins):  # his cues that stand in for nothing the model picks now
        if i is not None:
            continue
        pad = cue.pad if cue.pad not in held else next(
            (p for p in range(1, MAX_CUES + 1) if p not in held), None)
        if pad is None:
            continue  # more than eight of his own on one track cannot happen through the page
        result.append(Cue(pad, cue.seconds, cue.name, cue.color, True, cue.origin))
        held.add(pad)
    rest = [pick for i, pick in enumerate(picks) if i not in used]
    for pick in rest:
        if pick.pad not in held:
            result.append(pick)
            held.add(pick.pad)
    for pick in rest:  # a pick whose pad one of his loose cues holds: another pad, if any
        if any(c is pick for c in result):
            continue
        pad = next((p for p in range(1, MAX_CUES + 1) if p not in held), None)
        if pad is not None:
            result.append(Cue(pad, pick.seconds, pick.name, pick.color))
            held.add(pad)
    return sorted(result, key=lambda c: c.pad)


def _twin(cue: Cue, picks: list[Cue], used: set[int], tolerance: float) -> int | None:
    """The index in `picks` of the pick the hand-placed `cue` stands in for, or None."""
    free = [i for i in range(len(picks)) if i not in used]
    is_start = lambda c: c.name.removesuffix(UNSURE) == START  # noqa: E731
    if is_start(cue):
        return next((i for i in free if is_start(picks[i])), None)
    free = [i for i in free if not is_start(picks[i])]
    near = tolerance + 1e-6  # so a pick exactly four bars off is not lost to rounding
    if cue.origin is not None:
        best = min(free, key=lambda i: abs(picks[i].seconds - cue.origin), default=None)
        return best if best is not None and abs(picks[best].seconds - cue.origin) <= near else None
    # Moved before origins were kept: the pick of the same name, else the nearest pick.
    name = cue.name.removesuffix(UNSURE)
    named = [i for i in free if picks[i].name.removesuffix(UNSURE) == name]
    best = min(named or free, key=lambda i: abs(picks[i].seconds - cue.seconds), default=None)
    if best is None or (not named and abs(picks[best].seconds - cue.seconds) > near):
        return None
    return best


def _to_cues(kept: list[tuple[float, str, str]]) -> list[Cue]:
    """`kept` is in the order the cues were chosen, most useful first: the first four go
    on pads 1 to 4 and the rest on the pads after, each set in time order."""
    ordered = sorted(kept[:MAIN_PADS]) + sorted(kept[MAIN_PADS:])
    return [Cue(pad, seconds, name, COLORS[kind])
            for pad, (seconds, name, kind) in enumerate(ordered, start=1)]
