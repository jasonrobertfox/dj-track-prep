"""Turn messy filenames and tags into a clean artist, title and version.

Also formats the final `Artist - Title (Version).mp3` filename so it is legal on Windows.
"""
from __future__ import annotations

import re

from trackprep.models import TrackName

UNKNOWN_ARTIST = "Unknown Artist"
UNKNOWN_TITLE = "Unknown Title"

# Longest phrases first so "official music video" wins over "official".
_JUNK_PHRASES = sorted(
    [
        "official video", "official music video", "official audio", "official",
        "lyrics", "lyric video", "audio", "hq", "hd", "4k", "visualizer", "free download",
        "music video", "video",
    ],
    key=len,
    reverse=True,
)
_JUNK_ALT = "|".join(re.escape(p) for p in _JUNK_PHRASES)
_KBPS = r"\d+\s?kbps"
# "(192k)": the bit rate a converter site leaves in brackets (R117). Only a whole bracket.
_BRACKET_KBPS = re.compile(r"\d{2,3}\s?k", re.IGNORECASE)
# An uploader's name: a label or channel, not the artist (R117). "Spinnin' Records",
# "Bashtown Music", "Defected Records".
_UPLOADER = re.compile(r"\b(?:records|recordings|music|official|tv|channel)$", re.IGNORECASE)
# "Fatboy Slim 'Praise You'": the artist, then the title in quotes, as a label's channel
# names an upload.
_QUOTED_TITLE = re.compile(r"^(.+?)\s+['‘’\"“](.+?)['‘’\"”]\s*$")

_JUNK_WORDS = re.compile(rf"\b(?:{_JUNK_ALT}|{_KBPS})\b", re.IGNORECASE)
_BARE_KBPS = re.compile(rf"\b{_KBPS}\b", re.IGNORECASE)
# Bare junk only at the end of a field, so a real word such as "Audio" mid-title survives.
_TRAILING_JUNK = re.compile(rf"(?<=\S)[\s\-|]+(?:{_JUNK_ALT})\s*$", re.IGNORECASE)
_DOMAIN = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b", re.IGNORECASE)
_VERSION_END = re.compile(
    r"\b(?:remix|mix|edit|version|bootleg|rework|dub|vip|instrumental|flip)$", re.IGNORECASE
)
_BRACKETED = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]")
# Zero-padded "01 ", "03 - " and "07." are always track numbers.
_PADDED_TRACK_NO = re.compile(r"^\s*0\d{1,2}(?:\s*[-.)_]+\s*|\s+)")
# "3 - ", "12. ", "4) " are track numbers only if an "Artist - Title" separator follows,
# so "311 - Amber" keeps its artist and a bare "50 " is never stripped ("50 Cent").
_TRACK_NO = re.compile(r"^\s*\d{1,3}\s*[-.)_]+\s*")
_SEPARATOR = re.compile(r"\s+[-\u2013\u2014]\s+")
# No "." here: trailing dots belong to names like "R.E.M."; format_filename trims them for Windows.
_EDGE_PUNCT = " -\u2013\u2014|_,;"
# All-caps words that stay upper when an all-lower/all-upper source is title-cased.
_KEEP_UPPER = {"vip": "VIP"}

_WINDOWS_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_FILENAME_UNITS = 255  # NTFS limit, counted in UTF-16 code units


def clean_name(filename: str, artist_tag: str | None, title_tag: str | None) -> TrackName:
    """Clean a track name. Non-blank tags win over what the filename says."""
    file_artist, file_title, file_version = _fix_case(*_parse(_strip_extension(filename)))

    artist = _clean_field(artist_tag) if _present(artist_tag) else ""
    version = None
    if _present(title_tag):
        title, version = _extract_version(title_tag)
        title = _clean_field(title)
    else:
        title = ""

    artist = artist or file_artist
    title = title or file_title
    version = version or file_version
    artist, title = _without_uploader(artist, title)
    return TrackName(artist or UNKNOWN_ARTIST, title or UNKNOWN_TITLE, version)


def _without_uploader(artist: str, title: str) -> tuple[str, str]:
    """Undo what an uploader adds to a name (R117). "Song - Spinnin' Records" or "Song -
    The Artist" loses the tail; "Defected Records" as the artist of "Fatboy Slim 'Praise
    You'" (or "Fatboy Slim - Praise You") gives way to the artist in the title."""
    if artist and _UPLOADER.search(artist):
        quoted = _QUOTED_TITLE.match(title)
        parts = _SEPARATOR.split(title, maxsplit=1)
        if quoted:
            return _clean_field(quoted.group(1)), _clean_field(quoted.group(2))
        if len(parts) == 2:
            return _clean_field(parts[0]), _clean_field(parts[1])
    parts = _SEPARATOR.split(title)
    if len(parts) > 1:
        tail = parts[-1].strip()
        if tail.casefold() == artist.casefold() or _UPLOADER.search(tail):
            title = _clean_field(title[: title.rfind(parts[-1])].rstrip(_EDGE_PUNCT))
    return artist, title


def format_filename(name: TrackName) -> str:
    """`Artist - Title (Version).mp3`, with characters Windows forbids removed."""
    artist = _sanitize(name.artist) or UNKNOWN_ARTIST
    title = _sanitize(name.title) or UNKNOWN_TITLE
    version = _sanitize(name.version or "")
    stem = f"{artist} - {title}" + (f" ({version})" if version else "")
    stem = cap_length(stem, MAX_FILENAME_UNITS - len(".mp3"))
    return f"{stem}.mp3"


# --- parsing -------------------------------------------------------------------

def _present(value: str | None) -> bool:
    return value is not None and value.strip() != ""


def _strip_extension(filename: str) -> str:
    return filename[:-4] if filename.lower().endswith(".mp3") else filename


def _parse(stem: str) -> tuple[str, str, str | None]:
    """Split a filename stem into (artist, title, version); empty strings when missing."""
    stem = _collapse(stem.replace("_", " "))
    stem = _strip_track_number(stem)
    stem, version = _extract_version(stem)
    parts = _SEPARATOR.split(stem, maxsplit=1)
    if len(parts) == 2:
        return _clean_field(parts[0]), _clean_field(parts[1]), version
    return "", _clean_field(stem), version


def _strip_track_number(stem: str) -> str:
    padded = _PADDED_TRACK_NO.sub("", stem, count=1)
    if padded != stem:
        return padded
    rest = _TRACK_NO.sub("", stem, count=1)
    return rest if rest != stem and _SEPARATOR.search(rest) else stem


def _extract_version(text: str) -> tuple[str, str | None]:
    """Drop junk brackets and pull out the first version bracket. Returns (rest, version)."""
    version: str | None = None

    def handle(match: re.Match[str]) -> str:
        nonlocal version
        inner = _collapse(match.group(1) if match.group(1) is not None else match.group(2))
        if _is_junk(inner, square=match.group(2) is not None):
            return " "
        if _VERSION_END.search(inner):
            if version is None:
                version = inner
            return " "
        return match.group(0)

    return _collapse(_BRACKETED.sub(handle, text)), version


def _is_junk(inner: str, square: bool) -> bool:
    if square and _DOMAIN.search(inner):
        return True
    if _BRACKET_KBPS.fullmatch(inner.strip()):
        return True
    return _JUNK_WORDS.sub("", inner).strip(_EDGE_PUNCT + ".") == ""


def _clean_field(text: str) -> str:
    text = _collapse(_BARE_KBPS.sub(" ", text))
    while True:
        stripped = _TRAILING_JUNK.sub("", text)
        if stripped == text:
            break
        text = stripped
    return text.strip(_EDGE_PUNCT)


def _collapse(text: str) -> str:
    return " ".join(text.split())


# --- casing --------------------------------------------------------------------

def _fix_case(artist: str, title: str, version: str | None) -> tuple[str, str, str | None]:
    """Title-case filename fields only when, together, they are all lower or all upper case.

    Only fields parsed from the filename come through here; tag values are kept as written.
    """
    source = " ".join(p for p in (artist, title, version) if p)
    if not (source.islower() or source.isupper()):
        return artist, title, version
    return _title_case(artist), _title_case(title), _title_case(version) if version else None


def _title_case(text: str) -> str:
    # Upper-case the first letter of each word, lower the rest; keeps "Don't" intact.
    return " ".join(_title_word(w) for w in text.split(" "))


def _title_word(word: str) -> str:
    lower = word.lower()
    if lower in _KEEP_UPPER:
        return _KEEP_UPPER[lower]
    return re.sub(r"[^\W\d_]", lambda m: m.group(0).upper(), lower, count=1)


# --- filename safety -----------------------------------------------------------

def _sanitize(text: str) -> str:
    text = _WINDOWS_ILLEGAL.sub(lambda m: " " if m.group(0) in "\t\n\r" else "", text)
    return _collapse(text).rstrip(". ")


def cap_length(stem: str, max_units: int) -> str:
    while len(stem.encode("utf-16-le")) // 2 > max_units:
        stem = stem[:-1]
    return stem.rstrip(". ")
