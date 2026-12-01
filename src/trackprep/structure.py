"""Beats, downbeats and labelled sections, from the all-in-one model or from energy alone."""
from __future__ import annotations

import importlib
import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol

import librosa
import numpy as np
import soundfile as sf

from trackprep.analysis import ANALYSIS_SR, load_audio
from trackprep.config import Settings
from trackprep.energy import energy_curve
from trackprep.models import Section

log = logging.getLogger(__name__)

FALLBACK = "fallback"
# Setting value -> module it imports as.
PACKAGES: dict[str, str] = {"all-in-one-infer": "allin1_infer", "allin1": "allin1"}
# Setting value -> how to install it. Only all-in-one-infer is installed by the install script.
INSTALL_HINTS: dict[str, str] = {
    "all-in-one-infer": "run scripts/install_wsl.sh again",
    "allin1": "install it with pip install allin1",
}
SILENCE_LABELS = ("start", "end")  # all-in-one marks silence before and after the music
STEM_NAMES = ("drums", "bass", "vocals", "other")  # the order `bar_stems` keeps them in
STEM_FRAME_SECONDS = 0.01  # each stem is kept only as its power every hundredth of a second
_STEM_FLOOR = 1e-12
DIRECT_SUFFIXES = (".wav", ".flac")  # what the section model reads without extra packages
MODEL_SR = 44100
BEATS_PER_BAR = 4
SECTION_CHANGE_DB = 3.0


class StructureModel(Protocol):
    def run(self, path: Path) -> tuple[float, list[float], list[float], list[Section]]:
        """(bpm, beats, downbeats, sections) for the audio file at `path`."""
        ...


class AllInOneStructure:
    """Adapter over the all-in-one music structure analyzer (`models` extra)."""

    def __init__(self, package: str = "all-in-one-infer") -> None:
        if package not in PACKAGES:
            raise ValueError(f"unknown structure package {package!r}; expected one of {sorted(PACKAGES)}")
        self.package = package
        self._stems: dict[str, np.ndarray] | None = None  # of the track last run

    def run(self, path: Path) -> tuple[float, list[float], list[float], list[Section]]:
        module = _import(self.package)
        with tempfile.TemporaryDirectory(prefix="trackprep-") as tmp:
            result = module.analyze(
                str(_as_wav(Path(path), Path(tmp))),
                out_dir=None,
                demix_dir=str(Path(tmp) / "demix"),
                spec_dir=str(Path(tmp) / "spec"),
                # Kept until this folder is removed, so the stems can be measured (R95).
                keep_byproducts=True,
                multiprocess=False,
            )
            self._stems = _read_stems(Path(tmp) / "demix")
        sections = [
            Section(float(s.start), float(s.end), s.label.lower())
            for s in result.segments
            if s.label.lower() not in SILENCE_LABELS
        ]
        return (float(result.bpm), [float(b) for b in result.beats],
                [float(d) for d in result.downbeats], sections)


    def stem_levels(self, beats: list[float], downbeats: list[float]):
        """(`bar_stems`, `beat_drums`) for the track last run, on the given beats and bar
        lines; (None, None) when its stems could not be read. Lets go of the stems."""
        stems, self._stems = self._stems, None
        if not stems or not downbeats:
            return None, None
        length = min(len(power) for power in stems.values()) * STEM_FRAME_SECONDS

        def level(power: np.ndarray, start: float, end: float) -> float:
            lo = int(start / STEM_FRAME_SECONDS)
            hi = max(lo + 1, int(end / STEM_FRAME_SECONDS))
            piece = power[lo:hi]
            return round(float(10 * np.log10(piece.mean() + _STEM_FLOOR)), 2) if piece.size else -120.0

        bars = sorted(downbeats)
        bar_stems = [(float(start), *(level(stems[name], start, end) for name in STEM_NAMES))
                     for start, end in zip(bars, bars[1:] + [length])]
        ticks = sorted(beats)
        beat_drums = [level(stems["drums"], start, end)
                      for start, end in zip(ticks, ticks[1:] + [length])]
        return bar_stems, beat_drums


def _read_stems(demix_dir: Path) -> dict[str, np.ndarray] | None:
    """Each stem the section model wrote under `demix_dir`, as its mean power every
    hundredth of a second (a whole stem's audio is never held). None if they are not
    there or cannot be read: the stems are an extra, and never cost the track."""
    try:
        folder = next(demix_dir.glob("*/*/drums.wav")).parent
        stems = {}
        for name in STEM_NAMES:
            with sf.SoundFile(str(folder / f"{name}.wav")) as f:
                hop = max(1, int(round(f.samplerate * STEM_FRAME_SECONDS)))
                frames = []
                for block in f.blocks(blocksize=hop * 500, dtype="float32", always_2d=True):
                    mono = block.mean(axis=1)
                    whole = len(mono) // hop * hop
                    if whole:
                        frames.append(np.square(mono[:whole], dtype=np.float64)
                                      .reshape(-1, hop).mean(axis=1))
                stems[name] = np.concatenate(frames) if frames else np.zeros(0)
        return stems
    except Exception:
        log.exception("could not read the stems the section model made; carrying on without")
        return None


class EnergyStructure:
    """No model: librosa beats, a downbeat every 4th beat, sections where energy moves 3 dB."""

    def run(self, path: Path) -> tuple[float, list[float], list[float], list[Section]]:
        samples = load_audio(path)
        duration = samples.size / ANALYSIS_SR
        tempo, frames = librosa.beat.beat_track(y=samples, sr=ANALYSIS_SR)
        beats = [float(t) for t in librosa.frames_to_time(frames, sr=ANALYSIS_SR)]
        downbeats = beats[::BEATS_PER_BAR]
        bpm = float(tempo.item() if hasattr(tempo, "item") else tempo)

        curve = energy_curve(samples, ANALYSIS_SR, downbeats)
        bounds = [0.0]
        bounds += [start for (start, db), (_, prev) in zip(curve[1:], curve)
                   if abs(db - prev) >= SECTION_CHANGE_DB and start > 0.0]
        bounds.append(duration)
        sections = [Section(a, b, "inst") for a, b in zip(bounds, bounds[1:]) if b > a]
        return bpm, beats, downbeats, sections


def _as_wav(path: Path, folder: Path) -> Path:
    """`path` itself when it is wav or flac, else a wav decoded from it by ffmpeg in `folder`.

    The section model reads wav and flac on its own, but needs an extra decoder package for
    mp3 that is not part of the install and is hard to get on Windows. ffmpeg is already
    required, so the model is always handed something it can read. Only this temporary copy
    is decoded; the track itself is not touched.
    """
    if path.suffix.lower() in DIRECT_SUFFIXES:
        return path
    wav = folder / "input.wav"
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path.resolve()),
         "-vn", "-ac", "2", "-ar", str(MODEL_SR), str(wav)],
        capture_output=True, text=True, errors="replace")
    if done.returncode != 0 or not wav.is_file():
        raise RuntimeError(f"ffmpeg could not decode {path.name} for the section model: "
                           f"{' '.join(done.stderr.split())[:300]}")
    return wav


def _import(package: str):
    """Import the module for `package`, or raise a RuntimeError naming the real cause and
    saying how to install it."""
    try:
        return importlib.import_module(PACKAGES[package])
    except Exception as e:  # not installed, or a broken torch or numpy failing any other way
        raise RuntimeError(
            f"structure package {package!r} could not be loaded ({_cause(e)}); "
            f"{INSTALL_HINTS[package]} or set structure_package = \"{FALLBACK}\""
        ) from e


def _cause(error: Exception) -> str:
    """The exception as one short line: its type and message, line breaks folded."""
    return f"{type(error).__name__}: {' '.join(str(error).split())}"


def get_structure_model(settings: Settings) -> StructureModel:
    """The model `settings.structure_package` names, or EnergyStructure if it will not import."""
    package = settings.structure_package
    if package == FALLBACK:
        return EnergyStructure()
    if package not in PACKAGES:
        raise ValueError(
            f"unknown structure_package {package!r}; expected one of {sorted([*PACKAGES, FALLBACK])}"
        )
    try:
        _import(package)
    except RuntimeError as e:
        log.warning("%s; using the energy-only structure fallback", e)
        return EnergyStructure()
    return AllInOneStructure(package)
