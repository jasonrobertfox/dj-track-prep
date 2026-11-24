"""Bring a track to a target loudness, losslessly, and check the result before keeping it.

Loudness is measured with ffmpeg's loudnorm filter (integrated loudness in LUFS and true
peak in dBTP). The change is made by `framegain.apply_gain` in whole 1.5 dB steps. After
the change the file is measured again; unless the loudness moved by what the steps say and
the length of the audio is unchanged, the original bytes are put back.

`level` changes the file it is given in place. It is for the pipeline's private temp copy
only, and refuses any path inside the music folders it is handed.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import soundfile as sf
from mutagen.id3 import ID3, ID3NoHeaderError

from trackprep.atomic import make_temp
from trackprep.framegain import apply_gain
from trackprep.models import Leveling

STEP_DB = 1.5
PEAK_CEILING_DB = -1.0     # after leveling, true peak must not exceed this
MAX_STEPS_UP = 12          # +18 dB
MAX_STEPS_DOWN = -20       # -30 dB

QUIETEST_LUFS = -50.0  # below this a track is too quiet to measure meaningfully
CHECK_TOLERANCE_DB = 0.6  # the measured change may differ from steps * 1.5 dB by this much
CHECK_TOLERANCE_SECONDS = 0.05  # the decoded length must change by less than this
MEASURE_TIMEOUT_SECONDS = 900  # ffmpeg reads a long mix in well under this

COULD_NOT_MEASURE = "Could not measure loudness"
SERATO_ANALYZED = "Already analyzed by Serato, so its level was left alone"
# The frame Serato writes once it has analyzed a track. It stores Serato's own gain for the
# audio as it was, which a shift would make wrong by exactly the amount applied.
SERATO_AUTOTAGS = "Serato Autotags"

_JSON_BLOCK = re.compile(r"\{[^{}]*\}")


@dataclass(frozen=True)
class Loudness:
    lufs: float
    true_peak_db: float


def measure(path: Path) -> Loudness | None:
    """Integrated loudness and true peak from ffmpeg's loudnorm filter.

    None when ffmpeg fails, a value is missing or not finite, or the track measures below
    -50 LUFS (too quiet to measure).
    """
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", f"file:{Path(path)}",
             "-af", "loudnorm=print_format=json", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
            timeout=MEASURE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    blocks = _JSON_BLOCK.findall(r.stderr)
    if not blocks:
        return None
    try:
        values = json.loads(blocks[-1])
        lufs = float(values["input_i"])
        peak = float(values["input_tp"])
    except (ValueError, KeyError, TypeError):
        return None
    if not (math.isfinite(lufs) and math.isfinite(peak)) or lufs < QUIETEST_LUFS:
        return None
    return Loudness(lufs, peak)


def steps_for(loudness: Loudness, target_lufs: float) -> int:
    """Whole 1.5 dB steps that bring `loudness` nearest `target_lufs`: never raised so far
    that the true peak passes -1 dBTP, and kept within +12 and -20 steps."""
    wanted = math.floor((target_lufs - loudness.lufs) / STEP_DB + 0.5)
    if wanted > 0:
        headroom = math.floor((PEAK_CEILING_DB - loudness.true_peak_db) / STEP_DB)
        wanted = max(0, min(wanted, headroom))
    return max(MAX_STEPS_DOWN, min(MAX_STEPS_UP, wanted))


def level(path: Path, target_lufs: float, *, protected_folders: Iterable[Path]) -> Leveling:
    """Measure the file at `path`, shift its gain toward `target_lufs`, and keep the change
    only if a second measurement agrees with it.

    Works in place: `path` must be a private working copy. Raises ValueError, touching
    nothing, if `path` is inside any of `protected_folders` (the music folders). A byte copy
    is kept beside the file while it changes and put back if the change fails or does not
    check out; the copy is always removed.
    """
    path = Path(path)
    _refuse_protected(path, protected_folders)
    before = measure(path)
    if before is None:
        return Leveling(None, 0, False, COULD_NOT_MEASURE)
    if _analyzed_by_serato(path):
        return Leveling(before.lufs, 0, False, SERATO_ANALYZED)
    steps = steps_for(before, target_lufs)
    if steps == 0:
        return Leveling(before.lufs, 0, False, None)

    backup = make_temp(path.parent)
    try:
        shutil.copyfile(path, backup)
        try:
            problem = _apply_and_check(path, steps, before)
        except BaseException:
            os.replace(backup, path)
            raise
        if problem is not None:
            os.replace(backup, path)
            return Leveling(before.lufs, 0, False, problem)
        return Leveling(before.lufs, steps, True, None)
    finally:
        backup.unlink(missing_ok=True)


def _apply_and_check(path: Path, steps: int, before: Loudness) -> str | None:
    """Apply `steps` and check the result; None when it checks out, else one plain sentence
    saying why it does not. The caller puts the original back on anything but None."""
    length_before = _decoded_seconds(path)
    if length_before is None:
        return "The audio could not be read before adjusting, so it was left as it was."
    try:
        apply_gain(path, steps)
    except Exception as e:
        return f"The audio could not be adjusted ({e}), so it was left as it was."
    after = measure(path)
    if after is None:
        return "The adjusted audio could not be measured, so the original was kept."
    expected = steps * STEP_DB
    moved = after.lufs - before.lufs
    if abs(moved - expected) > CHECK_TOLERANCE_DB:
        return (f"The adjusted audio measured {moved:+.1f} dB instead of {expected:+.1f} dB,"
                " so the original was kept.")
    length_after = _decoded_seconds(path)
    if length_after is None or abs(length_after - length_before) >= CHECK_TOLERANCE_SECONDS:
        return "The adjusted audio changed length, so the original was kept."
    return None


def _analyzed_by_serato(path: Path) -> bool:
    """True when the file carries Serato's analysis frame (GEOB "Serato Autotags").

    Its stored gain would be off by the shift, and its sign convention cannot be checked
    without Serato, so such a track is left at its own level rather than corrected.
    """
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return False
    return any(frame.desc == SERATO_AUTOTAGS for frame in tags.getall("GEOB"))


def _decoded_seconds(path: Path) -> float | None:
    """Length of the audio as soundfile actually decodes it, or None if it cannot.

    Counted by reading the file through: `soundfile.info` takes an mp3's length from its
    Xing/Info header, which still gives the full length when audio has been lost.
    """
    frames = 0
    try:
        with sf.SoundFile(str(path)) as f:
            rate = f.samplerate
            while True:
                block = f.read(1 << 16, dtype="float32")
                if not len(block):
                    break
                frames += len(block)
    except Exception:
        return None
    return frames / rate if rate else None


def _refuse_protected(path: Path, folders: Iterable[Path]) -> None:
    """ValueError if `path` is inside any of `folders`. Compared without regard to case,
    as a Windows drive under WSL treats `inbox` and `Inbox` as one folder."""
    parts = tuple(p.casefold() for p in path.resolve().parts)
    for folder in folders:
        inside = tuple(p.casefold() for p in Path(folder).resolve().parts)
        if parts[:len(inside)] == inside:
            raise ValueError(f"{path} is inside {folder}: leveling only ever changes the "
                             "pipeline's private temp copy")
