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


@dataclass(frozen=True)
class Cue:
    pad: int  # controller pad 1..8
    seconds: float
    name: str
    color: str  # "#RRGGBB"


@dataclass(frozen=True)
class Metadata:
    """Result of the optional fingerprint lookup."""

    artist: str
    title: str
    year: str | None
    artwork: bytes | None
