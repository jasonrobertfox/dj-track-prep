"""What the pipeline is doing right now, for the status page to show.

One `Progress` is shared by the pipeline (which reports) and the web pages (which read).
It lives in memory only: it describes this run of the tool, and starts empty each time.
"""
from __future__ import annotations

import threading
import time

# The pipeline's steps for one track, in order, by the names it reports.
STEPS = (
    "reading the file", "keeping the original", "making a working copy", "name cleanup",
    "audio analysis", "cue picking", "mood tagging", "volume leveling", "cue writing",
    "cover art", "tag writing", "filing into Set Bucket", "saving the track record",
)
UNPACKING = "unpacking the zip"
RECENT = 8


class Progress:
    """Safe to use from any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._file: str | None = None
        self._step: str | None = None
        self._started = 0.0
        self._step_started = 0.0
        self._recent: list[dict] = []
        self._done = 0
        self._failed = 0
        self._seconds: list[float] = []  # how long each finished track took

    def begin(self, file: str) -> None:
        with self._lock:
            self._file, self._step = file, None
            self._started = self._step_started = time.monotonic()

    def step(self, name: str) -> None:
        with self._lock:
            self._step, self._step_started = name, time.monotonic()

    def finish(self, file: str, ok: bool, result: str) -> None:
        """`result` is the name the track was filed under, or the reason it was not."""
        with self._lock:
            took = time.monotonic() - self._started if self._file == file else 0.0
            if ok:
                self._done += 1
                if took > 0 and self._step != UNPACKING:
                    self._seconds = (self._seconds + [took])[-20:]
            else:
                self._failed += 1
            self._recent = ([{"file": file, "ok": ok, "result": result}] + self._recent)[:RECENT]
            self._file = self._step = None

    def snapshot(self) -> dict:
        with self._lock:
            now = time.monotonic()
            current = None
            if self._file is not None:
                number = STEPS.index(self._step) + 1 if self._step in STEPS else 0
                current = {"file": self._file, "step": self._step or "starting",
                           "number": number, "of": len(STEPS),
                           "seconds": round(now - self._started),
                           "step_seconds": round(now - self._step_started)}
            average = sum(self._seconds) / len(self._seconds) if self._seconds else None
            return {"current": current, "recent": list(self._recent), "done": self._done,
                    "failed": self._failed, "seconds_per_track": average}
