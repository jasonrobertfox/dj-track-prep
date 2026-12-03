"""A small listening copy of a track, and the outline of its waveform, for the review page.

The copy is decoded with the same code the analysis uses and saved as mono Ogg Vorbis at the
analysis rate, so a time on the preview is the same time the cues were chosen at, to the
sample (a browser seeking in the mp3 itself can land a little off). It is about a fifth
the size of the mp3. The outline ("peaks") is the lowest and highest sample of every short
stretch of the track, a few dozen kilobytes, so the page can draw the waveform at once
without waiting for the audio. Only these copies are written; the track is only read.

Both are made ahead of time for every track by `Preparer`, in the background while the tool
runs (R101), and made on the spot if the page asks before the worker has got there.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import numpy as np
import soundfile as sf

from trackprep.analysis import ANALYSIS_SR, load_audio
from trackprep.store import Store

log = logging.getLogger(__name__)

FOLDER = "previews"  # beside the database
KEEP = 5000  # previews kept: in effect all of them (about 1.5 MB a track)
QUALITY = 0.8  # soundfile's compression level, 0 best to 1 smallest
# Format name -> (soundfile format, subtype, media type). Ogg is the small one; wav is for a
# browser that cannot decode Ogg (an iPhone, until recently), and is exact in the same way.
FORMATS = {"ogg": ("OGG", "VORBIS", "audio/ogg"), "wav": ("WAV", "PCM_16", "audio/wav")}
MEDIA_TYPE = FORMATS["ogg"][2]
# The outline: one (lowest, highest) pair of signed bytes for every PEAK_HOP samples.
PEAK_HOP = 210  # samples; 105 pairs a second at the analysis rate
PEAKS_PER_SECOND = ANALYSIS_SR / PEAK_HOP
_CHUNK = ANALYSIS_SR * 10  # libsndfile is safest writing Vorbis in small pieces
_making = threading.Lock()  # one track at a time: each holds a whole track in memory


def preview_for(track_path: Path, file_hash: str, folder: Path, fmt: str = "ogg") -> Path:
    """The preview of the track at `track_path` in format `fmt`, made now if `folder` has
    none yet."""
    return _prepare(track_path, file_hash, folder, fmt)[0]


def peaks_for(track_path: Path, file_hash: str, folder: Path) -> Path:
    """The waveform outline of the track at `track_path`, made now if `folder` has none."""
    return _prepare(track_path, file_hash, folder, "ogg")[1]


def is_ready(file_hash: str, folder: Path) -> bool:
    """True when the track's Ogg preview and its outline are both there."""
    return (folder / f"{file_hash}.ogg").is_file() and (folder / f"{file_hash}.peaks").is_file()


def _prepare(track_path: Path, file_hash: str, folder: Path, fmt: str) -> tuple[Path, Path]:
    """(the preview in `fmt`, the outline), making whichever is missing from one decode."""
    folder.mkdir(parents=True, exist_ok=True)
    audio, peaks = folder / f"{file_hash}.{fmt}", folder / f"{file_hash}.peaks"
    with _making:
        if audio.is_file() and peaks.is_file():
            os.utime(audio)  # used just now
            return audio, peaks
        samples = load_audio(track_path)
        if not audio.is_file():
            _write_audio(samples, audio, fmt)
        if not peaks.is_file():
            _write_peaks(samples, peaks)
        _trim(folder)
    return audio, peaks


def _write_audio(samples: np.ndarray, out: Path, fmt: str) -> None:
    container, subtype, _ = FORMATS[fmt]
    tmp = out.with_name("." + out.name + ".part")
    try:
        extra = {"compression_level": QUALITY} if fmt == "ogg" else {}
        with sf.SoundFile(str(tmp), "w", samplerate=ANALYSIS_SR, channels=1,
                          format=container, subtype=subtype, **extra) as f:
            for i in range(0, len(samples), _CHUNK):
                f.write(samples[i:i + _CHUNK])
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def _write_peaks(samples: np.ndarray, out: Path) -> None:
    """The lowest and highest sample of every PEAK_HOP samples, as signed bytes."""
    whole = len(samples) // PEAK_HOP * PEAK_HOP
    blocks = samples[:whole].reshape(-1, PEAK_HOP) if whole else np.zeros((0, PEAK_HOP), np.float32)
    pairs = np.stack([blocks.min(axis=1), blocks.max(axis=1)], axis=1) if whole else blocks[:, :2]
    data = np.clip(np.round(pairs * 127.0), -127, 127).astype(np.int8).tobytes()
    tmp = out.with_name("." + out.name + ".part")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def _trim(folder: Path) -> None:
    """Delete all but the KEEP most recently used previews."""
    made = [p for fmt in FORMATS for p in folder.glob(f"*.{fmt}")]
    kept = sorted(made, key=lambda p: p.stat().st_mtime, reverse=True)
    for old in kept[KEEP:]:
        old.unlink(missing_ok=True)


PAUSE_SECONDS = 0.5  # between tracks, so the page and the pipeline always get a turn
IDLE_SECONDS = 20.0  # how often to look for work when there is none


class Preparer:
    """Makes every track's preview and outline ahead of time, newest first, one at a time,
    in the background. `busy()` says whether the pipeline is processing a new track."""

    def __init__(self, store: Store, folder: Path, busy=lambda: False) -> None:
        self.store = store
        self.folder = folder
        self.busy = busy
        self.doing: str | None = None
        self._skip: set[int] = set()  # failed this run; not tried again until the next start

    def start(self, stop: threading.Event) -> threading.Thread:
        thread = threading.Thread(target=self.run_forever, args=(stop,),
                                  name="trackprep-waveforms", daemon=True)
        thread.start()
        return thread

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                worked = (not self.busy()) and self.step()
            except Exception:
                log.exception("the waveform worker hit an unexpected error")
                worked = False
            stop.wait(PAUSE_SECONDS if worked else IDLE_SECONDS)

    def snapshot(self) -> dict:
        tracks = self.store.recent_tracks(limit=-1)
        ready = sum(is_ready(t["file_hash"], self.folder) for t in tracks)
        return {"ready": ready, "total": len(tracks), "doing": self.doing}

    def step(self) -> bool:
        """Prepare one track. False when every track is ready."""
        for track in self.store.recent_tracks(limit=-1):
            if track["id"] in self._skip or is_ready(track["file_hash"], self.folder):
                continue
            path = track["path"]
            self.doing = path.name
            try:
                if not path.is_file():
                    self._skip.add(track["id"])
                    return True
                _prepare(path, track["file_hash"], self.folder, "ogg")
            except Exception:
                log.exception("%s: could not prepare its waveform", path.name)
                self._skip.add(track["id"])
            finally:
                self.doing = None
            return True
        return False
