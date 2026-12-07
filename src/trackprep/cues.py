"""Pick a start point and up to eight hot cues from a track analysis.

The start is a marker of its own: where the track begins. It is not a hot cue and takes no
pad (R106), so all eight pads are for places in the music. Pads 1 to 4 are what a 4-pad
controller shows, and each has a fixed job (R117): pad 1 is where the kick first comes in
(Beat in), pad 2 the first Breakdown, pad 3 the Drop out of it, and pad 4 the most useful
of the rest (normally the way out). A job with nothing to fill it goes to the next most
useful cue. Pads 5 to 8 hold the rest, in time order. A repeat is numbered (Drop 2).

There is one short, fixed set of names (`NAMES`, R106). Where the kick and bass go is
measured from the audio: a section with them stripped out is a Breakdown, and the section
where they come back is a Drop. Other sections are a Verse (the regular part of the track,
sung or not) or a Chorus (the hook), from the section model.
"""
from __future__ import annotations

import re
import statistics

from trackprep.models import Analysis, Cue, Section

# The version of the way cues are chosen. Raise it by one whenever a change here, in
# `agreement.py` or in `energy.band_changes` would give a track different cues: every track
# records the version that chose its cues, and the background worker (`recue.py`) brings
# the ones behind up to date while the tool runs.
#   1  R96: the rules as of 2026-12-01 (drop and breakdown from the bass, band changes,
#      a drop is a return, cues placed by hand kept).
#   2  R106: Start is a marker, not a hot cue. One fixed set of eight names. Section starts
#      are no longer shifted to a nearby band change, and band changes no longer get cues
#      of their own: of the 7 shifted cues Jason corrected, he put 5 back on the section
#      model's own bar and kept none.
#   3  R107: the picks are the same as 2. The start marker is also written into the file
#      as a tag, and raising the version is how every track gets visited once to get it.
#   4  R117: fixed jobs for pads 1 to 3: Beat in where the kick first comes in and stays
#      (always, not only after a beatless opening), the first Breakdown, the Drop out of
#      it. Pad 4 is the most useful of the rest, as pads 1 to 4 were chosen before.
MODEL_VERSION = 4

MIN_DURATION = 30.0  # seconds; shorter tracks get the start cue only
MAX_DURATION = 15 * 60.0  # seconds; longer tracks get the start cue only
MIN_SECTIONS = 2
MIN_ENERGY_CHANGE_DB = 3.0
SNAP_TO_DOWNBEAT_BEATS = 2
MIN_GAP_BARS = 4
BEATS_PER_BAR = 4
MAX_CUES = 8
MAIN_PADS = 4  # the pads a small controller has
# First breakdown to the drop out of it: a phrase of 8, 16 or 32 bars passes (R117; Jason
# chose these three over 32 alone, which flagged about 115 of his tracks).
STANDARD_BREAKDOWN_BARS = (8, 16, 32)
BREAKDOWN_SLACK_BARS = 1  # the section model can be a bar out either way
# A first beat later than this means the track opens without one: the start cue goes to the
# top of the file and the first bar gets a cue of its own.
LATE_FIRST_BEAT = 4.0  # seconds

START, BEAT_IN = "Start", "Beat in"
UNSURE = "?"  # ends the name of a cue no second listener agreed with
VERSE, CHORUS, DROP, BREAKDOWN, OUTRO, CUE = "Verse", "Chorus", "Drop", "Breakdown", "Outro", "Cue"
INTRO = "Intro"  # the opening, inside this module only: the start marker stands for it
START_PAD = 0  # the start marker's "pad": it is on none of the eight

# Every name a cue can have (R106), in the order a menu would list them. Jason asked for one
# standard set: "It's too many things." Cue is for a spot he marks that is none of the rest.
NAMES = (START, BEAT_IN, VERSE, CHORUS, DROP, BREAKDOWN, OUTRO, CUE)
# The short code shown where there is no room for the name: S, B, D, D2.
SHORT = {START: "S", BEAT_IN: "BI", VERSE: "V", CHORUS: "C", DROP: "D", BREAKDOWN: "B",
         OUTRO: "O", CUE: "Q"}
# The color each name starts with. Jason can change them on the settings page (R109); the
# colors he picks are in the store, and `palette` lays them over these.
COLORS: dict[str, str] = {
    START: "#CCCCCC", BEAT_IN: "#8800CC", VERSE: "#0000CC", CHORUS: "#CC00CC",
    DROP: "#CC0000", BREAKDOWN: "#00CCCC", OUTRO: "#00CC00", CUE: "#CC8800", INTRO: "#CCCCCC",
}
# The colors a hot cue can have: Serato's own eighteen, as serato-tools lists them. A color
# outside these may not show in Serato.
SERATO_COLORS = ("#CC0000", "#CC4400", "#CC8800", "#CCCC00", "#88CC00", "#44CC00", "#00CC00",
                 "#00CC44", "#00CC88", "#00CCCC", "#0088CC", "#0044CC", "#0000CC", "#4400CC",
                 "#8800CC", "#CC00CC", "#CC0088", "#CC0044")
# The names Jason can give a hot cue: every name but the start marker.
HOT_NAMES = tuple(n for n in (BEAT_IN, VERSE, CHORUS, DROP, BREAKDOWN, OUTRO, CUE))
# The `origin` of a cue he added himself: it stands in for no pick of the tool's.
ADDED = -1.0
# Names from before the standard set, for a cue Jason placed by hand under one of them and
# for showing a track the background worker has not reached yet: what each is called now.
OLD_NAMES = {"Intro": VERSE, "Inst": VERSE, "Solo": VERSE, "Break": BREAKDOWN, "Bridge": BREAKDOWN,
             "Energy up": DROP, "Energy down": BREAKDOWN,
             "Lows in": CUE, "Lows out": CUE, "Mids in": CUE, "Mids out": CUE,
             "Highs in": CUE, "Highs out": CUE}
# Section label from the structure model -> the kind of cue it becomes when the audio does
# not say Drop or Breakdown. An instrumental passage or a solo is a Verse: the regular part
# of the track. A bridge or a break is the song's breakdown.
KINDS: dict[str, str] = {
    "intro": INTRO, "verse": VERSE, "chorus": CHORUS, "break": BREAKDOWN,
    "bridge": BREAKDOWN, "inst": VERSE, "solo": VERSE, "outro": OUTRO,
}
# When a track has more sections than pads, the first of each kind is kept before the
# second of any, and within a round the kinds are taken in this order.
_PRIORITY = (DROP, BREAKDOWN, CHORUS, VERSE, OUTRO)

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
# When the model's instrumental or solo is the very first thing in the track, with no
# intro before it, it is the intro: the start marker stands for it, and the verse after it
# is the first Verse.
_OPENS_AS_INTRO = ("inst", "solo")


def _parts(name: str) -> tuple[str, str, bool]:
    """(the name itself, its number or "", whether it is marked unsure): "Drop 2?" is
    ("Drop", "2", True)."""
    unsure = name.endswith(UNSURE)
    base, number = re.fullmatch(r"(.*?)(?: (\d+))?", name[:-1] if unsure else name).groups()
    return base, number or "", unsure


def standard_name(name: str) -> str:
    """`name` in the standard set: a name from before it is given its new word, with its
    number and "?" kept. A name already in the set comes back as it is."""
    base, number, unsure = _parts(name)
    base = OLD_NAMES.get(base, base)
    return base + (f" {number}" if number else "") + (UNSURE if unsure else "")


def color_of(name: str, colors: dict[str, str] | None = None) -> str:
    """The color a cue of this name is given, from `colors` (a whole palette) or else the
    colors the names start with."""
    colors = colors or COLORS
    return colors.get(_parts(standard_name(name))[0], colors.get(CUE, COLORS[CUE]))


def stands_in(c: Cue) -> bool:
    """Whether a cue of his stands in for a pick of the tool's. A cue he added (`ADDED`)
    does not, and nor does one named Cue: a spot of his own, which marks no section."""
    return _parts(standard_name(c.name))[0] != CUE and not (c.origin is not None and c.origin < 0)


def as_in_file(cues: list[Cue]) -> list[tuple[int, float, str, str]]:
    """The hot cues as a file holds them, color included: what is compared before the tool
    rewrites a file's cues, so a color set in the DJ software is never undone."""
    return sorted((c.pad, round(c.seconds, 2), c.name, c.color.upper()) for c in cues if c.pad >= 1)


def palette(chosen: dict[str, str]) -> dict[str, str]:
    """Every name's color: the ones Jason chose on the settings page over the defaults."""
    return {**COLORS, **{name: color.upper() for name, color in chosen.items() if name in COLORS}}


def paint(cues: list[Cue], colors: dict[str, str]) -> list[Cue]:
    """`cues`, each in its name's color. Colors follow names, on every track (R109); a cue
    he set in Serato keeps the color it has there (R113)."""
    return [c if c.by or c.color.upper() == color_of(c.name, colors) else
            Cue(c.pad, c.seconds, c.name, color_of(c.name, colors), c.edited, c.origin, c.by)
            for c in cues]


def next_name(base: str, taken) -> str:
    """`base`, or `base 2`, `base 3` and so on: the first that is not in `taken`."""
    plain = {t.removesuffix(UNSURE) for t in taken}
    name, n = base, 1
    while name in plain:
        n += 1
        name = f"{base} {n}"
    return name


def short_name(name: str) -> str:
    """The short code for a cue name: "Drop 2" is D2, "Breakdown?" is B?."""
    base, number, unsure = _parts(standard_name(name))
    return SHORT.get(base, base[:2].upper()) + number + (UNSURE if unsure else "")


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
    """Choose the start marker (pad 0, not a hot cue) and at most eight hot cues for `a`:
    Beat in, the first Breakdown and the Drop out of it on pads 1 to 3, the most useful of
    the rest on pad 4, and the others on pads 5 to 8 in time order (see `_to_cues`).

    `votes` is what `agreement.votes` heard at each of `spots(a)`. A section change that
    got 0 votes is only the section model's word: it is chosen after every other one, and
    its name ends in "?". Without `votes`, or where a spot has None, nothing is marked.

    `moved` is what `agreement.drop_beats` found: for a drop whose first beat with the kick
    in is not where the section model put the section, the beat to use instead.
    """
    votes = votes or {}
    moved = moved or {}
    start, beat_in = _start(a)
    kept: list[tuple[float, str, str]] = []  # the hot cues: (seconds, name, kind)

    if a.bpm <= 0:  # no tempo: no bar lengths to space or snap cues with
        return _to_cues(start, kept)
    if a.duration < MIN_DURATION or a.duration > MAX_DURATION:
        return _to_cues(start, kept)

    min_gap = MIN_GAP_BARS * BEATS_PER_BAR * 60.0 / a.bpm

    def keep(spot: float, name: str, kind: str) -> None:
        if len(kept) >= MAX_CUES:
            return
        seconds = _snap(spot, a)
        if kind == DROP:
            seconds = moved.get(seconds, seconds)
        if seconds > a.duration - min_gap:  # too near the end to mix from
            return
        # The start marker is already there. The Beat in cue is let through: the marker is
        # on no pad, so without it nothing playable would mark the first beat.
        if kind != BEAT_IN and abs(seconds - start) < min_gap:
            return
        if any(abs(seconds - other) < min_gap for other, _, _ in kept):
            return
        kept.append((seconds, name + UNSURE if unsure(spot) else name, kind))

    def unsure(spot: float) -> bool:
        return votes.get(_snap(spot, a)) == 0

    # Pad 1: where the kick first comes in and stays. Without bar levels to tell, the
    # first bar (after a beatless opening, the first bar with a beat).
    kick = _first_kick(a)
    keep(kick if kick is not None else (beat_in if beat_in is not None else start),
         BEAT_IN, BEAT_IN)

    if len(a.sections) < MIN_SECTIONS:
        _keep_energy_changes(a, keep)
        return _to_cues(start, kept)

    later = groups(a)[1:]  # the first group is where the start cue already is
    # Pads 2 and 3: the first breakdown, and the drop out of it (the first drop after it).
    breakdown = next((g for g in later if g[2] == BREAKDOWN), None)
    drop = next((g for g in later if g[2] == DROP and breakdown is not None and g[0] > breakdown[0]),
                None) or next((g for g in later if g[2] == DROP), None)
    for group in (breakdown, drop):
        if group is not None:
            keep(*group)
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
    return _to_cues(start, kept)


def _first_kick(a: Analysis) -> float | None:
    """Where the kick and bass first come in and stay: the first bar of the first run of
    `MIN_BARS` bars whose bass is not stripped out (less than `THIN_DB` under the track's
    full bass). None without bar levels, for a track with no bass to go by, or when the
    bass never stays in."""
    bars = sorted(a.bar_levels or [])
    if len(bars) < 2 * MIN_BARS:
        return None
    full_level = _percentile([level for _, level, _ in bars], FULL_PERCENTILE)
    full_bass = _percentile([bass for _, _, bass in bars], FULL_PERCENTILE)
    if full_level - full_bass > MAX_BASS_UNDER_LEVEL:
        return None
    run = 0
    for i, (_, _, bass) in enumerate(bars):
        run = run + 1 if bass - full_bass > THIN_DB else 0
        if run == MIN_BARS:
            return bars[i - MIN_BARS + 1][0]
    return None


def breakdown_bars(cues: list[Cue], bpm: float) -> int | None:
    """How many bars from the first Breakdown cue to the first Drop cue after it, whoever
    placed them; None when there is no such pair or no tempo."""
    if bpm <= 0:
        return None
    def base(c: Cue) -> str:
        return _parts(standard_name(c.name))[0]
    hot = sorted((c for c in cues if c.pad != START_PAD), key=lambda c: c.seconds)
    down = next((c for c in hot if base(c) == BREAKDOWN), None)
    if down is None:
        return None
    up = next((c for c in hot if base(c) == DROP and c.seconds > down.seconds), None)
    if up is None:
        return None
    return round((up.seconds - down.seconds) * bpm / 60.0 / BEATS_PER_BAR)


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
    opening = True  # no section with a name yet
    for section, kind in _kinds(a):
        if opening and kind == VERSE and section.label in _OPENS_AS_INTRO:
            kind = INTRO  # an instrumental that opens the track is its intro, not a verse
        elif kind is not None:
            opening = False
        if kind is None or kind == last_kind:
            last_kind = kind if kind is not None else last_kind
            continue
        last_kind = kind
        if kind == INTRO and found:
            continue  # an "intro" the model hears later on is no cue; it still ends a run
        seen[kind] = seen.get(kind, 0) + 1
        name = kind if seen[kind] == 1 else f"{kind} {seen[kind]}"
        found.append((section.start, name, kind))
    return found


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
        if kind == BREAKDOWN and weights[i] == _FULL:
            # The model's "bridge" or "break" with the kick and bass measured in: nothing
            # is stripped, so it is not a Breakdown (R82). It reads as a verse.
            kind = VERSE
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
    """With no sections to go on: a Drop at the biggest rise in level, and a Breakdown at
    the biggest fall after it."""
    curve = sorted(a.energy_curve)
    rise = _biggest_change(curve, rising=True, after=float("-inf"))
    if rise is None:
        return
    keep(curve[rise][0], DROP, DROP)
    fall = _biggest_change(curve, rising=False, after=curve[rise][0])
    if fall is not None:
        keep(curve[fall][0], BREAKDOWN, BREAKDOWN)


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


def with_edited(old: list[Cue], new: list[Cue], tolerance: float,
                removed: tuple[float, ...] | list[float] = ()) -> list[Cue]:
    """The `new` picks, with everything the owner did by hand kept (R105, R109).

    A cue he touched -- moved, added, renamed or put on another pad -- is marked `edited`,
    and it comes back exactly as he left it: its time, its pad and its name. It stands in
    for the ONE pick it came from, so that pick does not appear a second time. A pick whose
    pad one of his cues holds moves to a free pad, or is left out when there is none. A pick
    that has the same name as one of his is given the next free number. A pick he deleted
    (`removed`: where each deleted pick was) is left out, so deleting a cue is for good.
    When the model picks the same cues as before, the track comes back exactly as saved.

    Which pick a cue of his came from: the pick nearest its `origin` (the pick's own time
    when he first touched it), within `tolerance` seconds (four bars: the model can shift a
    pick a bar or two between versions). A cue touched before origins were kept is matched
    by name, then by nearness. Start stands in for Start. A cue he added (`ADDED`), or a
    spot of his own named Cue, stands in for nothing.
    """
    mine = sorted((c for c in old if c.edited), key=lambda c: c.pad)
    picks = sorted(new, key=lambda c: c.pad)
    gone = _deleted(picks, removed, tolerance)
    if not mine and not gone:
        return new
    twins = _twins(mine, picks, tolerance, gone)
    used = {i for i in twins if i is not None} | gone

    result: list[Cue] = []
    held: set[int] = set()
    for cue, i in zip(mine, twins):
        # His cue as he left it. The origin follows its pick, so the next model is matched
        # against where that pick is now.
        origin = picks[i].seconds if i is not None else cue.origin
        name = standard_name(cue.name).removesuffix(UNSURE)
        result.append(Cue(cue.pad, cue.seconds, name, cue.color, True, origin, cue.by))
        held.add(cue.pad)
    displaced: list[Cue] = []
    for i, pick in enumerate(picks):
        if i in used:
            continue
        if pick.pad in held:
            if pick.pad != START_PAD:
                displaced.append(pick)  # one of his cues holds its pad
        else:
            result.append(pick)
            held.add(pick.pad)
    for pick in displaced:
        pad = next((p for p in range(1, MAX_CUES + 1) if p not in held), None)
        if pad is not None:
            result.append(Cue(pad, pick.seconds, pick.name, pick.color))
            held.add(pad)
    # His names stand. A pick with one of them takes the next free number, in time order.
    taken = {c.name for c in result if c.edited}
    final: list[Cue] = []
    for c in sorted(result, key=lambda c: (not c.edited, c.seconds)):
        plain = c.name.removesuffix(UNSURE)
        if not c.edited and plain in taken:
            plain = next_name(_parts(plain)[0], taken)
            c = Cue(c.pad, c.seconds, plain + (UNSURE if c.name.endswith(UNSURE) else ""),
                    c.color, c.edited, c.origin)
        taken.add(plain)
        final.append(c)
    return sorted(final, key=lambda c: c.pad)


def _deleted(picks: list[Cue], removed, tolerance: float) -> set[int]:
    """Indexes of the picks he deleted: for each place a deleted pick was, the pick nearest
    it within half of `tolerance` (two bars). Picks are never closer than four bars, so a
    neighbouring section is never taken for the deleted one. Never the start marker."""
    return set(deleted_where(picks, removed, tolerance).values())


def deleted_where(picks: list[Cue], removed, tolerance: float) -> dict[float, int]:
    """{where a deleted pick was: the index of the pick that is it now}. A model can move a
    section a bar or two; the store then notes the new place (`moved_removals`), so a
    deleted cue stays deleted however far it drifts over many versions."""
    near = tolerance / 2 + 1e-6
    found: dict[float, int] = {}
    for at in sorted(removed):
        left = [i for i, p in enumerate(picks) if i not in found.values() and p.pad != START_PAD
                and abs(p.seconds - at) <= near]
        if left:
            found[at] = min(left, key=lambda i: abs(picks[i].seconds - at))
    return found


def moved_removals(picks: list[Cue], removed, tolerance: float) -> list[tuple[float, float]]:
    """(where a deleted pick was noted, where it is now) for each that moved."""
    return [(at, round(picks[i].seconds, 3)) for at, i in deleted_where(picks, removed, tolerance).items()
            if abs(picks[i].seconds - at) > 1e-3]


def _twins(mine: list[Cue], picks: list[Cue], tolerance: float,
           skip: set[int] = frozenset()) -> list[int | None]:
    """For each hand-placed cue in `mine`, the index in `picks` of the pick it stands in
    for, or None. No pick is given to two cues.

    Start stands in for Start. A cue of his own (one named Cue, or made from an old
    band-change cue) stands in for nothing: it marks no section. Of the rest, the cues
    that remember their origin are matched nearest first, so each pick goes to the cue
    that was moved from it, and a cue whose own pick is gone cannot take a neighbour's.
    A cue moved before origins were kept is matched last: by name, else by nearness to
    where it is now.
    """
    twins: list[int | None] = [None] * len(mine)
    used: set[int] = set(skip)  # picks he deleted are no one's twin
    near = tolerance + 1e-6  # so a pick exactly four bars off is not lost to rounding

    def is_start(c: Cue) -> bool:
        return c.name.removesuffix(UNSURE) == START

    def his_own(c: Cue) -> bool:
        return not stands_in(c)

    def free() -> list[int]:
        return [i for i in range(len(picks)) if i not in used and not is_start(picks[i])]

    def give(k: int, i: int) -> None:
        twins[k] = i
        used.add(i)

    for k, cue in enumerate(mine):
        if is_start(cue):
            i = next((i for i in range(len(picks)) if i not in used and is_start(picks[i])), None)
            if i is not None:
                give(k, i)
    section = [k for k, cue in enumerate(mine) if not is_start(cue) and not his_own(cue)]
    pairs = sorted((abs(picks[i].seconds - mine[k].origin), mine[k].pad, k, i)
                   for k in section if mine[k].origin is not None
                   for i in free() if abs(picks[i].seconds - mine[k].origin) <= near)
    for _, _, k, i in pairs:
        if twins[k] is None and i not in used:
            give(k, i)
    for k in section:
        cue = mine[k]
        if cue.origin is not None:
            continue
        name = cue.name.removesuffix(UNSURE)
        named = [i for i in free() if picks[i].name.removesuffix(UNSURE) == name]
        best = min(named or free(), key=lambda i: abs(picks[i].seconds - cue.seconds), default=None)
        if best is not None and (named or abs(picks[best].seconds - cue.seconds) <= near):
            give(k, best)
    return twins


def _to_cues(start: float, kept: list[tuple[float, str, str]]) -> list[Cue]:
    """The start marker, then the hot cues. `kept` is in the order the cues were chosen,
    most useful first. Pad 1 is Beat in, pad 2 the first Breakdown, pad 3 the Drop out of
    it (the first drop after it; with no breakdown, the first drop), pad 4 the most useful
    of the rest (R117). A pad whose job nothing fills takes the next most useful cue. The
    rest go on the pads after, in time order."""
    beat = next((k for k in kept if k[2] == BEAT_IN), None)
    breakdown = min((k for k in kept if k[2] == BREAKDOWN), default=None)
    drops = sorted(k for k in kept if k[2] == DROP)
    drop = next((k for k in drops if breakdown is not None and k[0] > breakdown[0]),
                drops[0] if drops else None)
    jobs = [beat, breakdown, drop, None]
    rest = [k for k in kept if not any(k is j for j in jobs)]
    main = [job if job is not None else (rest.pop(0) if rest else None) for job in jobs]
    ordered = [k for k in main if k is not None] + sorted(rest)
    return [Cue(START_PAD, start, START, COLORS[START])] + [
        Cue(pad, seconds, name, COLORS[kind])
        for pad, (seconds, name, kind) in enumerate(ordered, start=1)]


def hot_cues(cues: list[Cue]) -> list[Cue]:
    """The cues that sit on a pad: all but the start marker. What goes into the file."""
    return [c for c in cues if c.pad != START_PAD]
