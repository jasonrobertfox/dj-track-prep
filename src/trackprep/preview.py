"""A small listening copy of a track for the cue page.

It is decoded with the same code the analysis uses and saved as mono Ogg Vorbis at the
analysis rate, so a time on the preview is the same time the cues were chosen at, to the
sample (a browser seeking in the mp3 itself can land a little off). It is about a fifth
the size of the mp3. Only this copy is written; the track is only read.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import soundfile as sf

from trackprep.analysis import ANALYSIS_SR, load_audio

FOLDER = "previews"  # beside the database
KEEP = 40  # previews kept; the least recently used go first
QUALITY = 0.8  # soundfile's compression level, 0 best to 1 smallest
# Format name -> (soundfile format, subtype, media type). Ogg is the small one; wav is for a
# browser that cannot decode Ogg (an iPhone, until recently), and is exact in the same way.
FORMATS = {"ogg": ("OGG", "VORBIS", "audio/ogg"), "wav": ("WAV", "PCM_16", "audio/wav")}
MEDIA_TYPE = FORMATS["ogg"][2]
_CHUNK = ANALYSIS_SR * 10  # libsndfile is safest writing Vorbis in small pieces
_making = threading.Lock()  # one preview at a time: each holds a whole track in memory


def preview_for(track_path: Path, file_hash: str, folder: Path, fmt: str = "ogg") -> Path:
    """The preview of the track at `track_path` in format `fmt`, made now if `folder` has
    none yet."""
    container, subtype, _ = FORMATS[fmt]
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{file_hash}.{fmt}"
    with _making:
        if out.is_file():
            os.utime(out)  # used just now
            return out
        samples = load_audio(track_path)
        tmp = folder / f".{file_hash}.part"
        try:
            extra = {"compression_level": QUALITY} if fmt == "ogg" else {}
            with sf.SoundFile(str(tmp), "w", samplerate=ANALYSIS_SR, channels=1,
                              format=container, subtype=subtype, **extra) as f:
                for i in range(0, len(samples), _CHUNK):
                    f.write(samples[i:i + _CHUNK])
            os.replace(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)
        _trim(folder)
    return out


def _trim(folder: Path) -> None:
    """Delete all but the KEEP most recently used previews."""
    made = [p for fmt in FORMATS for p in folder.glob(f"*.{fmt}")]
    kept = sorted(made, key=lambda p: p.stat().st_mtime, reverse=True)
    for old in kept[KEEP:]:
        old.unlink(missing_ok=True)
