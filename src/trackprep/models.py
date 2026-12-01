"""Dataclasses shared across trackprep modules."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TrackName:
    artist: str
    title: str
    version: str | None


@dataclass(frozen=True)
class Section:
    start: float  # seconds
    end: float  # seconds
    label: str


@dataclass(frozen=True)
class Analysis:
    duration: float
    bpm: float
    key: str | None
    beats: list[float]
    downbeats: list[float]
    sections: list[Section]
    energy: int  # 1..10
    energy_curve: list[tuple[float, float]]  # (block start seconds, mean RMS dB) per 8 bars
    # How well the key fits, 0 to 1 (the correlation with the key's profile); None when
    # there is no key, the owner gave it, or the track was analysed before this was kept.
    key_confidence: float | None = None
    # (bar start seconds, level dB, bass dB) for every bar: how loud the bar is, and how
    # loud its kick and bass are (30 to 150 Hz). What tells a breakdown from a drop. None
    # for a track analysed before this was kept.
    bar_levels: list[tuple[float, float, float]] | None = None
    # (bar start seconds, low dB, mid dB, high dB) for every bar: the three ranges a DJ
    # mixer's EQ splits a track into. What the cue page draws, and where a part of the
    # track comes in or drops out. None for a track analysed before this was kept.
    bar_bands: list[tuple[float, float, float, float]] | None = None
    # (bar start seconds, drums dB, bass dB, vocals dB, other dB) for every bar, from the
    # four stems the section model separates the track into; and the drums' level on every
    # beat of `beats`. Unlike a frequency range, a stem is one instrument: a bass riser is
    # not drums, a synth is not a vocal. None when the stems were not kept (the energy-only
    # structure fallback, or a track analysed before R95).
    bar_stems: list[tuple[float, float, float, float, float]] | None = None
    beat_drums: list[float] | None = None


@dataclass(frozen=True)
class Cue:
    pad: int  # controller pad 1..8
    seconds: float
    name: str
    color: str  # "#RRGGBB"
    edited: bool = False  # the owner placed it by hand: choosing cues again leaves it alone
    # For a cue placed by hand: where the tool's own pick was when he moved it. That pick
    # is the one this cue stands in for, however far he moved it (R105).
    origin: float | None = None
    # Where he set it, when it was not on the review page: "serato" (R113). A cue set in
    # Serato keeps its Serato color.
    by: str | None = None


@dataclass(frozen=True)
class Loop:
    """A saved loop: a stretch of the track that plays round and round. Jason sets these by
    hand on the review page; the tool never picks one (R108)."""
    slot: int  # Serato saved-loop slot 1..8
    start: float  # seconds
    end: float  # seconds
    name: str

    def same_as(self, other: "Loop") -> bool:
        """The same loop in the same slot, to the millisecond a file can hold."""
        return (self.slot == other.slot and round(self.start * 1000) == round(other.start * 1000)
                and round(self.end * 1000) == round(other.end * 1000))


@dataclass(frozen=True)
class Metadata:
    """Result of the optional fingerprint lookup."""

    artist: str
    title: str
    year: str | None
    artwork: bytes | None


@dataclass(frozen=True)
class Leveling:
    """What volume leveling measured and did to one track."""

    measured_lufs: float | None  # integrated loudness before leveling; None if unmeasurable
    steps: int  # global_gain steps applied, 1.5 dB each; 0 when nothing was applied
    applied: bool
    note: str | None  # one plain sentence when leveling was skipped or undone
