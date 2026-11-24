"""Write a track's cleaned name, moods, energy, bpm, key and cover into its ID3 tags,
and move a finished file into a folder under its formatted name without overwriting.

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

from trackprep.models import TrackName
from trackprep.titles import format_filename

_UTF8 = 3  # ID3 text encoding
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MAX_FILENAME_UNITS = 255  # NTFS limit, counted in UTF-16 code units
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
    """Write the tool's frames and save as ID3v2.4.

    `key`, `year` and `artwork` set to None leave whatever the file already has.
    An empty `moods` list removes the genre frame. Artwork bytes become the
    single front-cover picture.
    """
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    title = f"{name.title} ({name.version})" if name.version else name.title
    tags.setall("TPE1", [TPE1(encoding=_UTF8, text=[name.artist])])
    tags.setall("TIT2", [TIT2(encoding=_UTF8, text=[title])])
    if moods:
        tags.setall("TCON", [TCON(encoding=_UTF8, text=[", ".join(moods)])])
    else:
        tags.delall("TCON")
    tags.delall("COMM::eng")
    tags.add(COMM(encoding=_UTF8, lang="eng", desc="", text=[f"E{energy}"]))
    tags.setall("TBPM", [TBPM(encoding=_UTF8, text=[str(round(bpm))])])
    if key is not None:
        tags.setall("TKEY", [TKEY(encoding=_UTF8, text=[key])])
    if year is not None:
        tags.setall("TDRC", [TDRC(encoding=_UTF8, text=[year])])
    if artwork is not None:
        mime = "image/png" if artwork.startswith(_PNG_MAGIC) else "image/jpeg"
        tags.delall("APIC")
        tags.add(APIC(encoding=_UTF8, mime=mime, type=PictureType.COVER_FRONT,
                      desc="", data=artwork))

    tags.save(path, v2_version=4)


def place_in(folder: Path, src: Path, name: TrackName) -> Path:
    """Move `src` into `folder` as `Artist - Title (Version).mp3` and return the new path.

    If that name is taken, ` (2)`, ` (3)`, ... goes before `.mp3`. An existing file is
    never overwritten: each candidate is claimed with an exclusive create, then filled
    by copying, so this works across filesystems (a Windows drive under WSL). The source
    is removed only after the copy succeeds.
    """
    folder.mkdir(parents=True, exist_ok=True)
    base = format_filename(name)[: -len(_SUFFIX)]
    counter = 1
    while True:
        dest = folder / _candidate(base, counter)
        if dest.exists() and dest.resolve() == src.resolve():
            return dest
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
        os.unlink(src)
        return dest


def _candidate(base: str, counter: int) -> str:
    if counter == 1:
        return base + _SUFFIX
    tail = f" ({counter}){_SUFFIX}"
    limit = _MAX_FILENAME_UNITS - len(tail)
    while len(base.encode("utf-16-le")) // 2 > limit:
        base = base[:-1]
    return base.rstrip(". ") + tail


def _first_text(tags: ID3, frame_id: str) -> str | None:
    frame = tags.get(frame_id)
    if frame is None or not frame.text:
        return None
    value = str(frame.text[0]).strip()
    return value or None
