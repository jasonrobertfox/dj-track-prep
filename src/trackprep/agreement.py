"""A second and a third opinion on where a track's sections change.

The section model says where each section starts. Two other listeners, which know nothing
of it, are asked whether the four bars after that spot sound different from the four bars
before it:

- the plain signal (the mix of frequencies and notes, with no model at all), and
- the mood model (CLAP), which is a different neural network trained on different data.

Measured on 12 of Jason's tracks (R79): at the section model's boundaries both heard a
change 78% of the time and neither 10%; at bars well away from any boundary both 22% and
neither 43%. So a spot neither one hears is probably not a real change, and its cue is
marked with a "?".
"""
from __future__ import annotations

import logging
from pathlib import Path

import librosa
import numpy as np

from trackprep.analysis import ANALYSIS_SR, load_audio
from trackprep.cues import (BREAKDOWN_SLACK_BARS, STANDARD_BREAKDOWN_BARS, UNSURE, breakdown_bars,
                            drop_spots, pick_cues, spots)
from trackprep.energy import BASS_HZ, band_changes
from trackprep.models import Analysis, Cue

log = logging.getLogger(__name__)

BARS = 4  # how much is compared on each side of a spot
# The signal listener ranks the change at every bar of the track from 0 to 1; a spot counts
# when it, or a bar next to it, ranks this high.
SIGNAL_RANK = 0.7
MIN_RANKED_BARS = 8
# The mood-model listener: 1 - cosine similarity between the before and after embeddings.
CLAP_DISTANCE = 0.12
CLAP_SR = 48000
CLAP_MAX_SECONDS = 10.0  # the model's window
HOP = 512


def checked_cues(path: Path, a: Analysis, embedder) -> list[Cue]:
    """`pick_cues` with the two listeners' votes. A failed check never costs the cues: the
    unchecked picks are returned and the failure is logged."""
    try:
        drops = drop_spots(a)
        moved = drop_beats(load_audio(path), a, drops) if drops else {}
        return pick_cues(a, votes(path, a, spots(a), embedder), moved)
    except Exception:
        log.exception("%s: could not check its cues against the audio; using them unchecked",
                      Path(path).name)
        return pick_cues(a)


# A drop cue belongs on the first beat of the new phrase: the first beat the kick and bass
# are in. Measured on Jason's tracks (R83), 145 of 165 drops that could be judged were
# already on that beat; the rest were a beat or two out, the bar line being off.
DROP_SEARCH_BEATS = 8  # how far either side of the section's start the beat is looked for
IN_DB = -4.0  # a beat this close to the track's full bass level has the kick in
OUT_DB = -8.0  # a beat this far under it does not
FULL_PERCENTILE = 85


def drop_beats(samples: np.ndarray, a: Analysis, at: list[float]) -> dict[float, float]:
    """For each drop in `at` (seconds): the first beat the kick and bass are in, when that
    is a different beat from the one the section starts on.

    The beat must have the kick in, with at least three of the four beats from it in too,
    and the two beats before it out. The nearest such beat within two bars is taken. A drop
    with no beat like that (the bass creeps in, or never left) is not moved.
    """
    from scipy.signal import butter, sosfilt  # here: scipy is slow to import

    beats = np.array(a.beats, dtype=float)
    if not at or len(beats) < 8:
        return {}
    bass = np.square(sosfilt(butter(4, BASS_HZ, btype="bandpass", fs=ANALYSIS_SR, output="sos"),
                             samples))
    edges = np.minimum((np.append(beats, a.duration) * ANALYSIS_SR).astype(int), len(bass))
    level = np.array([10 * np.log10(bass[edges[i]:max(edges[i] + 1, edges[i + 1])].mean() + 1e-12)
                      if edges[i] < len(bass) else -120.0 for i in range(len(beats))])
    under = level - np.percentile(level, FULL_PERCENTILE)
    moved = {}
    for spot in at:
        i = int(np.argmin(np.abs(beats - spot)))
        best = None
        for k in range(max(2, i - DROP_SEARCH_BEATS), min(len(beats) - 3, i + DROP_SEARCH_BEATS + 1)):
            comes_in = (under[k] >= IN_DB and np.sum(under[k:k + 4] >= IN_DB) >= 3
                        and under[k - 1] <= OUT_DB and under[k - 2] <= OUT_DB)
            if comes_in and (best is None or abs(k - i) < abs(best - i)):
                best = k
        if best is not None and best != i:
            moved[spot] = float(beats[best])
    return moved


def unsure_names(cues: list[Cue]) -> list[str]:
    """The names of the cues marked as unsure, without the mark."""
    return [c.name[: -len(UNSURE)] for c in cues if c.name.endswith(UNSURE) and not c.edited]


def cue_flags(cues: list[Cue], bpm: float = 0.0) -> list[str]:
    """The flags a track's cues earn: some are only the section model's word, or the first
    breakdown to the drop out of it is not a phrase of 8, 16 or 32 bars (R117)."""
    from trackprep.flags import FLAG_BREAKDOWN_BARS, FLAG_UNSURE_CUES
    names = unsure_names(cues)
    found = [FLAG_UNSURE_CUES.format(names=", ".join(names))] if names else []
    bars = breakdown_bars(cues, bpm)
    if bars is not None and all(abs(bars - n) > BREAKDOWN_SLACK_BARS for n in STANDARD_BREAKDOWN_BARS):
        found.append(FLAG_BREAKDOWN_BARS.format(bars=bars))
    return found


def with_cue_flags(flags: list[str], cues: list[Cue], bpm: float) -> list[str]:
    """`flags` with the ones that follow the cues brought up to date for `cues`."""
    from trackprep.flags import CUE_FLAG_STARTS
    return [f for f in flags if not f.startswith(CUE_FLAG_STARTS)] + cue_flags(cues, bpm)


def votes(path: Path, a: Analysis, at: list[float], embedder) -> dict[float, int | None]:
    """For each spot in `at` (seconds): how many of the listeners heard a change there (0
    to 3, the third being a band change at that bar when the track has its bar bands), or
    None when it could not be checked.

    Nothing is checked unless both listeners can run: one voice against the section model
    is not enough to call a cue unsure. A spot with fewer than four bars on either side is
    not checked either.
    """
    result: dict[float, int | None] = {spot: None for spot in at}
    if not at or a.bpm <= 0 or not hasattr(embedder, "clips"):
        return result
    bars = np.array(a.downbeats, dtype=float)
    if len(bars) < 2 * BARS + 1:
        return result
    bar_seconds = 4 * 60.0 / a.bpm
    index = {}
    for spot in at:
        i = int(np.argmin(np.abs(bars - spot)))
        if BARS <= i < len(bars) - BARS and abs(bars[i] - spot) <= bar_seconds:
            index[spot] = i
    if not index:
        return result

    signal = _signal_votes(load_audio(path), bars)
    if signal is None:
        return result
    wanted = sorted(set(index.values()))
    clap = _clap_votes(load_audio(path, CLAP_SR), bars[wanted], BARS * bar_seconds, embedder)
    heard = dict(zip(wanted, clap))
    # The third listener (R89): does the low, mid or high range come in or drop out here?
    banded = {bar for bar, _, _ in band_changes(a.bar_bands or [])}
    for spot, i in index.items():
        result[spot] = (int(signal[i]) + int(heard[i])
                        + int(any(b in banded for b in (i - 1, i, i + 1))))
    return result


def _signal_votes(samples: np.ndarray, bars: np.ndarray) -> np.ndarray | None:
    """One True/False per bar: does the sound change there more than at most bars?

    The change at a bar is the distance between the average spectrum (and notes) of the four
    bars before it and of the four bars after. None when too few bars can be compared.
    """
    mel = librosa.power_to_db(librosa.feature.melspectrogram(
        y=samples, sr=ANALYSIS_SR, hop_length=HOP, n_mels=40))
    chroma = librosa.feature.chroma_stft(y=samples, sr=ANALYSIS_SR, hop_length=HOP)
    feat = np.vstack([mel, chroma * 20.0])
    feat = (feat - feat.mean(axis=1, keepdims=True)) / (feat.std(axis=1, keepdims=True) + 1e-9)
    frames = librosa.time_to_frames(bars, sr=ANALYSIS_SR, hop_length=HOP)

    change = np.full(len(bars), np.nan)
    for i in range(BARS, len(bars) - BARS):
        before = feat[:, frames[i - BARS]:frames[i]]
        after = feat[:, frames[i]:frames[i + BARS]]
        if before.shape[1] >= 4 and after.shape[1] >= 4:
            change[i] = np.linalg.norm(before.mean(axis=1) - after.mean(axis=1))
    valid = ~np.isnan(change)
    if valid.sum() < MIN_RANKED_BARS:
        return None
    rank = np.zeros(len(bars))
    rank[valid] = np.argsort(np.argsort(change[valid])) / (valid.sum() - 1)
    padded = np.concatenate([[0.0], rank, [0.0]])
    nearby = np.maximum(np.maximum(padded[:-2], padded[1:-1]), padded[2:])
    return nearby >= SIGNAL_RANK


def _clap_votes(samples: np.ndarray, times: np.ndarray, span: float, embedder) -> list[bool]:
    """One True/False per time: does the mood model hear the `span` seconds after it as
    different from the `span` seconds before?"""
    span = min(span, CLAP_MAX_SECONDS)
    clips = []
    for t in times:
        clips.append(samples[max(0, int((t - span) * CLAP_SR)): int(t * CLAP_SR)])
        clips.append(samples[int(t * CLAP_SR): int((t + span) * CLAP_SR)])
    vectors = embedder.clips(clips)
    return [float(1.0 - vectors[2 * k] @ vectors[2 * k + 1]) >= CLAP_DISTANCE
            for k in range(len(times))]
