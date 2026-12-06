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
from trackprep.agreement import checked_cues, with_cue_flags
from trackprep.analysis import ANALYSIS_SR, load_audio
from trackprep.camelot import to_camelot
from trackprep.cues import (MODEL_VERSION, START_PAD, as_in_file, hot_cues, marks, moved_removals,
                            paint, palette, with_edited)
from trackprep.energy import bar_bands, bar_levels
from trackprep.checks import VERSION as CHECKS_VERSION, check as run_checks
from trackprep.flags import check_flags
from trackprep.structure import stems_folder
from trackprep.store import Store
from trackprep.twoway import STALE, adopt
from trackprep.tags import read_title, title_text, without_key, write_start, write_title

log = logging.getLogger(__name__)

PAUSE_SECONDS = 1.0  # between tracks, so the page and the pipeline always get a turn
IDLE_SECONDS = 15.0  # how often to look for work when there is none
RETRY_SECONDS = 300.0
ADOPT_PER_LOOK = 10  # files looked at for Serato's changes each time the worker is idle  # a file that was in use when reached is tried again after this long
RECENT = 40  # how many just-updated tracks the page can ask about


class Recuer:
    """The background worker. `lock` is the one the review page's corrections hold while
    they write a file; `embedder` is the mood model, for the agreement check; `busy()`
    says whether the pipeline is processing a new track right now (new tracks go first)."""

    def __init__(self, store: Store, lock: threading.Lock, embedder, busy=lambda: False,
                 settings=None) -> None:
        self.settings = settings  # where the stems are kept, for the second opinions
        self.store = store
        self.lock = lock
        self.embedder = embedder
        self.busy = busy
        self.doing: str | None = None
        self._skip: set[int] = set()  # failed this run; not tried again until the next start
        self._in_use: dict[int, float] = {}  # in use when reached: when to try it again
        self._unpainted: set[int] = set()  # recolored in the DJ software: left as they are
        self._titled: set[int] = set()  # looked at for the key in the title this run
        self._flagged: set[int] = set()  # cue flags brought up to the current rules this run
        self._adopt_at = -1  # where the look for Serato's changes has got to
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
            return (self._adopt_some(waiting) or self._paint_one(waiting) or self._title_one(waiting)
                    or self._flag_one(waiting) or self._check_one(waiting))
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
                file_cues = serato.read_cues(path)
                in_file = marks(file_cues)
                removed = self.store.removed_cues(track_id)
                old_frame_only = not file_cues and serato.has_cues(path)
                taken = None if old_frame_only else adopt(saved, file_cues, self.store.written_cues(track_id))
                stale = taken == STALE
                if stale:
                    log.info("%s: an older set of its cues came back; the current ones go back in", path.name)
                    taken = None
                if taken is not None and in_file != marks(paint(with_edited(saved, picks, gap, removed),
                                                                palette(self.store.cue_colors()))):
                    # Changed in Serato (not this worker's own write cut short): the record
                    # takes his changes first, so the re-pick below keeps them (R113).
                    saved, gone = taken
                    self.store.save_cues(track_id, saved, removed=gone)
                    removed = self.store.removed_cues(track_id)
                cues = paint(with_edited(saved, picks, gap, removed), palette(self.store.cue_colors()))
                moved = moved_removals(picks, removed, gap)
                # A record with no hot cues over a file whose only cues are in Serato's
                # older cue block, which is not read here: those are not the tool's.
                foreign = not marks(saved) and not in_file and serato.has_cues(path)
                left_alone = foreign or (not stale and in_file != marks(saved) and in_file != marks(cues))
                if left_alone:
                    log.info("%s: its cues were changed in other software; left alone", path.name)
                elif marks(cues) != marks(saved):
                    # A file that already holds exactly these cues is this worker's own
                    # write from a run that stopped before the record was saved: finish it.
                    if in_file != marks(cues):
                        serato.write_cues(path, cues, replace=True)
                    self.store.save_cues(track_id, cues, moved=moved)
                    self.store.set_flags(track_id, with_cue_flags(
                        self.store.get_track(track_id)["flags"], cues, bpm))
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

    def _adopt_some(self, waiting: set[int]) -> bool:
        """Look at a few tracks' files, in turn, for cues changed in Serato, and take the
        first change found into the record (R113). Every track is looked at about every few
        minutes while the worker has nothing else to do. True when something was taken."""
        tracks = self.store.recent_tracks(limit=-1)
        if not tracks:
            return False
        for _ in range(min(ADOPT_PER_LOOK, len(tracks))):
            self._adopt_at = (self._adopt_at + 1) % len(tracks)
            track = tracks[self._adopt_at]
            track_id, path = track["id"], track["path"]
            if track_id in self._skip or track_id in waiting or not path.is_file():
                continue
            try:
                with self.lock:
                    saved = self.store.get_cues(track_id)
                    in_file = serato.read_cues(path)
                    if not in_file and serato.has_cues(path):
                        continue  # its cues are only in Serato's older cue block: not read here
                    taken = adopt(saved, in_file, self.store.written_cues(track_id))
                    if taken is None:
                        continue
                    if taken == STALE:
                        # An older copy of the tool's own cues came back (a sync, or Serato
                        # writing back what it remembered): the current ones go back in.
                        serato.write_cues(path, saved, replace=True)
                        log.info("%s: an older set of its cues came back; put the current ones back",
                                 path.name)
                        return True
                    cues, gone = taken
                    self.store.save_cues(track_id, cues, removed=gone)
                    fresh = self.store.get_track(track_id)
                    self.store.set_flags(track_id, with_cue_flags(fresh["flags"], cues,
                                                                  fresh["analysis"].bpm))
                log.info("%s: took the cues changed in Serato into the record", path.name)
                self._sequence += 1
                self._updated.append((self._sequence, track_id))
                return True
            except PermissionError:
                self._in_use[track_id] = time.monotonic() + RETRY_SECONDS
            except Exception:
                log.exception("%s: could not read its cues to look for Serato's changes", path.name)
        return False

    def _title_one(self, waiting: set[int]) -> bool:
        """Put the key at the end of one track's title tag, where the title is still the
        tool's own (R113, R117: tracks titled with the key in front move it to the end). A
        title changed in the DJ software is left as it is."""
        for track in self.store.recent_tracks(limit=-1):
            track_id, path = track["id"], track["path"]
            if track_id in self._titled or track_id in self._skip or track_id in waiting:
                continue
            self._titled.add(track_id)
            if not path.is_file():
                continue
            try:
                with self.lock:
                    fresh = self.store.get_track(track_id)  # the key may have been set since
                    want = title_text(fresh["name"], to_camelot(fresh["analysis"].key))
                    now = read_title(path)
                    if now == want or now is None or without_key(now) != title_text(fresh["name"]):
                        continue
                    write_title(path, want)
                log.info("%s: the key is at the end of its title", path.name)
                return True
            except PermissionError:
                self._titled.discard(track_id)
                self._in_use[track_id] = time.monotonic() + RETRY_SECONDS
            except Exception:
                log.exception("%s: could not put the key in its title", path.name)
        return False

    def _flag_one(self, waiting: set[int]) -> bool:
        """Bring one track's cue flags up to the current rules from the cues it has (R117),
        so a change to what is flagged (the breakdown length, say) needs only a restart,
        not a re-pick. Only the record changes. A track he has confirmed keeps its flags:
        he has looked."""
        for track in self.store.recent_tracks(limit=-1):
            track_id = track["id"]
            if track_id in self._flagged or track_id in self._skip or track_id in waiting:
                continue
            self._flagged.add(track_id)
            with self.lock:
                try:
                    if self.store.get_tags(track_id)[2]:
                        continue
                except KeyError:
                    pass
                fresh = self.store.get_track(track_id)
                flags = with_cue_flags(fresh["flags"], self.store.get_cues(track_id),
                                       fresh["analysis"].bpm)
                if sorted(flags) == sorted(fresh["flags"]):
                    continue
                self.store.set_flags(track_id, flags)
            return True
        return False

    def _check_one(self, waiting: set[int]) -> bool:
        """The second opinions on one track's key and beat grid (R114), from its stems.
        Only the record changes: its checks and its flags."""
        for track in self.store.recent_tracks(limit=-1):
            done = track.get("checks") or {}
            if done.get("version", 0) >= CHECKS_VERSION or track["id"] in self._skip or track["id"] in waiting:
                continue
            folder = stems_folder(self.settings, track["file_hash"]) if self.settings else None
            if folder is None or not all((folder / f"{n}.ogg").is_file() for n in ("bass", "other", "drums")):
                continue
            self.doing = track["path"].name
            try:
                result = run_checks(folder, track["analysis"])  # slow; not locked
                with self.lock:
                    fresh = self.store.get_track(track["id"])  # flags may have changed meanwhile
                    if (fresh.get("checks") or {}).get("key_relation") == "set":
                        result["key_relation"] = "set"  # he set the key by ear: not disputed
                    first = to_camelot(fresh["analysis"].key) if fresh["analysis"].key else None
                    self.store.set_checks(track["id"], result, check_flags(fresh["flags"], result, first))
                self._sequence += 1
                self._updated.append((self._sequence, track["id"]))
            except Exception:
                log.exception("%s: could not check its key and grid", track["path"].name)
                self._skip.add(track["id"])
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

