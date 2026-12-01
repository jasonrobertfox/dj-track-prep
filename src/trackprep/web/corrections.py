"""The changes the review page makes: each writes the mp3 first, then the store.

If the file cannot be written, the store is left as it was, so the two never disagree.
The one exception is a vocabulary rename or removal, which touches many files: a file that
cannot be written is skipped, named in the result and flagged in the store as out of date,
and the word itself still changes. Any later successful write to that file clears the flag;
"Looks right" on a flagged track writes the file.

Every file write goes through `atomic.save_atomically`: the track is copied beside itself,
the copy is changed and swapped in, so a cut-off write never leaves a damaged file, and a
file another program holds open is refused (409) and left as it was. A vocabulary rename or
removal across many tracks therefore copies each of those files once.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import math
import threading
from dataclasses import replace
from typing import Callable

from mutagen import MutagenError

from trackprep.artwork import embedded_pictures, generate_cover
from trackprep import serato
from trackprep.camelot import from_camelot, to_camelot
from trackprep.cues import (ADDED, CUE, HOT_NAMES, MAX_CUES, SERATO_COLORS, START_PAD, UNSURE,
                            _parts, as_in_file, color_of, marks, next_name, paint, palette,
                            standard_name, stands_in)
from trackprep.flags import (
    FLAG_NAME_GUESSED, FLAG_NO_KEY, FLAG_NO_MOODS, FLAG_NO_NAME, FLAG_UNSURE_CUES,
    KEY_SUGGESTED_START, KEYS_DIFFER_START, UNSURE_CUES_START, WEAK_KEY_START,
)
from trackprep.models import Cue, Loop, TrackName
from trackprep.twoway import STALE, adopt
from trackprep.moods import MoodModel
from trackprep.store import Store
from trackprep.tags import (move_into, rename_in_place, write_key, write_moods, write_name,
                            write_start)

log = logging.getLogger(__name__)

ENERGY_MIN, ENERGY_MAX = 1, 10
MAX_WORD_LENGTH = 30

FILE_LOCKED = ("Could not update the file -- it may be open in your DJ software. "
               "Close it there and try again.")
FILE_GONE = "This track's file is no longer where the tool left it."
FILE_STALE = "The file still has old words -- tap Looks right to write them again."
NO_SUCH_TRACK = "No such track."
NOT_A_WORD = '"{word}" is not one of the mood words.'
WORD_TAKEN = '"{word}" is already one of the mood words.'
WORD_EMPTY = "Type a word first."
WORD_TOO_LONG = f"A mood word can be at most {MAX_WORD_LENGTH} characters."
WORD_HAS_COMMA = "A mood word cannot contain a comma."
WORD_HAS_CONTROL = "A mood word cannot contain tabs, line breaks or other hidden characters."
MAX_NAME_LENGTH = 200
NAME_EMPTY = "A track needs both an artist and a title."
NAME_BAD = "That name is too long or has hidden characters in it."
KEY_UNKNOWN = "That is not a key. Use a Camelot code like 8A, or a key like Am or F#."
REMOVED = "Removed from the set on the review page"
NO_SUCH_CUE = "This track has no cue on that pad."
PAD_TAKEN = "That pad already has a cue. Drag it to another pad first, or pick an empty one."
NOT_A_CUE_NAME = "A cue is named one of: " + ", ".join(HOT_NAMES) + "."
START_STAYS = "The start marker cannot be deleted, renamed or put on a pad."
NOT_A_COLOR = "Pick one of the colors shown: they are the ones Serato can show."
CUE_OUTSIDE = "A cue has to sit inside the track."
LOOP_BAD = "A loop has to sit inside the track and be between a beat and two minutes long."
LOOP_BARS_BAD = "A loop is half a bar to 64 bars long."
LOOPS_FULL = "All eight loop slots in this file are in use. Delete one first."
LOOP_ALREADY = "That loop is already saved."
NO_SUCH_LOOP = "This track has no loop of the tool's in that slot."
LOOP_CHANGED_ELSEWHERE = ("That loop was changed in your DJ software, so it was left as it "
                          "is there. Save this one as a new loop instead.")
LOOP_REFUSED = ("This file's Serato cue data holds something the tool cannot rewrite safely, "
                "so loops cannot be saved or deleted here. Set the loop in your DJ software.")
MIN_LOOP_SECONDS = 0.2
MAX_LOOP_SECONDS = 120.0
MAX_LOOP_BARS = 64
CUE_NOT_AS_SHOWN = ("This track's cues were updated after the page drew them, so nothing was "
                    "moved. The cues shown now are the current ones.")
CUES_CHANGED_ELSEWHERE = ("The cues in this file were changed in other software since trackprep "
                          "wrote them, so it has left them alone.")
NAME_FLAGS = (FLAG_NO_NAME, FLAG_NAME_GUESSED)


class CorrectionError(Exception):
    """A change that was refused. `message` is one plain line for the page; `status` its HTTP code."""

    status = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFound(CorrectionError):
    status = 404


class Conflict(CorrectionError):
    status = 409


class Gone(CorrectionError):
    status = 410


class Invalid(CorrectionError):
    status = 422


def display_name(name: TrackName) -> str:
    """`Artist - Title (Version)`, as the row shows it."""
    title = f"{name.title} ({name.version})" if name.version else name.title
    return f"{name.artist} - {title}"


def _field(raw: str, empty: str) -> str:
    """An artist or title as typed, trimmed; Invalid when empty or holding hidden characters."""
    value = " ".join((raw or "").split())
    if not value:
        raise Invalid(empty)
    if len(value) > MAX_NAME_LENGTH or not value.isprintable():
        raise Invalid(NAME_BAD)
    return value


def normalize_word(raw: str) -> str:
    """A new mood word trimmed and lower-cased, or Invalid with the reason."""
    word = raw.strip().lower()
    if not word:
        raise Invalid(WORD_EMPTY)
    if len(word) > MAX_WORD_LENGTH:
        raise Invalid(WORD_TOO_LONG)
    if "," in word:
        raise Invalid(WORD_HAS_COMMA)
    if not word.isprintable():
        raise Invalid(WORD_HAS_CONTROL)
    return word


class Corrections:
    # `lock` is held while a correction writes a file. The background cue worker takes the
    # same one, so the two never write one track at the same moment.
    @property
    def lock(self) -> threading.Lock:
        return self._lock

    """Every change goes through here, one at a time, so two taps never interleave."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._lock = threading.Lock()

    # -- one track -----------------------------------------------------------------

    def toggle_word(self, track_id: int, word: str) -> None:
        """Switch `word` on or off. Switching a word on switches off the others on its scale."""
        with self._lock:
            track, words, energy = self._load(track_id)
            vocabulary = self.store.vocabulary()
            if word not in vocabulary:
                raise NotFound(NOT_A_WORD.format(word=word))
            if word in words:
                words.discard(word)
            else:
                for group in self.store.scale_groups():
                    if word in group:
                        words -= set(group)
                words.add(word)
            self._write(track, vocabulary, words, energy)
            self.store.set_tags(track_id, words, energy, confirmed=True)
            if words:
                self.store.set_flags(track_id, [f for f in track["flags"] if f != FLAG_NO_MOODS])

    def nudge_energy(self, track_id: int, delta: int) -> None:
        """Move energy by `delta`, kept within 1..10."""
        with self._lock:
            track, words, energy = self._load(track_id)
            energy = min(ENERGY_MAX, max(ENERGY_MIN, energy + delta))
            self._write(track, self.store.vocabulary(), words, energy)
            self.store.set_tags(track_id, words, energy, confirmed=True)

    def confirm(self, track_id: int) -> None:
        """"Looks right": mark the track's words and energy as confirmed.

        The file is untouched, unless it is flagged out of date: then it is written first,
        and the track is confirmed only once that write succeeds.
        """
        with self._lock:
            track, words, energy = self._load(track_id)
            if track["file_stale"]:
                self._write(track, self.store.vocabulary(), words, energy)
            self.store.set_tags(track_id, words, energy, confirmed=True)
            self.store.set_flags(track_id, [])  # the owner has looked: nothing left to flag

    def rename(self, track_id: int, artist: str, title: str, version: str | None) -> None:
        """The owner's corrected name: written into the file's artist and title, the file
        renamed to match, the tool's own cover redrawn with it, and the name flags cleared.

        This is the owner's own edit, so it does replace the artist and title in the file.
        If the tags are written but the file cannot be renamed, the new name is kept and the
        file stays under its old file name.
        """
        with self._lock:
            track, words, energy = self._load(track_id)
            name = TrackName(_field(artist, NAME_EMPTY), _field(title, NAME_EMPTY),
                             (version or "").strip() or None)
            path = track["path"]
            if not path.is_file():
                raise Gone(FILE_GONE)
            generated = track["art_source"] == "generated"
            cover = None
            try:
                if generated and self._cover_is_ours(track):
                    moods = [w for w in self.store.vocabulary() if w in words]
                    cover = generate_cover(name, track["analysis"].energy_curve, moods, energy)
                write_name(path, name, artwork=cover, key=to_camelot(track["analysis"].key))
            except (OSError, MutagenError) as e:
                log.warning("%s: could not write the new name: %s", path.name, e)
                raise Conflict(FILE_LOCKED) from e
            try:
                path = rename_in_place(path, name)
            except OSError as e:
                log.warning("%s: the name is in the tags, but the file could not be renamed: %s",
                            path.name, e)
            self.store.rename_track(track_id, name, path)
            if cover is not None:
                self.store.set_art_source(track_id, "generated", hashlib.sha256(cover).hexdigest())
            self.store.set_flags(track_id, [f for f in track["flags"] if f not in NAME_FLAGS])

    def set_key(self, track_id: int, raw: str) -> None:
        """The owner's corrected key, given as a Camelot code (`8A`) or a key (`Am`). The
        key tag gets the Camelot code; the store keeps the musical key."""
        with self._lock:
            track, _, _ = self._load(track_id)
            code = to_camelot(raw)
            if code is None:
                raise Invalid(KEY_UNKNOWN)
            path = track["path"]
            if not path.is_file():
                raise Gone(FILE_GONE)
            try:
                write_key(path, code, track["name"])
            except (OSError, MutagenError) as e:
                log.warning("%s: could not write the key: %s", path.name, e)
                raise Conflict(FILE_LOCKED) from e
            self.store.set_key(track_id, from_camelot(code))
            # He has listened and set it: the key flags go, a second listener's doubt too,
            # and the second listener does not dispute it again (R114).
            self.store.set_checks(track_id, {**(track.get("checks") or {}), "key_relation": "set"},
                                  track["flags"])
            self.store.set_flags(track_id, [f for f in track["flags"]
                                            if f != FLAG_NO_KEY and not f.startswith(
                                                (WEAK_KEY_START, KEYS_DIFFER_START, KEY_SUGGESTED_START))])

    def move_cue(self, track_id: int, pad: int, seconds: float, was: float, name: str) -> None:
        """The owner's own placing of one cue: it moves to `seconds`, in the file and in the
        store, and is marked as placed by hand so choosing cues again never moves it back.

        This is the one way the tool changes a cue that exists, and only on the owner's say
        (R93). `was` and `name` say which cue the page was showing on that pad: if the cue
        there now is a different one (the background worker re-picked the track, or another
        browser moved it), nothing is written, because the move was not meant for that cue
        (R105). It also refuses when the cues in the file are no longer the ones the tool
        wrote: then they were changed in the DJ software, and those edits win.
        """
        with self._lock:
            track, _, _ = self._load(track_id)
            path = track["path"]
            if not path.is_file():
                raise Gone(FILE_GONE)
            saved = self._take_serato(track_id, path) if pad != START_PAD else self.store.get_cues(track_id)
            shown = next((c for c in saved if c.pad == pad), None)
            if shown is None:
                raise NotFound(NO_SUCH_CUE)
            # The page shows a name saved before R106 under its new word, so both sides
            # are compared that way; the time still says which cue is meant.
            if (standard_name(shown.name).removesuffix(UNSURE)
                    != standard_name(name).removesuffix(UNSURE)
                    or not math.isfinite(was) or abs(shown.seconds - was) > SAME_CUE_SECONDS):
                raise Conflict(CUE_NOT_AS_SHOWN)
            if not (math.isfinite(seconds) and 0 <= seconds < track["analysis"].duration):
                raise Invalid(CUE_OUTSIDE)
            # The first move notes where the tool's pick was: that pick is the one this cue
            # stands in for from now on.
            moved = [replace(c, seconds=round(seconds, 3), edited=True,
                             name=c.name.removesuffix(UNSURE),
                             origin=c.origin if c.origin is not None else c.seconds)
                     if c.pad == pad else c for c in saved]
            try:
                if pad == START_PAD:
                    # The start marker is no hot cue (R106): it goes into the file as a tag
                    # of the tool's own (R107) and the hot cues are not touched, whoever
                    # set them.
                    write_start(path, round(seconds, 3))
                else:
                    serato.write_cues(path, moved, replace=True)
            except CorrectionError:
                raise
            except (OSError, MutagenError, ValueError) as e:
                log.warning("%s: could not write the moved cue: %s", path.name, e)
                raise Conflict(FILE_LOCKED) from e
            try:
                self.store.save_cues(track_id, moved)
            except Exception:
                if pad == START_PAD:
                    # The record kept the old start: put the file's tag back beside it.
                    with contextlib.suppress(OSError, MutagenError, ValueError):
                        write_start(path, shown.seconds)
                raise
            unsure = [c.name[: -len(UNSURE)] for c in moved if c.name.endswith(UNSURE)]
            flags = [f for f in track["flags"] if not f.startswith(UNSURE_CUES_START)]
            if unsure:
                flags.append(FLAG_UNSURE_CUES.format(names=", ".join(unsure)))
            self.store.set_flags(track_id, flags)

    # -- saved loops (R108) -------------------------------------------------------------
    # Jason sets these by hand; the tool never picks one. What a track's file holds is the
    # truth: a loop made or changed in the DJ software shows here too, and is never written
    # over or removed. The record only says which of the file's loops the tool wrote.

    def loops(self, track_id: int, wait: float = -1) -> list[dict]:
        """The saved loops in the track's file, each marked as the tool's own or not. Read
        under the lock, so a read never has the file open while a save swaps it in.

        `wait` is how many seconds to wait for the lock (for ever by default). Opening a
        deck passes a short one: a long write elsewhere must not hold every deck up, so
        after that the read goes ahead without it."""
        held = self._lock.acquire(timeout=wait)
        try:
            track, _, _ = self._load(track_id)
            path = track["path"]
            if not path.is_file():
                return []
            try:
                in_file = serato.read_loops(path)
            except Exception as e:  # a read only: an unreadable frame just lists no loops
                log.warning("%s: could not read its loops: %s", path.name, e)
                return []
            record = self.store.get_loops(track_id)
            return [{"slot": l.slot, "start": round(l.start, 3), "end": round(l.end, 3),
                     "name": l.name, "mine": any(l.same_as(r) for r in record)}
                    for l in in_file]
        finally:
            if held:
                self._lock.release()

    def add_loop(self, track_id: int, start: float, end: float, bars: float | None) -> None:
        """Save a loop from `start` to `end` seconds into the first free slot of the file."""
        with self._lock:
            track, _, _ = self._load(track_id)
            path = track["path"]
            if not path.is_file():
                raise Gone(FILE_GONE)
            if not _bars_ok(bars):
                raise Invalid(LOOP_BARS_BAD)
            if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end
                    and end <= track["analysis"].duration + 0.05
                    and MIN_LOOP_SECONDS <= end - start <= MAX_LOOP_SECONDS):
                raise Invalid(LOOP_BAD)
            try:
                in_file = serato.read_loops(path)
                # A loop of the tool's that is gone from the file was removed in the DJ
                # software: the tool forgets it too, and its slot is free again.
                record = [r for r in self.store.get_loops(track_id)
                          if any(r.same_as(l) for l in in_file)]
                used = set(serato.loop_slots(path))
                slot = next((n for n in serato.LOOP_SLOTS if n not in used), None)
                if slot is None:
                    raise Conflict(LOOPS_FULL)
                loop = Loop(slot, round(start, 3), round(end, 3), loop_name(bars))
                if any(round(l.start * 1000) == round(loop.start * 1000)
                       and round(l.end * 1000) == round(loop.end * 1000) for l in in_file):
                    raise Conflict(LOOP_ALREADY)
            except CorrectionError:
                raise
            except (OSError, MutagenError) as e:
                log.warning("%s: could not read its loops: %s", path.name, e)
                raise Conflict(FILE_LOCKED) from e
            except ValueError as e:
                log.warning("%s: its Serato cue data cannot be rewritten: %s", path.name, e)
                raise Conflict(LOOP_REFUSED) from e
            # The record first, the file second. A record of a loop that never reached the
            # file is harmless and is dropped the next time loops are looked at; a loop in
            # the file with no record would be one the tool could never delete again.
            self.store.save_loops(track_id, record + [loop])
            try:
                serato.add_loop(path, loop)
            except Exception as e:
                with contextlib.suppress(Exception):
                    self.store.save_loops(track_id, record)
                log.warning("%s: could not write the loop: %s", path.name, e)
                if isinstance(e, (OSError, MutagenError)):
                    raise Conflict(FILE_LOCKED) from e
                if isinstance(e, ValueError):
                    raise Conflict(LOOP_REFUSED) from e
                raise

    def _check_loop(self, track: dict, start: float, end: float, bars: float | None) -> None:
        if not _bars_ok(bars):
            raise Invalid(LOOP_BARS_BAD)
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end
                and end <= track["analysis"].duration + 0.05
                and MIN_LOOP_SECONDS <= end - start <= MAX_LOOP_SECONDS):
            raise Invalid(LOOP_BAD)

    def move_loop(self, track_id: int, slot: int, was: float, start: float, end: float,
                  bars: float | None) -> None:
        """Move a loop the tool saved to `start`..`end`, keeping its slot. `was` is where the
        page showed it, so a tap on a stale row cannot move another loop."""
        with self._lock:
            track, _, _ = self._load(track_id)
            path = track["path"]
            if not path.is_file():
                raise Gone(FILE_GONE)
            self._check_loop(track, start, end, bars)
            record = self.store.get_loops(track_id)
            mine = next((r for r in record if r.slot == slot and math.isfinite(was)
                         and abs(r.start - was) <= SAME_CUE_SECONDS), None)
            if mine is None:
                raise NotFound(NO_SUCH_LOOP)
            moved = Loop(slot, round(start, 3), round(end, 3), loop_name(bars))
            others = [r for r in record if r is not mine]
            try:
                in_file = serato.read_loops(path)
            except (OSError, MutagenError) as e:
                raise Conflict(FILE_LOCKED) from e
            except ValueError as e:
                raise Conflict(LOOP_REFUSED) from e
            if any(l.slot != slot and round(l.start * 1000) == round(moved.start * 1000)
                   and round(l.end * 1000) == round(moved.end * 1000) for l in in_file):
                raise Conflict(LOOP_ALREADY)
            self.store.save_loops(track_id, others + [moved])  # the record first, as in add_loop
            try:
                done = serato.move_loop(path, mine, moved)
            except Exception as e:
                with contextlib.suppress(Exception):
                    self.store.save_loops(track_id, record)
                log.warning("%s: could not move the loop: %s", path.name, e)
                if isinstance(e, (OSError, MutagenError)):
                    raise Conflict(FILE_LOCKED) from e
                if isinstance(e, ValueError):
                    raise Conflict(LOOP_REFUSED) from e
                raise
            if not done:
                # The slot no longer holds his loop as saved: it was changed in the DJ
                # software. That stays; the tool forgets its own.
                self.store.save_loops(track_id, others)
                raise Conflict(LOOP_CHANGED_ELSEWHERE)

    def remove_loop(self, track_id: int, slot: int, start: float) -> None:
        """Delete a loop the tool saved. `start` is where the page showed it, so a tap on a
        stale row cannot delete another loop. A loop in that slot that is no longer the
        tool's (changed in the DJ software) stays in the file; the tool just forgets its
        own."""
        with self._lock:
            track, _, _ = self._load(track_id)
            path = track["path"]
            if not path.is_file():
                raise Gone(FILE_GONE)
            record = self.store.get_loops(track_id)
            mine = next((r for r in record if r.slot == slot and math.isfinite(start)
                         and abs(r.start - start) <= SAME_CUE_SECONDS), None)
            if mine is None:
                raise NotFound(NO_SUCH_LOOP)
            try:
                serato.remove_loop(path, mine)
            except (OSError, MutagenError) as e:
                log.warning("%s: could not remove the loop: %s", path.name, e)
                raise Conflict(FILE_LOCKED) from e
            except ValueError as e:
                log.warning("%s: its Serato cue data cannot be rewritten: %s", path.name, e)
                raise Conflict(LOOP_REFUSED) from e
            self.store.save_loops(track_id, [r for r in record if r is not mine])

    # -- editing cues by hand (R109) -----------------------------------------------------
    # Every one of these marks the cues it touches as his, so no later cue model moves,
    # renames or re-pads them, and writes the file and the store together under the lock.
    # Each refuses, writing nothing, when the file's cues are not the ones the tool saved
    # (changed in the DJ software) or the cue on that pad is not the one the page showed.

    def add_cue(self, track_id: int, pad: int, seconds: float, name: str) -> None:
        """A new cue of his on an empty pad, named from the set (numbered when needed)."""
        def change(track, saved):
            if not 1 <= pad <= MAX_CUES:
                raise Invalid(NO_SUCH_CUE)
            if any(c.pad == pad for c in saved):
                raise Conflict(PAD_TAKEN)
            base = self._hot_name(name)
            self._inside(track, seconds)
            new = Cue(pad, round(seconds, 3), next_name(base, [c.name for c in saved]),
                      color_of(base), True, ADDED)
            return saved + [new]
        self._edit(track_id, change)

    def rename_cue(self, track_id: int, pad: int, was: float, shown: str, to: str) -> None:
        """Give the cue on `pad` another name from the set. It is his from then on."""
        def change(track, saved):
            cue = self._shown(saved, pad, was, shown)
            base = self._hot_name(to)
            if _parts(standard_name(cue.name))[0] == base:
                return saved  # the name it has already
            name = next_name(base, [c.name for c in saved if c is not cue])
            mine = self._his(cue, name=name, by=None)  # named on the page: colored by name
            if base == CUE or not stands_in(cue):
                # Named Cue, it is a spot of his own and stands in for no pick: the pick it
                # was is remembered as deleted, so it does not come back beside it. One that
                # already stood in for nothing goes on standing in for nothing.
                if stands_in(cue):
                    gone.append(cue.origin if cue.origin is not None else cue.seconds)
                mine = replace(mine, origin=ADDED)
            return [mine if c is cue else c for c in saved]
        gone: list[float] = []
        self._edit(track_id, change, removed=gone)

    def delete_cue(self, track_id: int, pad: int, was: float, shown: str) -> None:
        """Take the cue on `pad` off. A pick of the tool's is remembered as deleted, so no
        later cue model puts it back; a cue he added is just gone."""
        gone: list[float] = []

        def change(track, saved):
            cue = self._shown(saved, pad, was, shown)
            if stands_in(cue):  # only a pick of the tool's could come back
                gone.append(cue.origin if cue.origin is not None else cue.seconds)
            return [c for c in saved if c is not cue]
        self._edit(track_id, change, removed=gone)

    def swap_cue(self, track_id: int, pad: int, was: float, shown: str, to: int) -> None:
        """Put the cue on `pad` on pad `to`. The cue there, if any, takes `pad`. Both are
        his from then on, so the pads stay as he arranged them."""
        def change(track, saved):
            cue = self._shown(saved, pad, was, shown)
            if not 1 <= to <= MAX_CUES:
                raise Invalid(NO_SUCH_CUE)
            if to == pad:
                return saved
            other = next((c for c in saved if c.pad == to), None)
            return [self._his(cue, pad=to) if c is cue else
                    self._his(other, pad=pad) if c is other else c for c in saved]
        self._edit(track_id, change)

    def set_cue_color(self, name: str, color: str) -> None:
        """The color for every cue of this name, on every track. The background worker
        recolors the files a few a second (R109)."""
        if name not in HOT_NAMES:
            raise Invalid(NOT_A_CUE_NAME)
        if color.upper() not in SERATO_COLORS:
            raise Invalid(NOT_A_COLOR)
        self.store.set_cue_color(name, color.upper())

    def _edit(self, track_id: int, change, removed: list[float] | None = None) -> None:
        with self._lock:
            track, _, _ = self._load(track_id)
            path = track["path"]
            if not path.is_file():
                raise Gone(FILE_GONE)
            saved = self._take_serato(track_id, path)
            new = paint(sorted(change(track, saved), key=lambda c: c.pad),
                        palette(self.store.cue_colors()))
            if new == saved:
                return
            try:
                serato.write_cues(path, new, replace=True)
            except CorrectionError:
                raise
            except (OSError, MutagenError, ValueError) as e:
                log.warning("%s: could not write the cues: %s", path.name, e)
                raise Conflict(FILE_LOCKED) from e
            self.store.save_cues(track_id, new, removed=removed or [])
            unsure = [c.name[: -len(UNSURE)] for c in new if c.name.endswith(UNSURE)]
            flags = [f for f in track["flags"] if not f.startswith(UNSURE_CUES_START)]
            if unsure:
                flags.append(FLAG_UNSURE_CUES.format(names=", ".join(unsure)))
            self.store.set_flags(track_id, flags)

    def _take_serato(self, track_id: int, path) -> list[Cue]:
        """The track's cues, after taking into the record any change made in Serato since
        (R113). Called under the lock. Raises Conflict when the file cannot be read."""
        saved = self.store.get_cues(track_id)
        try:
            in_file = serato.read_cues(path)
            if not in_file and serato.has_cues(path):
                # Its cues are only in Serato's older cue block, which is not read here.
                raise Conflict(CUES_CHANGED_ELSEWHERE)
            taken = adopt(saved, in_file, self.store.written_cues(track_id))
        except CorrectionError:
            raise
        except (OSError, MutagenError, ValueError) as e:
            log.warning("%s: could not read its cues: %s", path.name, e)
            raise Conflict(FILE_LOCKED) from e
        if taken is None or taken == STALE:
            return saved  # an older copy of the tool's own: the edit puts the current ones back
        cues, gone = taken
        self.store.save_cues(track_id, cues, removed=gone)
        return cues

    @staticmethod
    def _shown(saved: list[Cue], pad: int, was: float, shown: str) -> Cue:
        """The hot cue on `pad`, when it is the one the page showed there."""
        if pad == START_PAD:
            raise Invalid(START_STAYS)
        cue = next((c for c in saved if c.pad == pad), None)
        if cue is None:
            raise NotFound(NO_SUCH_CUE)
        if (standard_name(cue.name).removesuffix(UNSURE) != standard_name(shown).removesuffix(UNSURE)
                or not math.isfinite(was) or abs(cue.seconds - was) > SAME_CUE_SECONDS):
            raise Conflict(CUE_NOT_AS_SHOWN)
        return cue

    @staticmethod
    def _hot_name(name: str) -> str:
        base = _parts(standard_name(name.strip()))[0]
        if base not in HOT_NAMES:
            raise Invalid(NOT_A_CUE_NAME)
        return base

    @staticmethod
    def _inside(track: dict, seconds: float) -> None:
        if not (math.isfinite(seconds) and 0 <= seconds < track["analysis"].duration):
            raise Invalid(CUE_OUTSIDE)

    @staticmethod
    def _his(cue: Cue, **changes) -> Cue:
        """`cue` as his: marked placed by hand, its pick remembered, no "?"."""
        return replace(cue, edited=True, name=changes.pop("name", cue.name).removesuffix(UNSURE),
                       origin=cue.origin if cue.origin is not None else cue.seconds, **changes)

    def remove(self, track_id: int, folder) -> None:
        """Take a track out of the set: its file moves to `folder` (Needs attention) with a
        one-line reason beside it, and its record is dropped. Nothing is deleted; the
        untouched original stays in Originals."""
        with self._lock:
            track, _, _ = self._load(track_id)
            path = track["path"]
            if path.is_file():
                try:
                    dest = move_into(folder, path)
                    dest.with_name(dest.name + ".txt").write_text(REMOVED + "\n", encoding="utf-8")
                except OSError as e:
                    log.warning("%s: could not move it out of the set: %s", path.name, e)
                    raise Conflict(FILE_LOCKED) from e
            self.store.delete_track(track_id)

    # -- vocabulary ----------------------------------------------------------------

    def add_word(self, raw: str) -> None:
        with self._lock:
            word = normalize_word(raw)
            if word in self.store.vocabulary():
                raise Conflict(WORD_TAKEN.format(word=word))
            self.store.add_word(word)

    def rename_word(self, old: str, raw_new: str) -> list[dict]:
        """Rename `old` everywhere. Returns the tracks whose file could not be rewritten."""
        with self._lock:
            vocabulary = self._known(old)
            new = normalize_word(raw_new)
            if new in vocabulary:
                raise Conflict(WORD_TAKEN.format(word=new))
            renamed = [new if w == old else w for w in vocabulary]
            skipped = self._rewrite_files(old, renamed, lambda words: (words - {old}) | {new})
            self.store.rename_word(old, new)
            return skipped

    def remove_word(self, word: str) -> list[dict]:
        """Remove `word` from the vocabulary and every track. Returns the files skipped."""
        with self._lock:
            vocabulary = self._known(word)
            remaining = [w for w in vocabulary if w != word]
            skipped = self._rewrite_files(word, remaining, lambda words: words - {word})
            self.store.remove_word(word)
            return skipped

    # -- helpers -------------------------------------------------------------------

    def _load(self, track_id: int) -> tuple[dict, set[str], int]:
        try:
            track = self.store.get_track(track_id)
            words, energy, _ = self.store.get_tags(track_id)
        except KeyError:
            raise NotFound(NO_SUCH_TRACK) from None
        return track, words, energy

    def _known(self, word: str) -> list[str]:
        vocabulary = self.store.vocabulary()
        if word not in vocabulary:
            raise NotFound(NOT_A_WORD.format(word=word))
        return vocabulary

    def _rewrite_files(self, word: str, vocabulary: list[str],
                       change: Callable[[set[str]], set[str]]) -> list[dict]:
        skipped = []
        for track_id in self.store.tracks_with_word(word):
            track, words, energy = self._load(track_id)
            try:
                self._write(track, vocabulary, change(words), energy)
            except (Conflict, Gone) as e:
                self.store.set_file_stale(track_id, True)
                skipped.append({"id": track_id, "name": display_name(track["name"]),
                                "reason": e.message})
        return skipped

    def _write(self, track: dict, vocabulary: list[str], words: set[str], energy: int) -> None:
        """Write words (in vocabulary order) and energy into the file, redraw the tool's own
        cover, and clear the track's out-of-date flag. Gone if the file has moved, Conflict
        if it cannot be written.

        Only the genre, the energy comment and the tool's own cover are written: a name, bpm
        or key changed in the DJ software stays as it is. A cover is redrawn only while the
        file still holds exactly the cover the tool last drew; once the owner has changed the
        art, the track's art counts as the file's own and is never touched again. The store
        is changed only after the file write succeeds.
        """
        path = track["path"]
        if not path.is_file():
            raise Gone(FILE_GONE)
        moods = [w for w in vocabulary if w in words]
        generated = track["art_source"] == "generated"
        cover = None
        try:
            if generated and self._cover_is_ours(track):
                cover = generate_cover(track["name"], track["analysis"].energy_curve, moods,
                                       energy)
            write_moods(path, moods, energy, artwork=cover)
        except (OSError, MutagenError) as e:
            log.warning("%s: could not write the correction: %s", path.name, e)
            raise Conflict(FILE_LOCKED) from e
        if cover is not None:
            self.store.set_art_source(track["id"], "generated",
                                      hashlib.sha256(cover).hexdigest())
        elif generated:
            log.info("%s: the cover was changed outside trackprep; it is left as it is from now on",
                     path.name)
            self.store.set_art_source(track["id"], "file")
        if track["file_stale"]:
            self.store.set_file_stale(track["id"], False)

    def _cover_is_ours(self, track: dict) -> bool:
        """True when the file's only picture is the cover the tool last embedded.

        Compared by SHA-256 with the stored hash. A track stored before hashes were kept has
        none: its cover is "adopted" if it is byte-identical to the cover the tool would draw
        for the words and energy the store holds now (the ones last written to the file).
        """
        pictures = embedded_pictures(track["path"])
        if len(pictures) != 1:
            return False
        expected = track["cover_hash"]
        if expected is None:
            words, energy, _ = self.store.get_tags(track["id"])
            moods = [w for w in self.store.vocabulary() if w in words]
            drawn = generate_cover(track["name"], track["analysis"].energy_curve, moods, energy)
            expected = hashlib.sha256(drawn).hexdigest()
        return hashlib.sha256(pictures[0]).hexdigest() == expected


# The page shows a cue's time to the thousandth: a cue is "the one shown" within this.
SAME_CUE_SECONDS = 0.005


class Refitter:
    """Refit the shared mood model from the store's confirmed tracks, one fit at a time.

    A failed fit is logged and the model keeps what it had.
    """

    def __init__(self, store: Store, mood_model: MoodModel) -> None:
        self.store = store
        self.mood_model = mood_model
        self._lock = threading.Lock()

    def __call__(self) -> None:
        with self._lock:
            try:
                self.mood_model.fit(self.store.confirmed_examples(), self.store.vocabulary())
            except Exception:
                log.exception("Could not refit the mood model; keeping the previous one")


def _bars_ok(bars: float | None) -> bool:
    """A loop is set by a bar count (half a bar up to 64), or by In and Out (None)."""
    return bars is None or (math.isfinite(bars) and 0.5 <= bars <= MAX_LOOP_BARS)


def loop_name(bars: float | None) -> str:
    """What a saved loop is called in the DJ software: its length in bars, or Loop for one
    set by In and Out that is not a whole number of half bars."""
    if bars is None:
        return "Loop"
    if bars == 0.5:
        return "1/2 bar"
    if bars == int(bars):
        return "1 bar" if bars == 1 else f"{int(bars)} bars"
    return f"{bars:g} bars"
