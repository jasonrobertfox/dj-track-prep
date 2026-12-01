"""Listen to an mp3 once and produce the Analysis that cue picking and tagging use."""
from __future__ import annotations

import math
import warnings
from pathlib import Path
from typing import TYPE_CHECKING

import librosa
import numpy as np
import soundfile as sf

from trackprep import cues
from trackprep.energy import (SILENCE_DB, bar_bands, bar_levels, energy_curve, energy_score,
                              rms_dbfs)
from trackprep.models import Analysis

if TYPE_CHECKING:
    from trackprep.structure import StructureModel

ANALYSIS_SR = 22050  # every track is analysed at this rate so scores compare across files
MIN_KEY_CORRELATION = 0.3  # below this there is no tonal centre worth naming
SURE_KEY_CORRELATION = 0.5  # below this the key is named, but flagged as a weak guess
# Mean chroma (max - min) / max below this is too flat to have a tonal centre: noise
# measures about 0.03 to 0.12, a chord progression over drums about 0.9. Correlation alone
# cannot tell, because it ignores scale and finds a "key" in noise's random ripple.
MIN_CHROMA_SPREAD = 0.25
DOWNBEAT_SNAP_BEATS = 0.5  # a downbeat within half a beat of a beat moves onto it

_PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# Krumhansl-Schmuckler key profiles, tonic first.
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def load_audio(path: Path, sr: int = ANALYSIS_SR) -> np.ndarray:
    """Decode `path` to mono float32 samples at `sr`.

    Reads with soundfile (libsndfile decodes mp3) rather than `librosa.load`, whose
    audioread fallback imports deprecated stdlib modules and warns.
    """
    data, file_sr = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    if file_sr != sr:
        mono = librosa.resample(mono, orig_sr=file_sr, target_sr=sr)
    return np.ascontiguousarray(mono, dtype=np.float32)


def estimate_key(samples: np.ndarray, sr: int) -> str | None:
    """Best-fitting key, like `C` or `Am`; None for silence or no clear tonal centre."""
    return estimate_key_scored(samples, sr)[0]


def estimate_key_scored(samples: np.ndarray, sr: int) -> tuple[str | None, float | None]:
    """(best-fitting key, how well it fits from 0 to 1); (None, None) when there is none."""
    key, fit = _best_key(samples, sr)
    if key is None or fit < MIN_KEY_CORRELATION:
        return None, None
    return key, fit


def _best_key(samples: np.ndarray, sr: int) -> tuple[str | None, float]:
    if rms_dbfs(samples) <= SILENCE_DB:
        return None, 0.0
    with warnings.catch_warnings():
        # Near-silent audio leaves librosa no peaks to estimate tuning from.
        warnings.filterwarnings("ignore", message="Trying to estimate tuning from empty frequency set")
        chroma = librosa.feature.chroma_cqt(y=samples, sr=sr).mean(axis=1)
    if not np.all(np.isfinite(chroma)) or chroma.max() <= 0:
        return None, 0.0
    if np.ptp(chroma) / chroma.max() < MIN_CHROMA_SPREAD:
        return None, 0.0

    best, best_r = None, -math.inf
    for tonic in range(12):
        rolled = np.roll(chroma, -tonic)  # tonic moves to index 0
        for profile, suffix in ((_MAJOR, ""), (_MINOR, "m")):
            r = float(np.corrcoef(rolled, profile)[0, 1])
            if r > best_r:
                best, best_r = _PITCH_NAMES[tonic] + suffix, r
    return best, best_r


def _clean_grid(
    bpm: float, beats: list[float], downbeats: list[float]
) -> tuple[float, list[float], list[float]]:
    """Sorted beats, downbeats that are all beats, and a finite positive bpm (or 0.0)."""
    beats = sorted({float(b) for b in beats if math.isfinite(b) and b >= 0})
    bpm = float(bpm)
    if not (math.isfinite(bpm) and bpm > 0):
        if len(beats) < 2:
            return 0.0, [], []
        bpm = 60.0 / float(np.median(np.diff(beats)))
    if not beats:
        return bpm, [], []

    tolerance = DOWNBEAT_SNAP_BEATS * 60.0 / bpm
    beat_array = np.array(beats)
    snapped = set()
    for d in downbeats:
        if not math.isfinite(d):
            continue
        i = int(np.argmin(np.abs(beat_array - d)))
        if abs(beats[i] - d) <= tolerance:
            snapped.add(beats[i])
    return bpm, beats, sorted(snapped)


def analyze(path: Path, structure: StructureModel) -> Analysis:
    """Analyse the mp3 at `path`, taking beats and sections from `structure`.

    A track longer than `cues.MAX_DURATION` (a long mix) gets no sections, and the structure
    model is not run on it: its stem separation could take hours or run out of memory. Its
    beats and downbeats come from the energy-only method instead. The length is read from
    the file's header first, without decoding the audio.
    """
    from trackprep.structure import EnergyStructure  # here: structure imports this module

    info = sf.info(str(path))
    if info.frames / info.samplerate > cues.MAX_DURATION:
        bpm, beats, downbeats, _ = EnergyStructure().run(path)
        sections = []
    else:
        bpm, beats, downbeats, sections = structure.run(path)
    samples = load_audio(path)
    bpm, beats, downbeats = _clean_grid(bpm, beats, downbeats)
    stem_levels = getattr(structure, "stem_levels", None)
    bar_stems, beat_drums = stem_levels(beats, downbeats) if stem_levels and sections else (None, None)
    key, key_fit = estimate_key_scored(samples, ANALYSIS_SR)
    return Analysis(
        duration=samples.size / ANALYSIS_SR,
        bpm=bpm,
        key=key,
        key_confidence=key_fit,
        beats=beats,
        downbeats=downbeats,
        sections=list(sections),
        energy=energy_score(samples, ANALYSIS_SR, bpm=bpm),
        energy_curve=energy_curve(samples, ANALYSIS_SR, downbeats),
        bar_levels=bar_levels(samples, ANALYSIS_SR, downbeats),
        bar_bands=bar_bands(samples, ANALYSIS_SR, downbeats),
        bar_stems=bar_stems,
        beat_drums=beat_drums,
    )
