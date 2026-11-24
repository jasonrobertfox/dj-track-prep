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


@dataclass(frozen=True)
class Cue:
    index: int  # Serato hot cue slot
    position: float  # seconds
    name: str
    color: str  # "#RRGGBB"
