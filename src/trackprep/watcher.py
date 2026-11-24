"""Poll `Inbox` and hand each new, fully written file to a callback, one at a time.

Polling only: file-change notifications do not cross from Windows into WSL.

A file is ready once it has been seen at the same size (and modification time) on two
consecutive polls, so a file still being copied in is never handed over half-written. A
zero-byte file is never ready. A file handed over that is still in `Inbox` afterwards (the
pipeline could not move it) is not handed over again until its size or modification time
changes, so a stuck file is not re-attempted on every poll. A failed listing or a failed
stat (a locked file, the Windows drive briefly gone) does not count as the file leaving.

Every regular file directly inside `Inbox` is handed over except hidden files, partial
downloads and Windows folder clutter. Non-mp3 files are handed over too: the pipeline moves
them to `Needs attention` with a reason, so nothing is dropped silently.
"""
from __future__ import annotations

import logging
import os
import stat
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

PARTIAL_SUFFIXES = (".part", ".crdownload", ".tmp", ".download")
CLUTTER_NAMES = ("desktop.ini", "thumbs.db")

# (size in bytes, modification time in ns)
_Signature = tuple[int, int]


def is_ignored(name: str) -> bool:
    lower = name.lower()
    return name.startswith(".") or lower.endswith(PARTIAL_SUFFIXES) or lower in CLUTTER_NAMES


class Watcher:
    def __init__(self, inbox: Path, on_ready: Callable[[Path], None], interval: float = 5.0):
        self.inbox = Path(inbox)
        self.on_ready = on_ready
        self.interval = interval
        self._last_seen: dict[Path, _Signature] = {}  # what the previous poll saw
        self._handed: dict[Path, _Signature] = {}  # what each file was when handed over
        self._listing_failed = False

    def poll_once(self) -> list[Path]:
        """Look at `Inbox` once and hand over every file that is ready. Returns those files."""
        scan = self._scan()
        if scan is None:  # Inbox could not be read: change nothing, try again next poll
            return []
        current, unreadable = scan
        ready = [path for path, sig in current.items()
                 if sig[0] > 0
                 and self._last_seen.get(path) == sig
                 and self._handed.get(path) != sig]
        self._last_seen = current
        # Forget a hand-over only once the file is really gone, not when a stat failed.
        self._handed = {p: sig for p, sig in self._handed.items()
                        if p in current or p in unreadable}

        handed: list[Path] = []
        for path in sorted(ready, key=lambda p: (current[p][1], p.name)):
            try:
                sig = _signature(path)
            except OSError:
                sig = None
            if sig != current[path]:
                # Changed while an earlier file was being processed: it starts over and
                # waits for two stable polls again.
                self._last_seen.pop(path, None)
                continue
            self._handed[path] = sig
            handed.append(path)
            try:
                self.on_ready(path)
            except Exception:
                log.exception("%s: processing failed; left in Inbox until the file changes",
                              path.name)
        return handed

    def run_forever(self, stop: threading.Event | None = None) -> None:
        """Poll every `interval` seconds until Ctrl+C, or until `stop` is set.

        With `stop`, the wait between polls ends as soon as it is set, so a watcher on a
        background thread stops promptly (after the file it is handing over, if any).
        """
        try:
            while stop is None or not stop.is_set():
                try:
                    self.poll_once()
                except Exception:
                    log.exception("Inbox poll failed; trying again next poll")
                if stop is None:
                    time.sleep(self.interval)
                else:
                    stop.wait(self.interval)
        except KeyboardInterrupt:
            pass
        log.info("Stopped watching %s", self.inbox)

    def _scan(self) -> tuple[dict[Path, _Signature], set[Path]] | None:
        """(regular files with their signatures, files whose stat failed), or None when the
        Inbox listing itself failed."""
        try:
            names = os.listdir(self.inbox)
        except OSError as e:
            if not self._listing_failed:
                log.warning("Cannot read the Inbox folder %s: %s", self.inbox, e)
                self._listing_failed = True
            return None
        if self._listing_failed:
            log.info("Inbox folder %s is readable again", self.inbox)
            self._listing_failed = False
        found: dict[Path, _Signature] = {}
        unreadable: set[Path] = set()
        for name in names:
            if is_ignored(name):
                continue
            path = self.inbox / name
            try:
                sig = _signature(path)
            except OSError as e:  # locked or briefly unavailable: not ready, not gone
                log.debug("%s: cannot stat it this poll: %s", name, e)
                unreadable.add(path)
                continue
            if sig is not None:
                found[path] = sig
        return found, unreadable


def _signature(path: Path) -> _Signature | None:
    """Size and modification time of a regular file, or None if it is not one or is gone.

    Any other stat failure (a locked file, a drive briefly unavailable) is raised.
    """
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return st.st_size, st.st_mtime_ns
