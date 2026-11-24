"""Loudness features: the 1-10 energy score and the per-block energy curve."""
from __future__ import annotations

import librosa
import numpy as np

SILENCE_DB = -120.0  # level reported for silence, so nothing takes the log of zero

# Fixed so scores stay comparable across a whole library.
_RMS_FLOOR_DB, _RMS_RANGE_DB = -30.0, 22.0  # -30 dBFS -> 0, -8 dBFS -> 1
_ONSETS_FULL = 8.0  # onsets per second that count as fully busy
# An onset must rise 1 dB of spectral flux above its neighbourhood. Absolute, not
# normalised per track: normalising turns the ripple of a steady tone into onsets.
_ONSET_DELTA_DB = 1.0
_CENTROID_FLOOR_HZ, _CENTROID_RANGE_HZ = 800.0, 3200.0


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


def energy_score(samples: np.ndarray, sr: int) -> int:
    """Energy from 1 (quiet, sparse, dark) to 10 (loud, busy, bright)."""
    duration = samples.size / sr
    if duration == 0 or rms_dbfs(samples) == SILENCE_DB:
        return 1
    onsets = librosa.onset.onset_detect(y=samples, sr=sr, normalize=False, delta=_ONSET_DELTA_DB)
    centroid = float(np.mean(librosa.feature.spectral_centroid(y=samples, sr=sr)))

    rms_n = _clamp((rms_dbfs(samples) - _RMS_FLOOR_DB) / _RMS_RANGE_DB)
    onset_n = _clamp(len(onsets) / duration / _ONSETS_FULL)
    centroid_n = _clamp((centroid - _CENTROID_FLOOR_HZ) / _CENTROID_RANGE_HZ)
    return round(1 + 9 * (0.5 * rms_n + 0.3 * onset_n + 0.2 * centroid_n))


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
