"""Optional online title lookup: which recording is this mp3?

Fingerprints a file already on disk, asks AcoustID which MusicBrainz recording it is, then
asks MusicBrainz for that recording's artist, title and releases, and the Cover Art Archive
for a front cover. Only metadata and a cover image are fetched; never audio.

Strictly optional. `identify` never raises: no network, a timeout, a service error, an odd
answer, a missing fingerprint tool, a missing key or a weak match all give None, with one
log line saying why. A polite client: one request to each service per track, no retries.

musicbrainzngs has no timeout and retries failed requests up to eight times. While it runs
for us, its one internal reader (`_safe_read`) is swapped for one that makes a single
attempt with our timeout and stops reading a body past 5 MB.
"""
from __future__ import annotations

import functools
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib import metadata as importlib_metadata
from pathlib import Path

import acoustid
import musicbrainzngs
from musicbrainzngs import musicbrainz as _mb

from trackprep.config import Settings
from trackprep.models import Metadata

log = logging.getLogger(__name__)

MIN_SCORE = 0.85
DEFAULT_TIMEOUT = 8.0  # seconds, for each network call
MAX_ART_BYTES = 5 * 1024 * 1024
MAX_RESPONSE_BYTES = MAX_ART_BYTES  # no MusicBrainz or cover answer we use is bigger
READ_CHUNK = 64 * 1024
COVER_SIZE = "500"  # the Cover Art Archive's 500 px front image
APP_NAME = "trackprep"
APP_URL = "https://github.com/jasonrobertfox/dj-track-prep"

try:
    APP_VERSION = importlib_metadata.version(APP_NAME)
except importlib_metadata.PackageNotFoundError:  # running from a source tree
    APP_VERSION = "0"

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_clock = time.monotonic
_musicbrainz_lock = threading.Lock()


class _GaveUp(Exception):
    """The lookup found nothing usable. The message is the reason, for the log."""


def make_identify(settings: Settings) -> Callable[[Path], Metadata | None] | None:
    """The lookup bound to the configured key, or None when it is off or there is no key."""
    key = settings.acoustid_key
    if not settings.lookup_enabled or not isinstance(key, str) or not key.strip():
        return None
    return functools.partial(identify, key=key.strip())


def identify(path: Path, timeout: float = DEFAULT_TIMEOUT, *,
             key: str | None = None) -> Metadata | None:
    """Artist, title, year and cover of the recording this file is, or None. Never raises."""
    name = getattr(path, "name", str(path))
    if not isinstance(key, str) or not key.strip():
        log.debug("%s: no title lookup, there is no AcoustID key", name)
        return None
    try:
        return _identify(Path(path), timeout, key.strip(), name)
    except _GaveUp as e:
        log.info("%s: title lookup found nothing: %s", name, e)
    except Exception as e:
        log.info("%s: title lookup failed: %s: %s", name, type(e).__name__, e)
    return None


def _identify(path: Path, timeout: float, key: str, name: str) -> Metadata:
    duration, fingerprint = acoustid.fingerprint_file(str(path))
    response = acoustid.lookup(key, fingerprint, duration, meta="recordingids", timeout=timeout)
    score, recording_id = _best_recording(response)
    if score < MIN_SCORE:
        raise _GaveUp(f"best match scored {score:.2f}, below {MIN_SCORE}")

    with _musicbrainz(timeout):
        answer = musicbrainzngs.get_recording_by_id(recording_id,
                                                    includes=["artists", "releases"])
        recording = answer.get("recording") if isinstance(answer, dict) else None
        if not isinstance(recording, dict):
            raise _GaveUp("MusicBrainz sent no recording")
        artist = _artist(recording.get("artist-credit"))
        title = recording.get("title")
        title = title.strip() if isinstance(title, str) else ""
        if not artist or not title:
            raise _GaveUp("MusicBrainz has no artist or no title for it")
        year, release_id = _earliest_release(recording.get("release-list"))
        artwork = _cover(release_id, name) if release_id else None
    return Metadata(artist, title, year, artwork)


def _best_recording(response: object) -> tuple[float, str]:
    """(score, recording id) of the best-scoring recording in an AcoustID answer."""
    if not isinstance(response, dict):
        raise _GaveUp("AcoustID sent something that is not a JSON object")
    if response.get("status") != "ok":
        error = response.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        raise _GaveUp(f"AcoustID answered {message or response.get('status')!r}")
    best: tuple[float, str] | None = None
    for result in response.get("results") or []:
        if not isinstance(result, dict):
            continue
        score = result.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            continue
        for recording in result.get("recordings") or []:
            rid = recording.get("id") if isinstance(recording, dict) else None
            if isinstance(rid, str) and rid and (best is None or score > best[0]):
                best = (float(score), rid)
    if best is None:
        raise _GaveUp("no recording matches the fingerprint")
    return best


def _artist(credit: object) -> str:
    """Credited artists joined by MusicBrainz's join phrases, or `, ` where it gives none."""
    if not isinstance(credit, list):
        return ""
    parts: list[str] = []
    after_name = False
    for item in credit:
        if isinstance(item, str):
            parts.append(item)
            after_name = False
        elif isinstance(item, dict):
            artist = item.get("artist")
            name = item.get("name") or (artist.get("name") if isinstance(artist, dict) else None)
            if not isinstance(name, str) or not name.strip():
                continue
            if after_name:
                parts.append(", ")
            parts.append(name.strip())
            after_name = True
    return "".join(parts).strip()


def _earliest_release(releases: object) -> tuple[str | None, str | None]:
    """(year, release id) of the earliest dated release; undated: (None, first release id)."""
    if not isinstance(releases, list):
        return None, None
    ids = [r for r in releases if isinstance(r, dict) and isinstance(r.get("id"), str)]
    dated = [r for r in ids
             if isinstance(r.get("date"), str) and r["date"][:4].isdigit() and len(r["date"]) >= 4]
    if dated:
        first = min(dated, key=lambda r: r["date"])
        return first["date"][:4], first["id"]
    return None, (ids[0]["id"] if ids else None)


def _cover(release_id: str, name: str) -> bytes | None:
    """The release's front cover if it is a JPEG or PNG of at most 5 MB, else None."""
    try:
        data = musicbrainzngs.get_image_front(release_id, size=COVER_SIZE)
    except Exception as e:
        log.debug("%s: no cover from the Cover Art Archive: %s: %s", name, type(e).__name__, e)
        return None
    if not isinstance(data, bytes) or len(data) > MAX_ART_BYTES:
        log.debug("%s: cover dropped, not bytes or larger than 5 MB", name)
        return None
    if not (data.startswith(_JPEG_MAGIC) or data.startswith(_PNG_MAGIC)):
        log.debug("%s: cover dropped, it is not a JPEG or PNG", name)
        return None
    return data


@contextmanager
def _musicbrainz(timeout: float) -> Iterator[None]:
    """musicbrainzngs with our user agent, one attempt per request and our timeout."""
    with _musicbrainz_lock:
        musicbrainzngs.set_useragent(APP_NAME, APP_VERSION, APP_URL)
        original = _mb._safe_read
        _mb._safe_read = functools.partial(_read_once, timeout=timeout)
        try:
            yield
        finally:
            _mb._safe_read = original


def _read_once(opener, req, body=None, *args, timeout: float, **kwargs) -> bytes:
    """Stand-in for musicbrainzngs' reader: one attempt, bounded in time and size."""
    deadline = _clock() + timeout
    with opener.open(req, body, timeout) as response:
        chunks: list[bytes] = []
        total = 0
        while True:
            if _clock() > deadline:
                raise TimeoutError(f"answer took longer than {timeout:g} s")
            chunk = response.read(READ_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise _GaveUp("answer is larger than 5 MB")
            chunks.append(chunk)
    return b"".join(chunks)
