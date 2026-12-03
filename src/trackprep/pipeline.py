"""Take one mp3 from the intake folder to `Set Bucket`, or to `Needs attention` with a reason.

A zip is opened first: its music is put in the intake folder (see `unzip`) and the zip is
removed, so each track then comes through here on its own.

No file is lost on the way: the untouched original is copied to `Originals` first, all work
happens on a temporary copy, and the inbox file is removed only once the finished file is
filed and stored. Any failure moves the inbox file to `Needs attention` with a one-line
reason in `<filename>.txt` beside it; the traceback goes to the log, which
`configure_logging` points at `trackprep.log`.
"""
from __future__ import annotations

import hashlib
import logging
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

from trackprep.analysis import SURE_KEY_CORRELATION, analyze
from trackprep.artwork import choose_art
from trackprep.config import Settings
from trackprep.agreement import checked_cues, unsure_names
from trackprep.cues import MODEL_VERSION, START_PAD, paint, palette
from trackprep.structure import stems_folder
from trackprep.loudness import STEP_DB, level
from trackprep.models import Analysis, Cue, Leveling, Metadata, TrackName
from trackprep.flags import (
    FLAG_NO_NAME, FLAG_NAME_GUESSED, FLAG_NO_MOODS, FLAG_NO_KEY, FLAG_WEAK_KEY,
    FLAG_NO_TEMPO, FLAG_LONG, FLAG_SHORT, FLAG_NOT_LEVELED, FLAG_UNSURE_CUES,
)
from trackprep.moods import Embedder, MoodModel, baseline_from
from trackprep.progress import UNPACKING, Progress
from trackprep.serato import add_to_set_bucket_crate, write_cues
from trackprep.store import Store
from trackprep.structure import StructureModel
from trackprep.tags import (copy_into, move_into, place_in, read_basic_tags, read_start,
                            write_tags)
from trackprep.camelot import to_camelot
from trackprep.status import playlist_name
from trackprep.titles import UNKNOWN_ARTIST, UNKNOWN_TITLE, clean_name
from trackprep.unzip import UnzipRefused, unpack

log = logging.getLogger(__name__)

_DASH = re.compile(r"\s[-–—]\s")  # "Artist - Title"
LOG_FILE_NAME = "trackprep.log"
LOCK_ATTEMPTS = 3
LOCK_WAIT_SECONDS = 2

NOT_AN_MP3 = "Not an mp3 file"
NOT_AUDIO = "Could not read this file as audio"
IN_USE = "File is in use by another program"
ALREADY_PROCESSED = "Already processed as {name}"
FAILED = "Could not process this file: {what} failed"

LONG_TRACK_SECONDS = 15 * 60
SHORT_TRACK_SECONDS = 90


@dataclass
class ProcessResult:
    ok: bool
    track_id: int | None
    final_path: Path | None
    reason: str | None
    unpacked: list[Path] | None = None  # for a zip: the files it put in the intake folder


class _Park(Exception):
    """Stop processing and move the inbox file to `Needs attention` with this reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        structure: StructureModel,
        embedder: Embedder,
        mood_model: MoodModel,
        identify: Callable[[Path], Metadata | None] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.structure = structure
        self.embedder = embedder
        self.mood_model = mood_model
        self.identify = identify
        self.progress: Progress | None = None  # set by whoever wants to watch

    def process(self, inbox_file: Path) -> ProcessResult:
        """Take one file from the intake folder through every step, reporting progress."""
        inbox_file = Path(inbox_file)
        if self.progress is not None:
            self.progress.begin(inbox_file.name)
        result = None
        try:
            result = self._process(inbox_file)
            return result
        finally:
            if self.progress is not None:
                if result is None:
                    self.progress.finish(inbox_file.name, False, "stopped by an error")
                elif result.unpacked is not None:
                    self.progress.finish(inbox_file.name, True,
                                         f"unpacked {len(result.unpacked)} files")
                elif result.ok:
                    self.progress.finish(inbox_file.name, True, result.final_path.name)
                else:
                    self.progress.finish(inbox_file.name, False, result.reason or "not processed")

    def _at(self, step: str) -> str:
        """Report the step now starting, and hand its name back."""
        if self.progress is not None:
            self.progress.step(step)
        return step

    def _process(self, inbox_file: Path) -> ProcessResult:
        self.settings.ensure_folders()
        if inbox_file.suffix.lower() == ".zip":
            return self._unzip(inbox_file)
        if inbox_file.suffix.lower() != ".mp3":
            return self._park(inbox_file, NOT_AN_MP3)

        work: Path | None = None
        step = self._at("reading the file")
        try:
            file_hash = _sha256(inbox_file)
            done = self.store.find_by_hash(file_hash)
            if done is not None:
                raise _Park(ALREADY_PROCESSED.format(name=self.store.get_track(done)["path"].name))
            step = self._at("keeping the original")
            if not _already_kept(self.settings.originals / inbox_file.name, file_hash):
                copy_into(self.settings.originals, inbox_file)
            step = self._at("making a working copy")
            work = Path(tempfile.mkdtemp(prefix="trackprep-"))
            track = work / inbox_file.name
            shutil.copyfile(inbox_file, track)
            if not _decodes(track):
                raise _Park(NOT_AUDIO)

            step = self._at("name cleanup")
            meta = self._lookup(track)
            name, name_source = self._name(inbox_file.name, track, meta, file_hash)
            step = self._at("audio analysis")
            if hasattr(self.structure, "keep_stems_in"):  # the section model: keep its stems
                self.structure.keep_stems_in = stems_folder(self.settings, file_hash)
            analysis = analyze(track, self.structure)
            step = self._at("cue picking")
            cues = paint(_with_the_files_own_start(checked_cues(track, analysis, self.embedder),
                                                   read_start(track), analysis.duration),
                         palette(self.store.cue_colors()))
            step = self._at("mood tagging")
            vec = self.embedder.audio(track)
            prompts = self.store.prompts()
            words = self.mood_model.predict(
                vec, self.embedder, prompts, self.store.scale_groups(),
                baseline=baseline_from(self.store.all_embeddings() + [vec], self.embedder, prompts))
            moods = [w for w in self.store.vocabulary() if w in words]
            # Analysis and the embedding above hear the audio as it came in; everything
            # written from here on (cues, cover, tags) lands on the leveled audio.
            step = self._at("volume leveling")
            leveling = self._level(track, inbox_file, file_hash)
            step = self._at("cue writing")
            self._write_cues(track, cues)
            step = self._at("cover art")
            art, art_source = choose_art(track, meta.artwork if meta else None, name, analysis,
                                         moods, analysis.energy)
            step = self._at("tag writing")
            write_tags(track, name, moods, analysis.energy, analysis.bpm,
                       to_camelot(analysis.key),
                       year=meta.year if meta else None,
                       artwork=art if art_source != "file" else None,
                       gain_steps=leveling.steps if leveling and leveling.applied else None,
                       start=next((c.seconds for c in cues if c.pad == START_PAD), None))
            step = self._at("filing into Set Bucket")
            final = self._place(track, name)
            self._add_to_crate(final)
            step = self._at("saving the track record")
            cover_hash = hashlib.sha256(art).hexdigest() if art_source == "generated" else None
            track_id = self._save(file_hash, final, name, analysis, cues, vec, moods, art_source,
                                  cover_hash, leveling,
                                  _flags(name, name_source, analysis, leveling, moods)
                                  + cue_flags(cues))
        except _Park as e:
            return self._park(inbox_file, e.reason)
        except Exception:
            log.exception("%s: %s failed", inbox_file.name, step)
            return self._park(inbox_file, FAILED.format(what=step))
        finally:
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)

        try:
            inbox_file.unlink()
        except OSError as e:
            log.warning("%s: processed, but could not remove it from Inbox: %s", inbox_file.name, e)
        log.info("%s: filed as %s", inbox_file.name, final.name)
        return ProcessResult(True, track_id, final, None)

    # -- steps -------------------------------------------------------------------

    def _unzip(self, zip_file: Path) -> ProcessResult:
        """Put the zip's music in the intake folder and remove the zip. A zip that cannot be
        used is parked untouched."""
        self._at(UNPACKING)
        try:
            files = unpack(zip_file, self.settings.inbox)
        except UnzipRefused as e:
            return self._park(zip_file, e.reason)
        except Exception:
            log.exception("%s: unpacking the zip failed", zip_file.name)
            return self._park(zip_file, FAILED.format(what="unpacking the zip"))
        log.info("%s: unpacked %d files into the intake folder", zip_file.name, len(files))
        return ProcessResult(True, None, None, None, unpacked=files)

    def _lookup(self, track: Path) -> Metadata | None:
        """The lookup's answer, or None when there is no lookup, no match or an error."""
        if self.identify is None or not self.settings.lookup_enabled:
            return None
        try:
            return self.identify(track)
        except Exception as e:
            log.warning("%s: lookup failed, using tags and filename: %s", track.name, e)
            return None

    def _name(self, filename: str, track: Path, meta: Metadata | None,
              file_hash: str | None = None) -> tuple[TrackName, str]:
        """(the track's name, where it came from). The lookup result wins; then the playlist
        entry that belongs to this file; then the file's tags; then the filename."""
        tag_artist, tag_title = read_basic_tags(track)
        if meta and meta.artist and meta.artist.strip() and meta.title and meta.title.strip():
            return clean_name(filename, meta.artist, meta.title), "lookup"
        try:
            listed = playlist_name(self.store, filename, file_hash)
        except Exception:
            log.exception("%s: could not ask the playlist for a name", filename)
            listed = None
        if listed is not None:
            return listed, "playlist"
        artist = meta.artist if meta and meta.artist and meta.artist.strip() else tag_artist
        title = meta.title if meta and meta.title and meta.title.strip() else tag_title
        if title and _DASH.search(title):
            as_written = clean_name(title + ".mp3", None, None)
            if as_written.artist != UNKNOWN_ARTIST:
                # The title tag already reads "Artist - Title", so the artist tag is most
                # likely the uploader. Flagged as a guess for the owner to check.
                return as_written, "filename"
        source = "tags" if artist and title else "filename"
        return clean_name(filename, artist, title), source

    def _level(self, track: Path, inbox_file: Path, file_hash: str) -> Leveling | None:
        """Bring the working copy to the target loudness; None when leveling is switched off.

        Never fails the track: any problem is logged and the track carries on unleveled.
        `level` puts the original bytes back itself when its check fails; if it raised
        instead, the working copy is checked against the inbox file's hash and copied
        afresh from the inbox file if it changed.
        """
        if not self.settings.level_audio:
            return None
        try:
            result = level(track, self.settings.target_lufs,
                           protected_folders=self.settings.folders)
        except Exception as e:
            log.warning("%s: not leveled, leveling failed: %s", track.name, e)
            self._restore_working_copy(track, inbox_file, file_hash)
            return Leveling(None, 0, False, f"Leveling failed: {e}")
        if result.applied:
            log.info("%s: leveled by %+d steps (%+.1f dB), measured %.1f LUFS before",
                     track.name, result.steps, result.steps * STEP_DB, result.measured_lufs)
        elif result.note:
            log.info("%s: not leveled: %s", track.name, result.note)
        else:
            log.info("%s: not leveled, already within a step of %.1f LUFS (measured %.1f)",
                     track.name, self.settings.target_lufs, result.measured_lufs)
        return result

    def _restore_working_copy(self, track: Path, inbox_file: Path, file_hash: str) -> None:
        """Make sure the working copy holds the inbox file's bytes; raise if it cannot."""
        if _sha256(track) == file_hash:
            return
        log.warning("%s: leveling left the working copy changed; copying it again", track.name)
        shutil.copyfile(inbox_file, track)
        if _sha256(track) != file_hash:
            raise RuntimeError("the working copy could not be restored after leveling failed")

    def _write_cues(self, track: Path, cues: list[Cue]) -> None:
        """Write picked cues unless the file has its own, or holds Serato data we must not touch."""
        try:
            write_cues(track, cues)  # leaves a file with existing cues alone
        except Exception as e:
            log.warning("%s: left cues alone, the file's Serato data cannot be rewritten: %s",
                        track.name, e)

    def _add_to_crate(self, final: Path) -> None:
        """The file is finished and playable in Set Bucket, so a crate failure is only logged."""
        try:
            add_to_set_bucket_crate(final, self.settings)
        except Exception:
            log.exception("%s: filed, but could not add it to the Set Bucket crate", final.name)

    def _save(self, file_hash: str, final: Path, name: TrackName, analysis: Analysis,
              cues: list[Cue], vec: np.ndarray, moods: list[str], art_source: str,
              cover_hash: str | None, leveling: Leveling | None,
              flags: list[str] | None = None) -> int:
        """Store the track; on failure leave no record and take the file out of Set Bucket."""
        track_id = None
        try:
            track_id = self.store.add_track(file_hash, final, name, analysis)
            self.store.set_flags(track_id, flags or [])
            self.store.save_cues(track_id, cues)
            self.store.set_cue_version(track_id, MODEL_VERSION)
            self.store.save_embedding(track_id, vec)
            self.store.set_tags(track_id, set(moods), analysis.energy, confirmed=False)
            self.store.set_art_source(track_id, art_source, cover_hash)
            if leveling is not None:
                self.store.set_leveling(track_id, leveling)
            return track_id
        except BaseException:
            if track_id is not None:
                try:
                    self.store.delete_track(track_id)
                except Exception:
                    log.exception("%s: could not remove the partial track record", final.name)
            final.unlink(missing_ok=True)  # not processed: take it back out of Set Bucket
            raise

    def _place(self, track: Path, name: TrackName) -> Path:
        """`place_in(Set Bucket)`, retried while the destination is locked."""
        for attempt in range(1, LOCK_ATTEMPTS + 1):
            try:
                return place_in(self.settings.set_bucket, track, name)
            except PermissionError as e:
                log.warning("%s: Set Bucket locked (attempt %d of %d): %s",
                            track.name, attempt, LOCK_ATTEMPTS, e)
                if attempt < LOCK_ATTEMPTS:
                    time.sleep(LOCK_WAIT_SECONDS)
        raise _Park(IN_USE)

    def _park(self, inbox_file: Path, reason: str) -> ProcessResult:
        """Move the inbox file to `Needs attention` with `<name>.txt` holding the reason."""
        try:
            dest = move_into(self.settings.needs_attention, inbox_file)
            dest.with_name(dest.name + ".txt").write_text(reason + "\n", encoding="utf-8")
            log.info("%s: moved to Needs attention as %s: %s", inbox_file.name, dest.name, reason)
        except Exception:
            log.exception("%s: could not move to Needs attention (%s); left in Inbox",
                          inbox_file.name, reason)
        return ProcessResult(False, None, None, reason)


def _flags(name: TrackName, name_source: str, analysis: Analysis,
           leveling: Leveling | None, moods: list[str]) -> list[str]:
    """What the owner should look at on the review page, one plain sentence each."""
    flags = []
    if name.artist == UNKNOWN_ARTIST or name.title == UNKNOWN_TITLE:
        flags.append(FLAG_NO_NAME)
    elif name_source == "filename":
        flags.append(FLAG_NAME_GUESSED)
    if not moods:
        flags.append(FLAG_NO_MOODS)
    flags += key_flags(analysis)
    if analysis.bpm <= 0:
        flags.append(FLAG_NO_TEMPO)
    if analysis.duration > LONG_TRACK_SECONDS:
        flags.append(FLAG_LONG.format(minutes=round(analysis.duration / 60)))
    if analysis.duration < SHORT_TRACK_SECONDS:
        flags.append(FLAG_SHORT.format(seconds=round(analysis.duration)))
    if leveling is not None and not leveling.applied and leveling.note:
        flags.append(FLAG_NOT_LEVELED.format(note=leveling.note.rstrip(".")))
    return flags


def _with_the_files_own_start(cues: list[Cue], kept: float | None, duration: float) -> list[Cue]:
    """`cues`, with the start marker where the file's own TRACKPREP_START tag says, when it
    has one (R107). A track that was taken out and dropped in again, or moved to another
    computer, comes back with the start Jason gave it; it is marked as placed by hand, so
    no later cue model moves it."""
    if kept is None or not 0 <= kept < duration:
        return cues
    return [replace(c, seconds=kept, edited=True, origin=c.seconds)
            if c.pad == START_PAD and round(c.seconds, 3) != kept else c for c in cues]


def cue_flags(cues: list[Cue]) -> list[str]:
    """The flag a track earns when some of its cues are only the section model's word."""
    names = unsure_names(cues)
    return [FLAG_UNSURE_CUES.format(names=", ".join(names))] if names else []


def key_flags(analysis: Analysis) -> list[str]:
    """The flag a track's key earns, if any: none found, or found but a weak fit."""
    if analysis.key is None:
        return [FLAG_NO_KEY]
    if analysis.key_confidence is not None and analysis.key_confidence < SURE_KEY_CORRELATION:
        return [FLAG_WEAK_KEY.format(code=to_camelot(analysis.key))]
    return []


def _already_kept(kept: Path, file_hash: str) -> bool:
    """True when `Originals` already holds this exact file under this name, as it does when
    a track is processed a second time after being stopped part way."""
    try:
        return kept.is_file() and _sha256(kept) == file_hash
    except OSError:
        return False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _decodes(path: Path) -> bool:
    """True when libsndfile can open `path` as audio with at least one frame."""
    try:
        return sf.info(str(path)).frames > 0
    except Exception:
        return False


def configure_logging(settings: Settings) -> None:
    """Send the `trackprep` loggers, at INFO and above, to `trackprep.log` beside the database.

    Safe to call more than once: a file handler added by an earlier call is replaced.
    """
    path = Path(settings.db_path).parent / LOG_FILE_NAME
    logger = logging.getLogger("trackprep")
    for handler in list(logger.handlers):
        if getattr(handler, "_trackprep_log_file", False):
            logger.removeHandler(handler)
            handler.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler._trackprep_log_file = True
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
