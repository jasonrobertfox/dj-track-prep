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
import tempfile
import threading
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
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
BLOCK_SECONDS = 1.0  # the decoded audio is compared in blocks this long
BLOCK_MIN_DB = -60.0  # blocks quieter than this in the original are not compared
BLOCK_TOLERANCE_DB = 0.5  # each compared block's RMS and peak must move by steps * 1.5 dB
                          # within this
# Up to this share of the compared blocks may move by another amount. A gain field held at 0
# (a silent granule) or clamped at 0 or 255 does not move, and the last frame before
# unrecognized trailing data is left unedited on purpose (framegain); a block holding one of
# those moves by less. Above this share the change is not the one intended, so it is not
# kept.
BLOCK_ALLOWED_OFF = 0.02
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
    saying why it does not. The caller puts the original back on anything but None.

    Four checks, all of which must pass: the loudness moved by `steps * 1.5` dB; the
    decoded length is unchanged; decoding gives no error the original did not; and the
    audio moved by that amount block by block, not just on average. Each file is decoded
    once, by ffmpeg, and that one decode serves the last three checks.
    """
    original = _decode(path)
    if original is None:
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
    leveled = _decode(path)
    if leveled is None:
        return "The adjusted audio could not be decoded, so the original was kept."
    if abs(leveled.seconds - original.seconds) >= CHECK_TOLERANCE_SECONDS:
        return "The adjusted audio changed length, so the original was kept."
    if leveled.errors - original.errors:
        return ("Decoding the adjusted audio gave errors the original did not, so the "
                "original was kept.")
    off, compared = _blocks_off(original, leveled, expected)
    if off > BLOCK_ALLOWED_OFF * compared:
        return (f"{off} of {compared} parts of the adjusted audio did not change by "
                f"{expected:+.1f} dB, so the original was kept.")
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


@dataclass(frozen=True)
class _Decoded:
    """What one full decode of a file tells the checks."""

    seconds: float  # length as actually decoded, not as the Xing/Info header says
    errors: Counter  # ffmpeg's error lines, with object addresses removed
    rms: np.ndarray  # per block and channel
    peak: np.ndarray  # per block and channel, absolute


_ADDRESS = re.compile(r" @ 0x[0-9a-fA-F]+")


def _decode(path: Path) -> _Decoded | None:
    """Decode the whole file once with ffmpeg's floating-point mp3 decoder (`-v error`,
    float samples on stdout) and keep its length, its error lines and each block's RMS and
    peak; None if it cannot.

    The samples are summarised block by block as they arrive, so a long mix never sits in
    memory. Channel count and sample rate come from the file's header, which gives those
    right; only its length is untrustworthy.
    """
    try:
        info = sf.info(str(path))
        rate, channels = int(info.samplerate), int(info.channels)
    except Exception:
        return None
    if rate <= 0 or channels <= 0:
        return None
    block_bytes = int(rate * BLOCK_SECONDS) * channels * 4
    rms, peak, samples = [], [], 0
    with tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(
                ["ffmpeg", "-hide_banner", "-nostats", "-v", "error",
                 # The floating-point decoder: samples past full scale are kept, not
                 # clipped. Without it the decode fails, and the track is left unleveled.
                 "-c:a", "mp3float", "-i", f"file:{path}",
                 "-ac", str(channels), "-ar", str(rate), "-f", "f32le", "-"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err)
        except OSError:
            return None
        # The same bound as `measure`: past it ffmpeg is killed, and the decode has failed.
        timed_out = threading.Event()

        def stop() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(MEASURE_TIMEOUT_SECONDS, stop)
        timer.daemon = True
        timer.start()
        try:
            with proc:
                while True:
                    chunk = proc.stdout.read(block_bytes)
                    if not chunk:
                        break
                    frames = len(chunk) // (4 * channels)
                    if frames == 0:
                        continue
                    block = np.frombuffer(chunk[:frames * 4 * channels], dtype="<f4")
                    block = block.reshape(frames, channels).astype(np.float64)
                    rms.append(np.sqrt(np.mean(block ** 2, axis=0)))
                    peak.append(np.max(np.abs(block), axis=0))
                    samples += frames
        finally:
            timer.cancel()
        if timed_out.is_set() or proc.returncode != 0:
            return None
        err.seek(0)
        lines = err.read().decode("utf-8", "replace").splitlines()
    errors = Counter(_ADDRESS.sub("", line) for line in lines if line.strip())
    shape = (0, channels)
    return _Decoded(samples / rate, errors,
                    np.array(rms).reshape(-1, channels) if rms else np.zeros(shape),
                    np.array(peak).reshape(-1, channels) if peak else np.zeros(shape))


def _blocks_off(original: _Decoded, leveled: _Decoded, expected_db: float) -> tuple[int, int]:
    """(blocks that did not move by `expected_db`, blocks compared), each channel of each
    block counted once.

    A block is compared when its original RMS is above -60 dBFS (quieter blocks measure
    unreliably), however loud: `_decode` uses ffmpeg's floating-point decoder, which does
    not clip, so a clipped master's blocks past full scale move like any other. Both its RMS
    and its peak must move by `expected_db`: a gain shift scales every sample alike, so both
    move exactly, and the peak also shows a short click or burst that a one-second RMS
    averages away.
    """
    n = min(len(original.rms), len(leveled.rms))
    compared = original.rms[:n] > 10 ** (BLOCK_MIN_DB / 20)

    def moved(before: np.ndarray, after: np.ndarray) -> np.ndarray:
        with np.errstate(divide="ignore", invalid="ignore"):
            return 20 * np.log10(np.where(compared, after[:n], 1.0)
                                 / np.where(compared, before[:n], 1.0))

    rms_ok = np.abs(moved(original.rms, leveled.rms) - expected_db) <= BLOCK_TOLERANCE_DB
    peak_ok = np.abs(moved(original.peak, leveled.peak) - expected_db) <= BLOCK_TOLERANCE_DB
    off = compared & ~(rms_ok & peak_ok)
    return int(off.sum()), int(compared.sum())


def _refuse_protected(path: Path, folders: Iterable[Path]) -> None:
    """ValueError if `path` is inside any of `folders`. Compared without regard to case,
    as a Windows drive under WSL treats `inbox` and `Inbox` as one folder."""
    parts = tuple(p.casefold() for p in path.resolve().parts)
    for folder in folders:
        inside = tuple(p.casefold() for p in Path(folder).resolve().parts)
        if parts[:len(inside)] == inside:
            raise ValueError(f"{path} is inside {folder}: leveling only ever changes the "
                             "pipeline's private temp copy")
