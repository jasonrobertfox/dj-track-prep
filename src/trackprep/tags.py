"""Write a track's cleaned name, moods, energy, bpm, key and cover into its ID3 tags,
and move a finished file into a folder under its formatted name without overwriting.

`write_tags` is for the pipeline's working copy; `write_moods` is for a finished file and
writes only the mood words, energy and the tool's own cover.

Only the frames this module owns are written; every other frame (Serato GEOB data,
comments under other descriptions, and so on) is left as found.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from mutagen.id3 import (
    APIC, COMM, ID3, TBPM, TCON, TDRC, TIT2, TKEY, TPE1, ID3NoHeaderError, PictureType,
)

from trackprep.atomic import save_atomically
from trackprep.models import TrackName
from trackprep.titles import MAX_FILENAME_UNITS, cap_length, format_filename

_UTF8 = 3  # ID3 text encoding
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_SUFFIX = ".mp3"


def read_basic_tags(path: Path) -> tuple[str | None, str | None]:
    """(artist, title) from the file's ID3 tag; None for a missing or blank value."""
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return None, None
    return _first_text(tags, "TPE1"), _first_text(tags, "TIT2")


def write_tags(
    path: Path,
    name: TrackName,
    moods: list[str],
    energy: int,
    bpm: float,
    key: str | None,
    year: str | None = None,
    artwork: bytes | None = None,
) -> None:
    """Write the tool's frames and save as ID3v2.4, through `atomic.save_atomically`, so the
    file is either fully changed or left as it was.

    For the pipeline's own working copy: it sets artist and title too. `key`, `year` and
    `artwork` set to None leave whatever the file already has. An empty `moods` list removes
    the genre frame. Artwork bytes become the single front-cover picture.
    """
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    title = f"{name.title} ({name.version})" if name.version else name.title
    tags.setall("TPE1", [TPE1(encoding=_UTF8, text=[name.artist])])
    tags.setall("TIT2", [TIT2(encoding=_UTF8, text=[title])])
    _set_moods(tags, moods, energy, artwork)
    tags.setall("TBPM", [TBPM(encoding=_UTF8, text=[str(round(bpm))])])
    if key is not None:
        tags.setall("TKEY", [TKEY(encoding=_UTF8, text=[key])])
    if year is not None:
        tags.setall("TDRC", [TDRC(encoding=_UTF8, text=[year])])

    save_atomically(Path(path), lambda copy: tags.save(copy, v2_version=4))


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


def _set_moods(tags: ID3, moods: list[str], energy: int, artwork: bytes | None) -> None:
    """The frames both writers share: genre, energy comment and (if given) the cover."""
    if moods:
        tags.setall("TCON", [TCON(encoding=_UTF8, text=[", ".join(moods)])])
    else:
        tags.delall("TCON")
    tags.delall("COMM::eng")
    tags.add(COMM(encoding=_UTF8, lang="eng", desc="", text=[f"E{energy}"]))
    if artwork is not None:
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

    If that name is taken, ` (2)`, ` (3)`, ... goes before `.mp3`. An existing file is
    never overwritten: each candidate is claimed with an exclusive create, then filled
    by copying, so this works across filesystems (a Windows drive under WSL). The source
    is removed only after the copy succeeds; if it cannot be removed, the copy is deleted
    and the error raised, so the file is never in two places.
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
    program), the new copy is removed and the error re-raised: the file stays only at `src`."""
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
    A partial copy is never left behind.
    """
    folder.mkdir(parents=True, exist_ok=True)
    counter = 1
    while True:
        dest = folder / _candidate(base, counter, suffix)
        if dest.exists() and dest.resolve() == Path(src).resolve():
            return dest, False
        try:
            out = open(dest, "xb")
        except FileExistsError:
            counter += 1
            continue
        try:
            with out, open(src, "rb") as inp:
                shutil.copyfileobj(inp, out)
            shutil.copystat(src, dest)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return dest, True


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
