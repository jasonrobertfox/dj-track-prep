"""Take one mp3 from `Inbox` to `Set Bucket`, or to `Needs attention` with a reason.

No file is lost on the way: the untouched original is copied to `Originals` first, all work
happens on a temporary copy, and the inbox file is removed only once the finished file is
filed and stored. Any failure moves the inbox file to `Needs attention` with a one-line
reason in `<filename>.txt` beside it; the traceback goes to `trackprep.log`.
"""
from __future__ import annotations

import hashlib
import logging
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import soundfile as sf

from trackprep.analysis import analyze
from trackprep.artwork import choose_art
from trackprep.config import Settings
from trackprep.cues import pick_cues
from trackprep.models import Cue, Metadata, TrackName
from trackprep.moods import Embedder, MoodModel
from trackprep.serato import add_to_set_bucket_crate, write_cues
from trackprep.store import Store
from trackprep.structure import StructureModel
from trackprep.tags import copy_into, move_into, place_in, read_basic_tags, write_tags
from trackprep.titles import clean_name

log = logging.getLogger(__name__)

LOG_FILE_NAME = "trackprep.log"
LOCK_ATTEMPTS = 3
LOCK_WAIT_SECONDS = 2

NOT_AN_MP3 = "Not an mp3 file"
NOT_AUDIO = "Could not read this file as audio"
IN_USE = "File is in use by another program"
ALREADY_PROCESSED = "Already processed as {name}"
FAILED = "Could not process this file: {what} failed"


@dataclass
class ProcessResult:
    ok: bool
    track_id: int | None
    final_path: Path | None
    reason: str | None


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
        _log_to_file(Path(settings.db_path).parent / LOG_FILE_NAME)

    def process(self, inbox_file: Path) -> ProcessResult:
        inbox_file = Path(inbox_file)
        self.settings.ensure_folders()
        if inbox_file.suffix.lower() != ".mp3":
            return self._park(inbox_file, NOT_AN_MP3)

        work: Path | None = None
        step = "reading the file"
        try:
            file_hash = _sha256(inbox_file)
            done = self.store.find_by_hash(file_hash)
            if done is not None:
                raise _Park(ALREADY_PROCESSED.format(name=self.store.get_track(done)["path"].name))
            step = "keeping the original"
            copy_into(self.settings.originals, inbox_file)
            step = "making a working copy"
            work = Path(tempfile.mkdtemp(prefix="trackprep-"))
            track = work / inbox_file.name
            shutil.copyfile(inbox_file, track)
            if not _decodes(track):
                raise _Park(NOT_AUDIO)

            step = "name cleanup"
            meta = self._lookup(track)
            name = self._name(inbox_file.name, track, meta)
            step = "audio analysis"
            analysis = analyze(track, self.structure)
            step = "cue picking"
            cues = pick_cues(analysis)
            self._write_cues(track, cues)
            step = "mood tagging"
            vec = self.embedder.audio(track)
            words = self.mood_model.predict(vec, self.embedder, self.settings.mood_prompts)
            moods = [w for w in self.store.vocabulary() if w in words]
            step = "cover art"
            art, art_source = choose_art(track, meta.artwork if meta else None, name, analysis,
                                         moods, analysis.energy)
            step = "tag writing"
            write_tags(track, name, moods, analysis.energy, analysis.bpm, analysis.key,
                       year=meta.year if meta else None,
                       artwork=art if art_source != "file" else None)
            step = "filing into Set Bucket"
            final = self._place(track, name)
            try:
                add_to_set_bucket_crate(final, self.settings)
                step = "saving the track record"
                track_id = self.store.add_track(file_hash, final, name, analysis)
                self.store.save_cues(track_id, cues)
                self.store.save_embedding(track_id, vec)
                self.store.set_tags(track_id, set(moods), analysis.energy, confirmed=False)
                self.store.set_art_source(track_id, art_source)
            except BaseException:
                final.unlink(missing_ok=True)  # not processed: take it back out of Set Bucket
                raise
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

    def _lookup(self, track: Path) -> Metadata | None:
        """The lookup's answer, or None when there is no lookup, no match or an error."""
        if self.identify is None or not self.settings.lookup_enabled:
            return None
        try:
            return self.identify(track)
        except Exception as e:
            log.warning("%s: lookup failed, using tags and filename: %s", track.name, e)
            return None

    def _name(self, filename: str, track: Path, meta: Metadata | None) -> TrackName:
        """Lookup result wins over the file's tags, tags win over the filename."""
        tag_artist, tag_title = read_basic_tags(track)
        artist = meta.artist if meta and meta.artist and meta.artist.strip() else tag_artist
        title = meta.title if meta and meta.title and meta.title.strip() else tag_title
        return clean_name(filename, artist, title)

    def _write_cues(self, track: Path, cues: list[Cue]) -> None:
        """Write picked cues unless the file has its own, or holds Serato data we must not touch."""
        try:
            write_cues(track, cues)  # leaves a file with existing cues alone
        except Exception as e:
            log.warning("%s: left cues alone, the file's Serato data cannot be rewritten: %s",
                        track.name, e)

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


def _log_to_file(path: Path) -> None:
    """Send the `trackprep` loggers to `path`, replacing a file this module set up before."""
    logger = logging.getLogger("trackprep")
    for handler in list(logger.handlers):
        if getattr(handler, "_trackprep_pipeline", False):
            logger.removeHandler(handler)
            handler.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler._trackprep_pipeline = True
    logger.addHandler(handler)
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)
