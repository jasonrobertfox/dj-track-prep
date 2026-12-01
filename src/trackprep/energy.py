"""Loudness features: the 1-10 energy score and the per-block energy curve."""
from __future__ import annotations

import librosa
import numpy as np

SILENCE_DB = -120.0  # level reported for silence, so nothing takes the log of zero

# The score is built from five things, each mapped from 0 to 1 across the range real,
# mastered dance tracks actually cover (measured on 43 of Jason's tracks, 5th to 95th
# percentile, rounded). The ranges are fixed, so scores stay comparable across a library.
# The first version mapped loudness from -30 to -8 dBFS and gave it half the weight: every
# modern master sits near the top of that, so every track scored 6, 7 or 8.
_BUSY_ONSETS = (3.5, 6.5)  # onsets per second
_DRIVE_FLUX = (1.3, 2.4)  # mean onset strength: how hard the hits land
_TEMPO_BPM = (85.0, 140.0)
_BRIGHT_HZ = (1700.0, 3100.0)  # mean spectral centroid
_LOUD_DB = (-16.0, -9.0)  # RMS level as mastered
_WEIGHTS = {"busy": 0.30, "drive": 0.20, "tempo": 0.20, "bright": 0.15, "loud": 0.15}
# The weighted sum for that library ran from about 0.26 to 0.79; that span is stretched over
# 2 to 9, leaving 1 and 10 for tracks beyond it.
_SUM_LOW, _SUM_HIGH = 0.26, 0.79
# An onset must rise 1 dB of spectral flux above its neighbourhood. Absolute, not
# normalised per track: normalising turns the ripple of a steady tone into onsets.
_ONSET_DELTA_DB = 1.0


def rms_dbfs(samples: np.ndarray) -> float:
    """RMS level of `samples` in dB relative to full scale; -120 dB for silence."""
    if samples.size == 0:
        return SILENCE_DB
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    if rms <= 0.0:
        return SILENCE_DB
    return max(SILENCE_DB, 20.0 * np.log10(rms))


def _clamp(x: float) -> float:
    return min(1.0, max(0.0, x))


def _span(value: float, low_high: tuple[float, float]) -> float:
    low, high = low_high
    return _clamp((value - low) / (high - low))


def energy_score(samples: np.ndarray, sr: int, bpm: float | None = None,
                 level_offset_db: float = 0.0) -> int:
    """Energy from 1 (sparse, soft, slow, dark) to 10 (busy, hard-hitting, fast, bright).

    `bpm` is the track's tempo when known; without it (or with 0) the other four parts
    carry the score. `level_offset_db` is added to the measured level: pass what volume
    leveling took off, so a leveled file scores as it did before leveling.
    """
    duration = samples.size / sr
    level = rms_dbfs(samples)
    if duration == 0 or level == SILENCE_DB:
        return 1
    onsets = librosa.onset.onset_detect(y=samples, sr=sr, normalize=False, delta=_ONSET_DELTA_DB)
    flux = float(np.mean(librosa.onset.onset_strength(y=samples, sr=sr)))
    centroid = float(np.mean(librosa.feature.spectral_centroid(y=samples, sr=sr)))

    parts = {
        "busy": _span(len(onsets) / duration, _BUSY_ONSETS),
        "drive": _span(flux, _DRIVE_FLUX),
        "bright": _span(centroid, _BRIGHT_HZ),
        "loud": _span(level + level_offset_db, _LOUD_DB),
    }
    if bpm is not None and bpm > 0:
        parts["tempo"] = _span(bpm, _TEMPO_BPM)
    weight = sum(_WEIGHTS[name] for name in parts)
    total = sum(_WEIGHTS[name] * value for name, value in parts.items()) / weight
    return int(round(min(10.0, max(1.0, 2 + 7 * (total - _SUM_LOW) / (_SUM_HIGH - _SUM_LOW)))))


BASS_HZ = (30.0, 150.0)  # where the kick and the bassline sit
_FLOOR = 1e-12  # keeps the dB of a silent bar finite


def bar_levels(samples: np.ndarray, sr: int, downbeats: list[float]) -> list[tuple[float, float, float]]:
    """(bar start seconds, level dB, bass dB) for every bar.

    A bar runs from its downbeat to the next one; the last runs to the end of the track.
    Level is the mean power of the whole signal, bass the mean power of the 30 to 150 Hz
    band. Only differences between bars of one track mean anything.
    """
    from scipy.signal import butter, sosfilt  # here: scipy is slow to import

    starts = sorted(downbeats)
    if not starts or samples.size == 0:
        return []
    bass = sosfilt(butter(4, BASS_HZ, btype="bandpass", fs=sr, output="sos"), samples)
    levels = []
    for i, start in enumerate(starts):
        lo = int(round(start * sr))
        hi = int(round(starts[i + 1] * sr)) if i + 1 < len(starts) else samples.size
        if lo >= samples.size or hi <= lo:
            continue
        levels.append((float(start),
                       float(10 * np.log10(np.mean(np.square(samples[lo:hi], dtype=np.float64)) + _FLOOR)),
                       float(10 * np.log10(np.mean(np.square(bass[lo:hi])) + _FLOOR))))
    return levels


# The three ranges of a DJ mixer's EQ, roughly: kick and bass, the body (vocals, synths,
# snare), and the top (hats, cymbals, air).
LOW_HZ, MID_HZ, HIGH_FROM_HZ = (30.0, 250.0), (250.0, 4000.0), 4000.0
BAND_NAMES = ("low", "mid", "high")
BAND_CHANGE_BARS = 4  # bars compared on each side of a bar line
BAND_CHANGE_DB = 6.0  # a band must move this much to count as coming in or dropping out


def bar_bands(samples: np.ndarray, sr: int, downbeats: list[float]) -> list[tuple[float, float, float, float]]:
    """(bar start seconds, low dB, mid dB, high dB) for every bar: the mean power of each
    range over the bar. Only differences between bars of one track mean anything."""
    from scipy.signal import butter, sosfilt  # here: scipy is slow to import

    starts = sorted(downbeats)
    if not starts or samples.size == 0:
        return []
    filtered = [
        np.square(sosfilt(butter(4, LOW_HZ, btype="bandpass", fs=sr, output="sos"), samples)),
        np.square(sosfilt(butter(4, MID_HZ, btype="bandpass", fs=sr, output="sos"), samples)),
        np.square(sosfilt(butter(4, HIGH_FROM_HZ, btype="highpass", fs=sr, output="sos"), samples)),
    ]
    bands = []
    for i, start in enumerate(starts):
        lo = int(round(start * sr))
        hi = int(round(starts[i + 1] * sr)) if i + 1 < len(starts) else samples.size
        if lo >= samples.size or hi <= lo:
            continue
        bands.append((float(start), *(float(10 * np.log10(band[lo:hi].mean() + _FLOOR))
                                      for band in filtered)))
    return bands


def band_changes(bands: list[tuple[float, float, float, float]]) -> list[tuple[int, str, float]]:
    """Where a range of the track comes in or drops out: (bar index, "low", "mid" or
    "high", change in dB), in bar order.

    The change at a bar line is the mean of the four bars after it less the mean of the four
    before. It counts when it is 6 dB or more, and only at the bar where it is biggest
    among its neighbours, so one change is reported once.
    """
    n = BAND_CHANGE_BARS
    if len(bands) < 2 * n + 1:
        return []
    levels = np.array([bar[1:] for bar in bands], dtype=float)
    found = []
    for b, name in enumerate(BAND_NAMES):
        column = levels[:, b]
        diff = np.zeros(len(column))
        for i in range(n, len(column) - n + 1):
            diff[i] = column[i:i + n].mean() - column[i - n:i].mean()
        for i in range(n, len(column) - n + 1):
            near = np.abs(diff[max(0, i - n + 1):i + n])
            if abs(diff[i]) >= BAND_CHANGE_DB and abs(diff[i]) >= near.max():
                if not found or found[-1][:2] != (i - 1, name):  # a tie beside the last one
                    found.append((i, name, round(float(diff[i]), 1)))
    return sorted(found)


def energy_curve(
    samples: np.ndarray, sr: int, downbeats: list[float], bars_per_block: int = 8
) -> list[tuple[float, float]]:
    """(block start seconds, RMS dB of the block) for every block of `bars_per_block` bars.

    A block starts at every `bars_per_block`-th downbeat and runs to the next block start;
    the last block runs to the end of the track. Audio before the first downbeat is in no
    block. No downbeats gives an empty curve.
    """
    starts = sorted(downbeats)[::bars_per_block]
    curve = []
    for i, start in enumerate(starts):
        lo = int(round(start * sr))
        hi = int(round(starts[i + 1] * sr)) if i + 1 < len(starts) else samples.size
        if lo >= samples.size or hi <= lo:
            continue
        curve.append((float(start), rms_dbfs(samples[lo:hi])))
    return curve
