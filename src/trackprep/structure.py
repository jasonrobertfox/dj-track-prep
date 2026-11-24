"""Beats, downbeats and labelled sections, from the all-in-one model or from energy alone."""
from __future__ import annotations

import importlib
import logging
import tempfile
from pathlib import Path
from typing import Protocol

import librosa

from trackprep.analysis import ANALYSIS_SR, load_audio
from trackprep.config import Settings
from trackprep.energy import energy_curve
from trackprep.models import Section

log = logging.getLogger(__name__)

FALLBACK = "fallback"
# Setting value -> module it imports as.
PACKAGES: dict[str, str] = {"all-in-one-infer": "allin1_infer", "allin1": "allin1"}
# Setting value -> how to install it. Only all-in-one-infer is in the `models` extra.
INSTALL_HINTS: dict[str, str] = {
    "all-in-one-infer": "install the 'models' extra (pip install 'trackprep[models]')",
    "allin1": "install it with pip install allin1",
}
SILENCE_LABELS = ("start", "end")  # all-in-one marks silence before and after the music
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

    def run(self, path: Path) -> tuple[float, list[float], list[float], list[Section]]:
        module = _import(self.package)
        with tempfile.TemporaryDirectory(prefix="trackprep-") as tmp:
            result = module.analyze(
                str(path),
                out_dir=None,
                demix_dir=str(Path(tmp) / "demix"),
                spec_dir=str(Path(tmp) / "spec"),
                keep_byproducts=False,
                multiprocess=False,
            )
        sections = [
            Section(float(s.start), float(s.end), s.label.lower())
            for s in result.segments
            if s.label.lower() not in SILENCE_LABELS
        ]
        return (float(result.bpm), [float(b) for b in result.beats],
                [float(d) for d in result.downbeats], sections)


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


def _import(package: str):
    """Import the module for `package`, or raise a RuntimeError saying how to install it."""
    try:
        return importlib.import_module(PACKAGES[package])
    except (ImportError, OSError) as e:  # OSError: a torch build whose native libraries fail to load
        raise RuntimeError(
            f"structure package {package!r} is not installed ({e}); "
            f"{INSTALL_HINTS[package]} or set structure_package = \"{FALLBACK}\""
        ) from e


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
