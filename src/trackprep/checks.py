"""Second opinions on each track's key and beat grid, from its stems (R114).

Jason asked for "the second key checker for verification" and a "beat grid check". Both
listen to the stems the tool already keeps, in a different way from the first look, so
that where the two agree the first can be trusted more, and where they do not he is told.

- **Key.** The first key comes from the whole mix, with the Krumhansl key profiles. This
  one listens to the bass and "other" stems only, without the drums and the voice, and
  matches Temperley's profiles. On the library on 2026-12-01 the two named the same key
  on 64 of 131 tracks, keys a fifth apart on 21 and relative major and minor on 8 (all of
  which mix with each other), and clearly different keys on 35.
- **Beats.** A second beat tracker (librosa's) listens to the drums stem alone, and the
  share of its beats that fall within 50 ms of the grid's is kept. It agreed with the grid
  on 101 of 131 tracks; where it does not, it is mostly sparse organic tracks where it
  follows the hi-hats. Where the bar lines fall was also tried (from where the bass
  changes) and dropped: it did not predict any of the corrections Jason had made by hand.

Nothing is changed from this: the key and the grid stay as they are. A clear disagreement
puts a flag on the track saying what the other listener heard, so he can check by ear.
"""
from __future__ import annotations

import logging
import warnings

import numpy as np

from trackprep.camelot import to_camelot

log = logging.getLogger(__name__)

VERSION = 1  # raise it when a check changes: every track is checked again
NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# Temperley (2005), from the Kostka-Payne corpus; tonic first.
TEMPERLEY_MAJOR = np.array([0.748, 0.060, 0.488, 0.082, 0.670, 0.460, 0.096, 0.715, 0.104, 0.366, 0.057, 0.400])
TEMPERLEY_MINOR = np.array([0.712, 0.084, 0.474, 0.618, 0.049, 0.460, 0.105, 0.747, 0.404, 0.067, 0.133, 0.330])
BEAT_WINDOW = 0.05  # seconds: a beat heard this close to a grid beat agrees with it
GRID_DOUBT = 0.5  # under this share of beats agreeing, the grid is flagged for a listen


def relation(a: str | None, b: str | None) -> str:
    """How two Camelot keys stand to each other: same, relative (8A and 8B), fifth (8A and
    9A), other, or none (one is missing). Relative and fifth mix well."""
    if not a or not b:
        return "none"
    if a == b:
        return "same"
    na, la, nb, lb = int(a[:-1]), a[-1], int(b[:-1]), b[-1]
    if na == nb:
        return "relative"
    if la == lb and (na - nb) % 12 in (1, 11):
        return "fifth"
    return "other"


def _read(folder, name: str):
    import soundfile as sf
    y, sr = sf.read(folder / f"{name}.ogg", dtype="float32")
    return (y.mean(axis=1) if y.ndim > 1 else y), sr


def second_key(folder) -> str | None:
    """The key heard in the bass and "other" stems, as a Camelot code, or None."""
    import librosa
    bass, sr = _read(folder, "bass")
    other, _ = _read(folder, "other")
    n = min(len(bass), len(other))
    y = bass[:n] + other[:n]
    if n < sr * 5 or not np.any(y):
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        chroma = librosa.feature.chroma_cqt(y=y, sr=sr, bins_per_octave=36)
    energy = chroma.sum(axis=0)
    profile = (chroma * energy).sum(axis=1)
    if not np.all(np.isfinite(profile)) or profile.max() <= 0:
        return None
    best, best_r = None, -np.inf
    for tonic in range(12):
        rolled = np.roll(profile, -tonic)
        for template, suffix in ((TEMPERLEY_MAJOR, ""), (TEMPERLEY_MINOR, "m")):
            r = float(np.corrcoef(rolled, template)[0, 1])
            if r > best_r:
                best, best_r = NAMES[tonic] + suffix, r
    return to_camelot(best)


def beats_agree(folder, beats: list[float], bpm: float) -> float | None:
    """The share of the beats a second tracker hears on the drums stem that fall within
    `BEAT_WINDOW` of a grid beat; None when there is nothing to compare."""
    import librosa
    if len(beats) < 16 or bpm <= 0:
        return None
    drums, sr = _read(folder, "drums")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        onset = librosa.onset.onset_strength(y=drums, sr=sr)
        _, frames = librosa.beat.beat_track(onset_envelope=onset, sr=sr, start_bpm=bpm, units="frames")
    heard = librosa.frames_to_time(frames, sr=sr)
    if len(heard) < 8:
        return None
    grid = np.array(sorted(beats))
    # A tracker's onsets come a little after the beat; judge against the track's own lag.
    gaps = np.array([grid[np.argmin(np.abs(grid - t))] - t for t in heard])
    lag = float(np.median(gaps))
    return round(float(np.mean(np.abs(gaps - lag) < BEAT_WINDOW)), 2)


def check(folder, analysis) -> dict:
    """{"version", "key", "key_relation", "beats"}: the second key and how it stands to the
    first, and the share of beats the second tracker agrees on."""
    first = to_camelot(analysis.key) if analysis.key else None
    try:
        key = second_key(folder)
    except Exception:
        log.exception("could not hear a second key")
        key = None
    try:
        beats = beats_agree(folder, list(analysis.beats), analysis.bpm)
    except Exception:
        log.exception("could not check the beat grid")
        beats = None
    return {"version": VERSION, "key": key, "key_relation": relation(first, key), "beats": beats}
