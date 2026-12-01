"""Bring every track's cues up to the current cue model, in the background, one track at a time.

The way cues are chosen (`cues.MODEL_VERSION`) changes as it is improved. Each track
records which version chose its cues. While the tool runs, this worker takes the tracks
that are behind, newest first, chooses their cues again and writes them, one whole track
at a time, so the review page stays up and every track on it is always in one piece: the
file, the store and the page agree. Jason asked for exactly this (R97): "The model should
just be a version and it should be rolling and apply to songs asynchronous from the player
front end."

It keeps the tool's promises. A cue Jason placed by hand stays where he put it. A file whose
cues were changed in other software is left alone. A track being worked on from the page is
never written at the same moment: both take the same lock.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

from trackprep import serato
from trackprep.agreement import checked_cues, unsure_names
from trackprep.analysis import ANALYSIS_SR, load_audio
from trackprep.cues import (MODEL_VERSION, START_PAD, as_in_file, hot_cues, marks, moved_removals,
                            paint, palette, with_edited)
from trackprep.energy import bar_bands, bar_levels
from trackprep.flags import FLAG_UNSURE_CUES, UNSURE_CUES_START
from trackprep.store import Store
from trackprep.tags import write_start

log = logging.getLogger(__name__)

PAUSE_SECONDS = 1.0  # between tracks, so the page and the pipeline always get a turn
IDLE_SECONDS = 15.0  # how often to look for work when there is none
RETRY_SECONDS = 300.0  # a file that was in use when reached is tried again after this long
RECENT = 40  # how many just-updated tracks the page can ask about


class Recuer:
    """The background worker. `lock` is the one the review page's corrections hold while
    they write a file; `embedder` is the mood model, for the agreement check; `busy()`
    says whether the pipeline is processing a new track right now (new tracks go first)."""

    def __init__(self, store: Store, lock: threading.Lock, embedder, busy=lambda: False) -> None:
        self.store = store
        self.lock = lock
        self.embedder = embedder
        self.busy = busy
        self.doing: str | None = None
        self._skip: set[int] = set()  # failed this run; not tried again until the next start
        self._in_use: dict[int, float] = {}  # in use when reached: when to try it again
        self._unpainted: set[int] = set()  # recolored in the DJ software: left as they are
        self._updated: deque[tuple[int, int]] = deque(maxlen=RECENT)  # (sequence, track id)
        self._sequence = 0

    def start(self, stop: threading.Event) -> threading.Thread:
        thread = threading.Thread(target=self.run_forever, args=(stop,),
                                  name="trackprep-recue", daemon=True)
        thread.start()
        return thread

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                worked = (not self.busy()) and self.step()
            except Exception:  # never let the worker die: the page relies on its progress
                log.exception("the cue worker hit an unexpected error")
                worked = False
            stop.wait(PAUSE_SECONDS if worked else IDLE_SECONDS)

    def snapshot(self) -> dict:
        """What the page shows: the model version, how many tracks are on it, what is being
        done now, and the tracks updated lately as (sequence, id)."""
        current, total = self.store.cue_version_counts(MODEL_VERSION)
        return {"version": MODEL_VERSION, "current": current, "total": total,
                "doing": self.doing, "updated": list(self._updated)}

    def step(self) -> bool:
        """Bring one track up to date. False when no track is behind."""
        now = time.monotonic()
        waiting = {i for i, again in self._in_use.items() if again > now}
        track = self.store.next_behind(MODEL_VERSION, skip=self._skip | waiting)
        if track is None:
            return self._paint_one(waiting)
        track_id, path = track["id"], track["path"]
        self.doing = path.name
        try:
            if not path.is_file():
                self._skip.add(track_id)  # nothing to write; look again after a restart
                return True
            track = self._with_bar_levels(track)
            picks = checked_cues(path, track["analysis"], self.embedder)  # slow; not locked
            bpm = track["analysis"].bpm
            gap = 16 * 60.0 / bpm if bpm > 0 else 4.0
            with self.lock:
                saved = self.store.get_cues(track_id)  # read again: he may have moved one
                removed = self.store.removed_cues(track_id)
                cues = paint(with_edited(saved, picks, gap, removed), palette(self.store.cue_colors()))
                moved = moved_removals(picks, removed, gap)
                in_file = marks(serato.read_cues(path))
                # A record with no hot cues over a file whose only cues are in Serato's
                # older cue block, which is not read here: those are not the tool's.
                foreign = not marks(saved) and not in_file and serato.has_cues(path)
                left_alone = foreign or (in_file != marks(saved) and in_file != marks(cues))
                if left_alone:
                    log.info("%s: its cues were changed in other software; left alone", path.name)
                elif marks(cues) != marks(saved):
                    # A file that already holds exactly these cues is this worker's own
                    # write from a run that stopped before the record was saved: finish it.
                    if in_file != marks(cues):
                        serato.write_cues(path, cues, replace=True)
                    self.store.save_cues(track_id, cues, moved=moved)
                    flags = [f for f in self.store.get_track(track_id)["flags"]
                             if not f.startswith(UNSURE_CUES_START)]
                    unsure = unsure_names(cues)
                    if unsure:
                        flags.append(FLAG_UNSURE_CUES.format(names=", ".join(unsure)))
                    self.store.set_flags(track_id, flags)
                elif cues != saved or moved:  # no hot cue changes: only what the store notes
                    self.store.save_cues(track_id, cues, moved=moved)
                if not left_alone:
                    # The start marker goes with the file too (R107). Nothing is written
                    # when the file already holds it, as it does after `write_cues` above.
                    start = next((c.seconds for c in cues if c.pad == START_PAD), None)
                    if start is not None:
                        write_start(path, start)
                self.store.set_cue_version(track_id, MODEL_VERSION)
            self._sequence += 1
            self._updated.append((self._sequence, track_id))
            return True
        except PermissionError:
            # Windows: something has the file open (the page is playing it, Drive is
            # syncing it). The save swapped nothing in, so it is simply tried again later.
            log.info("%s: in use just now; its cues will be brought up to date later", path.name)
            self._in_use[track_id] = time.monotonic() + RETRY_SECONDS
            return True
        except Exception:
            log.exception("%s: could not bring its cues up to date", path.name)
            self._skip.add(track_id)
            return True
        finally:
            self.doing = None

    def _paint_one(self, waiting: set[int]) -> bool:
        """Recolor one track whose cues are not in their names' colors: Jason changed a
        color on the settings page (R109). False when every track is in its colors.

        A file whose hot cues are not as the tool saved them, color included, was changed
        in the DJ software (he may have recolored a cue there): it is left as it is."""
        colors = palette(self.store.cue_colors())
        for track in self.store.recent_tracks(limit=-1):
            track_id, path = track["id"], track["path"]
            if track_id in self._skip or track_id in waiting or track_id in self._unpainted:
                continue
            saved = self.store.get_cues(track_id)
            if paint(saved, colors) == saved:
                continue
            self.doing = path.name
            try:
                with self.lock:
                    saved = self.store.get_cues(track_id)  # again, under the lock
                    painted = paint(saved, colors)
                    if hot_cues(painted) != hot_cues(saved):
                        if not path.is_file() or as_in_file(serato.read_cues(path)) != as_in_file(saved):
                            log.info("%s: its cues were changed in other software; colors left alone",
                                     path.name)
                            self._unpainted.add(track_id)
                            return True
                        serato.write_cues(path, painted, replace=True)
                    self.store.save_cues(track_id, painted)
                self._sequence += 1
                self._updated.append((self._sequence, track_id))
            except PermissionError:
                log.info("%s: in use just now; it will be recolored later", path.name)
                self._in_use[track_id] = time.monotonic() + RETRY_SECONDS
            except Exception:
                log.exception("%s: could not recolor its cues", path.name)
                self._skip.add(track_id)
            finally:
                self.doing = None
            return True
        return False

    def _with_bar_levels(self, track: dict) -> dict:
        """The track, with the per-bar levels measured first if it was analysed before they
        were kept."""
        a = track["analysis"]
        if a.bar_levels is not None and a.bar_bands is not None:
            return track
        samples = load_audio(track["path"])
        if a.bar_levels is None:
            self.store.set_bar_levels(track["id"], bar_levels(samples, ANALYSIS_SR, a.downbeats))
        if a.bar_bands is None:
            self.store.set_bar_bands(track["id"], bar_bands(samples, ANALYSIS_SR, a.downbeats))
        return self.store.get_track(track["id"])

