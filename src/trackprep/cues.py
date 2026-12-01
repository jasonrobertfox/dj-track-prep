"""Pick up to eight cue points from a track analysis.

Pads 1 to 4 are what a 4-pad controller shows, so they hold the four most useful cues, in
time order: normally the start, the first chorus, the first break and the way out. Pads 5
to 8 hold the rest, also in time order. Each cue is named for what the section is (Verse,
Chorus, Break, ...), and a repeat is numbered (Chorus 2). The first version gave each pad a
fixed job (2 Drop, 3 Break, 4 Outro, 5 Build, ...) and named sections for things they were
not; see R75 and R78 in docs/decisions.md.
"""
from __future__ import annotations

from trackprep.models import Analysis, Cue, Section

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

# Section label from the structure model -> the kind of cue it becomes.
KINDS: dict[str, str] = {
    "intro": "Intro", "verse": "Verse", "chorus": "Chorus", "break": "Break",
    "bridge": "Break", "inst": "Inst", "solo": "Solo", "outro": "Outro",
}
COLORS: dict[str, str] = {
    START: "#CCCCCC", BEAT_IN: "#8800CC", "Intro": "#CCCCCC", "Verse": "#0000CC",
    "Chorus": "#CC0000", "Break": "#00CCCC", "Inst": "#CC8800", "Solo": "#CCCC00",
    "Outro": "#00CC00", ENERGY_UP: "#CC0000", ENERGY_DOWN: "#00CCCC",
}
# When a track has more sections than pads, the first of each kind is kept before the
# second of any, and within a round the kinds are taken in this order.
_PRIORITY = ("Chorus", "Break", "Verse", "Inst", "Solo", "Intro", "Outro")


def spots(a: Analysis) -> list[float]:
    """Where `a`'s sections change, in seconds, as cues would be placed: what
    `agreement.votes` is asked about."""
    if a.bpm <= 0 or len(a.sections) < MIN_SECTIONS:
        return []
    return sorted({_snap(start, a) for start, _, _ in _groups(a.sections)[1:]})


def pick_cues(a: Analysis, votes: dict[float, int | None] | None = None) -> list[Cue]:
    """Choose cue points for `a`, at most eight: the best four on pads 1 to 4 in time
    order, the rest on pads 5 to 8 in time order.

    `votes` is what `agreement.votes` heard at each of `spots(a)`. A section change that
    got 0 votes is only the section model's word: it is chosen after every other one, and
    its name ends in "?". Without `votes`, or where a spot has None, nothing is marked.
    """
    votes = votes or {}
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

    groups = _groups(a.sections)[1:]  # the first group is where the start cue already is
    if groups:
        keep(*groups[-1])  # the place to mix out from: the outro, or whatever comes last
    rounds: dict[str, list[tuple[float, str, str]]] = {}
    for group in groups[:-1]:
        rounds.setdefault(group[2], []).append(group)
    for kind in rounds:  # stable: within a kind, the ones something else heard come first
        rounds[kind].sort(key=lambda g: unsure(g[0]))
    order = [rounds[kind][n]
             for n in range(max((len(g) for g in rounds.values()), default=0))
             for kind in _PRIORITY if n < len(rounds.get(kind, ()))]
    for group in sorted(order, key=lambda g: unsure(g[0])):  # stable: the unsure ones last
        keep(*group)
    return _to_cues(kept)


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


def _groups(sections: list[Section]) -> list[tuple[float, str, str]]:
    """(start, name, kind) for each run of same-kind sections, in time order.

    The model splits a long chorus into several "chorus" sections; a run is one cue. A
    repeat of a kind is numbered: Chorus, Chorus 2, Chorus 3.
    """
    groups: list[tuple[float, str, str]] = []
    seen: dict[str, int] = {}
    last_kind = None
    for section in sorted(sections, key=lambda s: s.start):
        kind = KINDS.get(section.label)
        if kind is None or kind == last_kind:
            last_kind = kind if kind is not None else last_kind
            continue
        seen[kind] = seen.get(kind, 0) + 1
        name = kind if seen[kind] == 1 else f"{kind} {seen[kind]}"
        groups.append((section.start, name, kind))
        last_kind = kind
    return groups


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


def _to_cues(kept: list[tuple[float, str, str]]) -> list[Cue]:
    """`kept` is in the order the cues were chosen, most useful first: the first four go
    on pads 1 to 4 and the rest on the pads after, each set in time order."""
    ordered = sorted(kept[:MAIN_PADS]) + sorted(kept[MAIN_PADS:])
    return [Cue(pad, seconds, name, COLORS[kind])
            for pad, (seconds, name, kind) in enumerate(ordered, start=1)]
