"""Write a track's cleaned name, moods, energy, bpm, key and cover into its ID3 tags,
and move a finished file into a folder under its formatted name without overwriting.

`write_tags` is for the pipeline's working copy; `write_moods` is for a finished file and
writes only the mood words, energy and the tool's own cover.

Only the frames this module owns are written; every other frame (Serato GEOB data,
comments under other descriptions, and so on) is left as found.
"""
from __future__ import annotations

import logging
import math
import os
import re
import shutil
from pathlib import Path

from mutagen.id3 import (
    APIC, COMM, ID3, TBPM, TCON, TDRC, TIT2, TKEY, TPE1, TXXX, ID3NoHeaderError, PictureType,
)

from trackprep.atomic import fsync_dir, fsync_file, make_temp, save_atomically
from trackprep.models import TrackName
from trackprep.titles import MAX_FILENAME_UNITS, cap_length, format_filename

_UTF8 = 3  # ID3 text encoding
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_SUFFIX = ".mp3"
# TXXX frame holding the total volume-leveling shift from the original audio, in 1.5 dB steps.
GAIN_STEPS_DESC = "TRACKPREP_GAIN_STEPS"

# TXXX frame holding the start marker, in seconds from the top of the file, as "12.345"
# (R107). The start is not a hot cue, so Serato has nowhere to keep it; this keeps it with
# the file, for a rekordbox export later or to put it back on a pad.
START_DESC = "TRACKPREP_START"

# ReplayGain frames another player may apply on top of the level in the audio itself.
_RG_GAINS = ("REPLAYGAIN_TRACK_GAIN", "REPLAYGAIN_ALBUM_GAIN")
_RG_PEAKS = ("REPLAYGAIN_TRACK_PEAK", "REPLAYGAIN_ALBUM_PEAK")
_LEADING_NUMBER = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+))(.*)$", re.DOTALL)
_STEP_DB = 1.5  # one global_gain step, as in loudness.STEP_DB

log = logging.getLogger(__name__)


# The key at the end of the title tag (R117): "Song (Remix) - 8A". Serato hides the key
# column in places, so the key shows wherever the title does. It was at the front (R113),
# which made sorting by title sort by key; at the end, titles sort by name. Only the title
# tag carries it; the file name and the record do not.
_KEY_IN_FRONT = re.compile(r"^(1[0-2]|[1-9])[AB] - ")  # where R113 put it
_KEY_AT_END = re.compile(r" - (1[0-2]|[1-9])[AB]$")
_CAMELOT = re.compile(r"(1[0-2]|[1-9])[AB]")


def title_text(name: TrackName, key: str | None = None) -> str:
    """The title tag for `name`: "Title (Version)", with the Camelot `key` at the end when
    there is one: "Title (Version) - 8A"."""
    title = f"{name.title} ({name.version})" if name.version else name.title
    return f"{title} - {key}" if key and _CAMELOT.fullmatch(key) else title


def without_key(title: str | None) -> str | None:
    """A title tag without the key the tool put at its end, or at its front (R113)."""
    if not title:
        return title
    return _KEY_AT_END.sub("", _KEY_IN_FRONT.sub("", title, count=1), count=1)


def read_basic_tags(path: Path) -> tuple[str | None, str | None]:
    """(artist, title) from the file's ID3 tag, the title without the key the tool added; None for
    a missing or blank value."""
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return None, None
    return _first_text(tags, "TPE1"), without_key(_first_text(tags, "TIT2"))


def read_title(path: Path) -> str | None:
    """The title tag as the file holds it."""
    try:
        return _first_text(ID3(path), "TIT2")
    except ID3NoHeaderError:
        return None


def write_title(path: Path, title: str) -> None:
    """Write only the title tag, through `atomic.save_atomically`."""
    tags, version = _load_keeping_version(path)
    tags.setall("TIT2", [TIT2(encoding=_UTF8, text=[title])])
    save_atomically(Path(path), lambda copy: tags.save(copy, v2_version=version))


def write_tags(
    path: Path,
    name: TrackName,
    moods: list[str],
    energy: int,
    bpm: float,
    key: str | None,
    year: str | None = None,
    artwork: bytes | None = None,
    gain_steps: int | None = None,
    start: float | None = None,
) -> None:
    """Write the tool's frames and save as ID3v2.4, through `atomic.save_atomically`, so the
    file is either fully changed or left as it was.

    For the pipeline's own working copy: it sets artist and title too. `key`, `year` and
    `artwork` set to None, and a `bpm` of 0 or less, leave whatever the file already has.
    An empty `moods` list removes the genre frame. Artwork bytes become the single
    front-cover picture. A nonzero `gain_steps` (the volume-leveling shift just applied) is
    added to the total in the TXXX:TRACKPREP_GAIN_STEPS frame, and any ReplayGain values in
    the file are corrected for it; None or 0 leaves both alone. `start` is the start
    marker in seconds, kept in TXXX:TRACKPREP_START; None leaves the frame alone.
    """
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    title = title_text(name, key)
    tags.setall("TPE1", [TPE1(encoding=_UTF8, text=[name.artist])])
    tags.setall("TIT2", [TIT2(encoding=_UTF8, text=[title])])
    _set_moods(tags, moods, energy, artwork)
    if bpm > 0:  # 0 means no tempo was found: leave whatever the file has
        tags.setall("TBPM", [TBPM(encoding=_UTF8, text=[str(round(bpm))])])
    if key is not None:
        tags.setall("TKEY", [TKEY(encoding=_UTF8, text=[key])])
    if year is not None:
        tags.setall("TDRC", [TDRC(encoding=_UTF8, text=[year])])
    if gain_steps:
        total = _recorded_gain_steps(tags) + gain_steps
        tags.setall(f"TXXX:{GAIN_STEPS_DESC}",
                    [TXXX(encoding=_UTF8, desc=GAIN_STEPS_DESC, text=[str(total)])])
        _correct_replaygain(tags, gain_steps, Path(path).name)
    if start is not None:
        set_start(tags, start)

    save_atomically(Path(path), lambda copy: tags.save(copy, v2_version=4))


def _recorded_gain_steps(tags: ID3) -> int:
    """The total shift the file already records, or 0 when it records none readable."""
    frame = tags.get(f"TXXX:{GAIN_STEPS_DESC}")
    try:
        return int(str(frame.text[0]).strip())
    except (AttributeError, IndexError, ValueError):
        return 0


def _correct_replaygain(tags: ID3, gain_steps: int, name: str) -> None:
    """Correct the file's ReplayGain TXXX frames for audio shifted by `gain_steps`, as the
    standard lossless-gain tools do, so a player that applies them does not correct twice.

    A gain (`REPLAYGAIN_TRACK_GAIN`, `REPLAYGAIN_ALBUM_GAIN`) loses the dB added; a peak
    (`REPLAYGAIN_TRACK_PEAK`, `REPLAYGAIN_ALBUM_PEAK`) is scaled by the same amount.
    Descriptions match whatever their case. A gain is written with a sign and two decimals,
    a peak with six, each keeping any text after its number (such as " dB"). A value whose
    leading number cannot be read is left exactly as it was, with one log line.

    The LAME header in the first audio frame also holds ReplayGain and peak fields, guarded
    by its own CRC. Those are left alone, as the standard tools leave them: players read the
    tag frames, and rewriting that header would mean recomputing its CRC.
    """
    shift_db = gain_steps * _STEP_DB
    for frame in tags.getall("TXXX"):
        kind = frame.desc.upper()
        if kind not in _RG_GAINS and kind not in _RG_PEAKS:
            continue
        match = _LEADING_NUMBER.match(str(frame.text[0])) if frame.text else None
        if match is None:
            log.warning("%s: left %s alone, its value %r is not a number", name, frame.desc,
                        str(frame.text[0]) if frame.text else "")
            continue
        value, rest = float(match.group(1)), match.group(2)
        if kind in _RG_GAINS:
            new = round(value - shift_db, 2) + 0.0  # + 0.0 turns -0.0 into 0.0
            frame.text = [f"{new:+.2f}{rest}"] + list(frame.text[1:])
        else:
            frame.text = [f"{value * 10 ** (shift_db / 20):.6f}{rest}"] + list(frame.text[1:])


def write_moods(path: Path, moods: list[str], energy: int, artwork: bytes | None = None) -> None:
    """Write only what the review page owns: the genre (mood words), the energy comment and,
    when `artwork` is given, the front cover.

    Artist, title, year, bpm, key and every other frame are left exactly as found, so an edit
    made in Serato or another tagger survives. The file keeps its own ID3 version (2.3 or 2.4).
    Saved through `atomic.save_atomically`, like `write_tags`.
    """
    tags, version = _load_keeping_version(Path(path))
    _set_moods(tags, moods, energy, artwork)
    save_atomically(Path(path), lambda copy: tags.save(copy, v2_version=version))


def write_cover(path: Path, artwork: bytes) -> None:
    """Make `artwork` the file's front cover and touch nothing else, through
    `atomic.save_atomically`. The caller decides whether the cover there may be replaced."""
    tags, version = _load_keeping_version(Path(path))
    _set_cover(tags, artwork)
    save_atomically(Path(path), lambda copy: tags.save(copy, v2_version=version))


def write_name(path: Path, name: TrackName, artwork: bytes | None = None,
               key: str | None = None) -> None:
    """Write only the artist and title (and, when `artwork` is given, the front cover),
    through `atomic.save_atomically`. For a name the owner corrected on the review page.
    The title gets the Camelot `key` at its end when there is one (R117)."""
    tags, version = _load_keeping_version(path)
    title = title_text(name, key)
    tags.setall("TPE1", [TPE1(encoding=_UTF8, text=[name.artist])])
    tags.setall("TIT2", [TIT2(encoding=_UTF8, text=[title])])
    if artwork is not None:
        _set_cover(tags, artwork)
    save_atomically(Path(path), lambda copy: tags.save(copy, v2_version=version))


def write_key(path: Path, key: str, name: TrackName | None = None) -> None:
    """Write the key tag, through `atomic.save_atomically`. With the track's `name`, the
    title tag gets the new key at its end too, but only when it holds the tool's own title
    (with any key, or none): a title changed in the DJ software is left as it is (R113)."""
    tags, version = _load_keeping_version(path)
    tags.setall("TKEY", [TKEY(encoding=_UTF8, text=[key])])
    if name is not None:
        now = _first_text(tags, "TIT2")
        if now is not None and without_key(now) == title_text(name):
            tags.setall("TIT2", [TIT2(encoding=_UTF8, text=[title_text(name, key)])])
    save_atomically(Path(path), lambda copy: tags.save(copy, v2_version=version))


def set_start(tags: ID3, seconds: float) -> None:
    """Put the start marker into `tags` (not saved here)."""
    if not (math.isfinite(seconds) and seconds >= 0):
        raise ValueError(f"the start marker cannot be at {seconds!r} seconds")
    tags.setall(f"TXXX:{START_DESC}",
                [TXXX(encoding=_UTF8, desc=START_DESC, text=[f"{seconds:.3f}"])])


def start_in(tags: ID3 | None) -> float | None:
    """The start marker held in `tags`, or None when there is none or it cannot be read."""
    frame = tags.get(f"TXXX:{START_DESC}") if tags is not None else None
    try:
        seconds = float(str(frame.text[0])) if frame is not None and frame.text else None
    except ValueError:
        return None
    return seconds if seconds is not None and math.isfinite(seconds) and seconds >= 0 else None


def read_start(path: Path) -> float | None:
    """The start marker saved in the file, in seconds, or None."""
    try:
        return start_in(ID3(path))
    except ID3NoHeaderError:
        return None


def write_start(path: Path, seconds: float) -> bool:
    """Save the start marker into the file, through `atomic.save_atomically`. Only that
    frame changes. False, with nothing written, when the file already holds this value."""
    tags, version = _load_keeping_version(path)
    if start_in(tags) == round(seconds, 3):
        return False
    set_start(tags, seconds)
    save_atomically(Path(path), lambda copy: tags.save(copy, v2_version=version))
    return True


def rename_in_place(path: Path, name: TrackName) -> Path:
    """Give the file at `path` the name `Artist - Title (Version).mp3` in its own folder and
    return where it is now. A name already taken gets ` (2)`, ` (3)`, ...; nothing is ever
    overwritten. A file already named right is left alone."""
    path = Path(path)
    base = format_filename(name)[: -len(_SUFFIX)]
    counter = 1
    while True:
        dest = path.with_name(_candidate(base, counter, _SUFFIX))
        if dest.name == path.name:
            return path
        if dest.name.lower() == path.name.lower():  # only the letter case differs
            os.rename(path, dest)
            return dest
        try:
            _claim(path, dest)
        except FileExistsError:
            counter += 1
            continue
        path.unlink(missing_ok=True)  # a hard-link claim leaves the old name behind
        fsync_dir(dest.parent)
        return dest


def _set_moods(tags: ID3, moods: list[str], energy: int, artwork: bytes | None) -> None:
    """The frames both writers share: genre, energy comment and (if given) the cover."""
    if moods:
        tags.setall("TCON", [TCON(encoding=_UTF8, text=[", ".join(moods)])])
    else:
        tags.delall("TCON")
    # Every comment with an empty description is "the" comment to some program, whatever its
    # language (other taggers often write XXX), so all of them go and the energy is the only
    # one left. Comments with a description of their own are kept.
    for key in [k for k, frame in tags.items() if frame.FrameID == "COMM" and frame.desc == ""]:
        del tags[key]
    tags.add(COMM(encoding=_UTF8, lang="eng", desc="", text=[f"E{energy}"]))
    if artwork is not None:
        _set_cover(tags, artwork)


def _set_cover(tags: ID3, artwork: bytes) -> None:
    """Make `artwork` the file's single front-cover picture."""
    mime = "image/png" if artwork.startswith(_PNG_MAGIC) else "image/jpeg"
    tags.delall("APIC")
    tags.add(APIC(encoding=_UTF8, mime=mime, type=PictureType.COVER_FRONT,
                  desc="", data=artwork))


def _load_keeping_version(path: Path) -> tuple[ID3, int]:
    """The file's tag and the version to save it at: 3 for an ID3v2.3 tag, else 4.

    A v2.3 tag is loaded untranslated, as serato.py does, so saving it back at v2.3 writes
    every other frame unchanged. Anything else (no tag, v2.4, or the rare v2.2, which mutagen
    cannot write) is saved as v2.4.
    """
    try:
        tags = ID3(path, translate=False)
    except ID3NoHeaderError:
        return ID3(), 4
    if tags.version[:2] == (2, 3):
        return tags, 3
    if tags.version[:2] != (2, 4):
        tags = ID3(path)  # translated up to v2.4 frames
    return tags, 4


def place_in(folder: Path, src: Path, name: TrackName) -> Path:
    """Move `src` into `folder` as `Artist - Title (Version).mp3` and return the new path.

    If that name is taken, ` (2)`, ` (3)`, ... goes before `.mp3`. An existing file is never
    overwritten. The track is first copied to a hidden temp file in `folder` and flushed to
    disk; only then is the final name claimed, with a call that fails if the name exists. So
    DJ software watching `folder` never sees a half-copied track under its real name, and a
    copy cut off part way leaves nothing but a hidden temp file. Copying (not renaming) the
    source works across filesystems (a Windows drive under WSL). The source is removed only
    after the new file is on disk; if it cannot be removed, the new file is deleted and the
    error raised, so the file is never in two places.
    """
    base = format_filename(name)[: -len(_SUFFIX)]
    return _move_unique(folder, src, base, _SUFFIX)


def copy_into(folder: Path, src: Path) -> Path:
    """Copy `src` into `folder` under its own name, with the same never-overwrite rule as
    `place_in` (` (2)`, ` (3)`, ... before the extension). The source is left in place."""
    src = Path(src)
    return _copy_unique(folder, src, src.stem, src.suffix)[0]


def move_into(folder: Path, src: Path) -> Path:
    """Like `copy_into`, then remove the source, with the same undo rule as `place_in`."""
    src = Path(src)
    return _move_unique(folder, src, src.stem, src.suffix)


def _move_unique(folder: Path, src: Path, base: str, suffix: str) -> Path:
    """`_copy_unique`, then remove `src`. If `src` cannot be removed (held open by another
    program), the new copy is removed and the error re-raised: the file stays only at `src`.

    `_copy_unique` has flushed the new file and its folder to disk before this removes the
    source: for a file parked in `Needs attention` with no `Originals` copy, it is the only one.
    """
    dest, copied = _copy_unique(folder, src, base, suffix)
    if copied:
        try:
            os.unlink(src)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
    return dest


def _copy_unique(folder: Path, src: Path, base: str, suffix: str) -> tuple[Path, bool]:
    """Copy `src` to the first free `base[ (n)]suffix` in `folder` and return (path, True).

    A candidate that is `src` itself is returned as (path, False) with nothing copied.
    The copy goes to a hidden temp file first and is flushed before it takes a real name;
    the new name and its folder are flushed before returning. No partial copy and no temp
    file is ever left behind.
    """
    folder.mkdir(parents=True, exist_ok=True)
    tmp = make_temp(folder)
    claimed = False
    try:
        with open(src, "rb") as inp, open(tmp, "wb") as out:
            shutil.copyfileobj(inp, out)
        shutil.copystat(src, tmp)
        fsync_file(tmp)
        counter = 1
        while True:
            dest = folder / _candidate(base, counter, suffix)
            if dest.exists() and dest.resolve() == Path(src).resolve():
                return dest, False
            try:
                _claim(tmp, dest)
            except FileExistsError:
                counter += 1
                continue
            claimed = True
            break
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as e:
            if not claimed:
                raise
            # The file is already filed under its real name; failing now would make a retry
            # file it a second time. The hidden temp name is left for the owner to delete.
            log.warning("%s: filed, but could not remove the temp file %s: %s",
                        dest.name, tmp.name, e)
    fsync_dir(folder)
    return dest, True


def _claim(tmp: Path, dest: Path) -> None:
    """Give the finished temp file the name `dest`; FileExistsError if `dest` exists.

    A hard link fails atomically when the name is taken, so two writers can never both get
    it. Where hard links are not supported (a Windows drive mounted in WSL can refuse them),
    the name is claimed with an exclusive create of an empty placeholder, which the temp
    file then replaces at once. Only the caller's own placeholder is ever replaced. The temp
    file's name is left for the caller to remove.
    """
    try:
        os.link(tmp, dest)
        return
    except FileExistsError:
        raise
    except OSError:
        pass  # no hard links on this filesystem
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    os.close(fd)
    try:
        os.replace(tmp, dest)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def _candidate(base: str, counter: int, suffix: str) -> str:
    if counter == 1:
        return base + suffix
    tail = f" ({counter}){suffix}"
    return cap_length(base, MAX_FILENAME_UNITS - len(tail)) + tail


def _first_text(tags: ID3, frame_id: str) -> str | None:
    frame = tags.get(frame_id)
    if frame is None or not frame.text:
        return None
    value = str(frame.text[0]).strip()
    return value or None
