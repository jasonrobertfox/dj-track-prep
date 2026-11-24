import io
import shutil
import subprocess
from pathlib import Path

import pytest
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, PictureType
from PIL import Image

from trackprep.config import Settings
from trackprep.models import Analysis, Section

_SOURCES = {
    "sine": "sine=frequency=440:sample_rate=44100",
    # 2 ms 1 kHz blips every half second (120 BPM) on silence.
    "clicks": "aevalsrc='if(lt(mod(t,0.5),0.002),sin(2*PI*1000*t),0)':s=44100",
    "silence": "anullsrc=r=44100:cl=mono",
}


@pytest.fixture
def make_mp3(tmp_path):
    """Build a real mp3 with ffmpeg. Returns a factory: make_mp3(seconds, kind, name)."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not on PATH")

    def _make(seconds: float = 30, kind: str = "sine", name: str = "x.mp3") -> Path:
        if kind not in _SOURCES:
            raise ValueError(f"unknown kind {kind!r}")
        out = tmp_path / name
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", _SOURCES[kind], "-t", str(seconds),
             "-ac", "1", "-c:a", "libmp3lame", "-b:a", "128k", str(out)],
            check=True,
        )
        return out

    return _make


@pytest.fixture
def make_mp3_with_art(make_mp3):
    """Like make_mp3, but the file carries a small generated JPEG as its front cover."""

    def _make(seconds: float = 30, kind: str = "sine", name: str = "x.mp3") -> Path:
        path = make_mp3(seconds, kind, name)
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), (200, 40, 40)).save(buf, "JPEG")
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.COVER_FRONT,
                      desc="", data=buf.getvalue()))
        tags.save(path, v2_version=4)
        return path

    return _make


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(root=tmp_path / "TrackPrep", db_path=tmp_path / "db" / "trackprep.db")


@pytest.fixture
def sample_analysis() -> Analysis:
    return Analysis(
        duration=240.0, bpm=128.0, key="8A",
        beats=[0.5, 0.97, 1.44], downbeats=[0.5],
        sections=[Section(0.0, 30.0, "intro"), Section(30.0, 240.0, "drop")],
        energy=7,
        energy_curve=[(0.0, -18.5), (15.0, -9.25)],
    )


@pytest.fixture
def labelled_analysis() -> Analysis:
    """A 224 s track on a 120 bpm grid (downbeat every 2.0 s) with every section label cues use."""
    duration = 224.0
    labels = ["intro", "verse", "chorus", "break", "chorus", "bridge", "outro"]
    sections = [Section(i * 32.0, (i + 1) * 32.0, label) for i, label in enumerate(labels)]
    return Analysis(
        duration=duration, bpm=120.0, key="8A",
        beats=[i * 0.5 for i in range(int(duration / 0.5))],
        downbeats=[i * 2.0 for i in range(int(duration / 2.0))],
        sections=sections,
        energy=7,
        energy_curve=[(i * 16.0, -12.0) for i in range(int(duration / 16.0))],
    )
