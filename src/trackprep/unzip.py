"""Open a zip dropped in the intake folder: its music lands in the intake folder, then the
zip is removed.

Nothing is lost on the way. Every kept entry is first written to a hidden temp file in the
intake folder (the watcher ignores those) and checked against the zip's own record; only when
all of them are written does each take its real name, and only then is the zip deleted. A zip
that cannot be opened, is password-protected or holds no music is refused with a reason and
left exactly as it was, for the pipeline to park in `Needs attention`.

What is kept: audio files and nested zips. A cover image in the zip is written into each mp3
from it that carries no picture of its own, so it is kept inside the tracks. Everything else
(text, pdf, folder clutter) goes with the zip.

Extracted files use only the entry's file name, never its folder path, so an entry named
`../../x.mp3` lands in the intake folder as `x.mp3`. A name already taken gets ` (2)`,
` (3)`, ... and nothing is ever overwritten.
"""
from __future__ import annotations

import hashlib
import logging
import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath

from mutagen.id3 import APIC, ID3, ID3NoHeaderError, PictureType

from trackprep.atomic import fsync_dir, fsync_file, make_temp
from trackprep.tags import _candidate, _claim

log = logging.getLogger(__name__)

AUDIO_SUFFIXES = (".mp3", ".wav", ".flac", ".aiff", ".aif", ".m4a", ".aac", ".ogg", ".wma")
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
JUNK_NAMES = (".ds_store", "thumbs.db", "desktop.ini")
COVER_STEMS = ("cover", "folder", "front", "artwork", "album")
MAX_COVER_BYTES = 20 * 1024 * 1024
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

BAD_ZIP = "Could not open this zip file"
PASSWORD_ZIP = "This zip file is password-protected"
NO_MUSIC = "No music in this zip file"

_ENCRYPTED = 0x1
_UNSAFE_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')


class UnzipRefused(Exception):
    """The zip was left untouched. `reason` is one line for the owner."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def unpack(zip_path: Path, inbox: Path) -> list[Path]:
    """Extract the music in `zip_path` into `inbox`, delete the zip, return the new files.

    Raises UnzipRefused (zip untouched, nothing left in `inbox`) when the zip is damaged,
    password-protected or holds no music. Any other failure while writing also leaves the
    zip in place and removes what was written so far.
    """
    zip_path, inbox = Path(zip_path), Path(inbox)
    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, zipfile.LargeZipFile) as e:
        raise UnzipRefused(BAD_ZIP) from e
    with archive:
        entries = [i for i in archive.infolist() if not i.is_dir() and not _is_junk(i.filename)]
        if any(i.flag_bits & _ENCRYPTED for i in entries):
            raise UnzipRefused(PASSWORD_ZIP)
        kept = [i for i in entries if _suffix(i.filename) in AUDIO_SUFFIXES + (".zip",)]
        if not kept:
            raise UnzipRefused(NO_MUSIC)
        cover = _read_cover(archive, [i for i in entries if _suffix(i.filename) in IMAGE_SUFFIXES])

        written: list[tuple[Path, str]] = []  # (hidden temp file, the name it should take)
        try:
            for info in kept:
                tmp = make_temp(inbox)
                written.append((tmp, _safe_name(info.filename)))
                _extract(archive, info, tmp)
                if cover is not None and _suffix(info.filename) == ".mp3":
                    _give_cover(archive, info, tmp, cover)
                fsync_file(tmp)
        except (zipfile.BadZipFile, EOFError, NotImplementedError, RuntimeError) as e:
            _discard(written)
            raise UnzipRefused(BAD_ZIP) from e
        except BaseException:
            _discard(written)
            raise

    placed: list[Path] = []
    try:
        for tmp, name in written:
            placed.append(_take_name(tmp, inbox, name))
    finally:
        _discard(written)  # whatever has not taken its real name; a no-op when all have
    fsync_dir(inbox)
    try:
        zip_path.unlink()
    except OSError as e:
        log.warning("%s: unpacked, but could not remove the zip: %s", zip_path.name, e)
    return placed


def audio_entries(zip_path: Path) -> list[tuple[str, str]]:
    """(file name it would get, its name inside the zip) for each audio entry, without
    opening any of them. Empty when the zip cannot be read."""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            return [(_safe_name(i.filename), i.filename) for i in archive.infolist()
                    if not i.is_dir() and not _is_junk(i.filename)
                    and _suffix(i.filename) in AUDIO_SUFFIXES]
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return []


def audio_names(zip_path: Path) -> list[str]:
    """The file names the audio entries in a zip would get."""
    return [name for name, _ in audio_entries(zip_path)]


def entry_sha256(zip_path: Path, arcname: str) -> str:
    """The SHA-256 of one entry's contents: what the file's hash will be once unpacked."""
    digest = hashlib.sha256()
    with zipfile.ZipFile(zip_path) as archive, archive.open(arcname) as src:
        for block in iter(lambda: src.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _extract(archive: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path) -> None:
    """Write one entry to `dest`. zipfile checks the entry's CRC as the last byte is read."""
    with archive.open(info) as src, open(dest, "wb") as out:
        shutil.copyfileobj(src, out)
    if dest.stat().st_size != info.file_size:
        raise zipfile.BadZipFile(f"{info.filename}: wrote {dest.stat().st_size} bytes, "
                                 f"the zip says {info.file_size}")


def _give_cover(archive: zipfile.ZipFile, info: zipfile.ZipInfo, tmp: Path, cover: bytes) -> None:
    """Embed `cover` in the freshly extracted mp3 at `tmp` when it has no picture. If that
    fails the entry is extracted again, so the file is exactly what the zip held."""
    try:
        try:
            tags = ID3(tmp)
        except ID3NoHeaderError:
            tags = ID3()
        if tags.getall("APIC"):
            return
        mime = "image/png" if cover.startswith(_PNG_MAGIC) else "image/jpeg"
        tags.add(APIC(encoding=3, mime=mime, type=PictureType.COVER_FRONT, desc="", data=cover))
        tags.save(tmp)
    except Exception as e:
        log.warning("%s: could not add the zip's cover image: %s", info.filename, e)
        _extract(archive, info, tmp)


def _read_cover(archive: zipfile.ZipFile, images: list[zipfile.ZipInfo]) -> bytes | None:
    """The zip's cover image: one named like a cover, else the only image. None when there
    is no image, several with no clear cover, or it cannot be read."""
    named = [i for i in images if PurePosixPath(_posix(i.filename)).stem.lower() in COVER_STEMS]
    if named:
        pick = named[0]
    elif len(images) == 1:
        pick = images[0]
    else:
        return None
    if pick.file_size == 0 or pick.file_size > MAX_COVER_BYTES:
        return None
    try:
        return archive.read(pick)
    except Exception as e:
        log.warning("%s: could not read the cover image: %s", pick.filename, e)
        return None


def _take_name(tmp: Path, inbox: Path, name: str) -> Path:
    """Give the finished temp file its real name in `inbox`, numbered if the name is taken."""
    stem, suffix = Path(name).stem, Path(name).suffix
    counter = 1
    while True:
        dest = inbox / _candidate(stem, counter, suffix)
        try:
            _claim(tmp, dest)
        except FileExistsError:
            counter += 1
            continue
        tmp.unlink(missing_ok=True)  # a hard-link claim leaves the temp name behind
        return dest


def _discard(written: list[tuple[Path, str]]) -> None:
    for tmp, _ in written:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as e:
            log.warning("could not remove the temp file %s: %s", tmp.name, e)


def _posix(name: str) -> str:
    return name.replace("\\", "/")


def _suffix(name: str) -> str:
    return PurePosixPath(_posix(name)).suffix.lower()


def _is_junk(name: str) -> bool:
    path = PurePosixPath(_posix(name))
    base = path.name
    return ("__MACOSX" in path.parts or base.startswith("._") or base.lower() in JUNK_NAMES
            or not base)


def _safe_name(name: str) -> str:
    """The entry's own file name, made safe for a Windows folder and visible to the watcher
    (no leading dot)."""
    base = _UNSAFE_CHARS.sub("_", PurePosixPath(_posix(name)).name).strip().lstrip(".")
    base = base.rstrip(". ")
    if not Path(base).stem:
        base = "track" + Path(base).suffix
    return base
