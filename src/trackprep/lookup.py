"""Optional online title lookup: which recording is this mp3?

Fingerprints a file already on disk, asks AcoustID which MusicBrainz recording it is, then
asks MusicBrainz for that recording's artist, title and releases, and the Cover Art Archive
for a front cover. Only metadata and a cover image are fetched; never audio.

Strictly optional. `identify` never raises: no network, a timeout, a service error, an odd
answer, a missing fingerprint tool, a missing key or a weak match all give None, with one
log line saying why. A polite client: one request to each service per track, no retries,
and a user agent that names the tool.

`timeout` bounds the whole network part, wall clock. It runs in a daemon worker thread
that `identify` waits on for at most `timeout` seconds; inside, every request gets only the
time left before one shared deadline, and every body is read in small pieces with the
deadline and a size cap checked after each piece.
"""
from __future__ import annotations

import functools
import json
import logging
import threading
import time
from collections.abc import Callable
from importlib import metadata as importlib_metadata
from pathlib import Path

import acoustid
import requests

from trackprep.config import Settings
from trackprep.models import Metadata

log = logging.getLogger(__name__)

MIN_SCORE = 0.85
DEFAULT_TIMEOUT = 8.0  # seconds, for the whole network part of one lookup
MAX_ART_BYTES = 5 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024
READ_CHUNK = 8 * 1024
APP_NAME = "trackprep"
APP_URL = "https://github.com/jasonrobertfox/dj-track-prep"

ACOUSTID_URL = "https://api.acoustid.org/v2/lookup"
RECORDING_URL = \
    "https://musicbrainz.org/ws/2/recording/{id}?inc=artists+releases+release-groups&fmt=json"
COVER_URL = "https://coverartarchive.org/release-group/{id}/front-500"

try:
    APP_VERSION = importlib_metadata.version(APP_NAME)
except importlib_metadata.PackageNotFoundError:  # running from a source tree
    APP_VERSION = "0"
USER_AGENT = f"{APP_NAME}/{APP_VERSION} ( {APP_URL} )"
WORKER_NAME = "trackprep-lookup"

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_clock = time.monotonic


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
        # Local work, outside the network bound.
        duration, fingerprint = acoustid.fingerprint_file(str(path))
        return _bounded(functools.partial(_ask, key.strip(), fingerprint, duration, name),
                        timeout)
    except _GaveUp as e:
        log.info("%s: title lookup found nothing: %s", name, e)
    except Exception as e:
        log.info("%s: title lookup failed: %s: %s", name, type(e).__name__, e)
    return None


def _bounded(ask: Callable[[float], Metadata], timeout: float) -> Metadata:
    """Run the network part in a daemon thread; give up on it after `timeout` seconds."""
    deadline = _clock() + timeout
    outcome: dict[str, object] = {}

    def work() -> None:
        try:
            outcome["result"] = ask(deadline)
        except BaseException as e:  # handed to the caller, never printed by the thread
            outcome["error"] = e

    worker = threading.Thread(target=work, name=WORKER_NAME, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(f"no answer within {timeout:g} s")
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    return outcome["result"]  # type: ignore[return-value]


def _ask(key: str, fingerprint: bytes | str, duration: float, name: str,
         deadline: float) -> Metadata:
    """The network part: AcoustID, then MusicBrainz, then the cover."""
    if isinstance(fingerprint, bytes):
        fingerprint = fingerprint.decode("ascii")
    answer = _json(_fetch("POST", ACOUSTID_URL, deadline, MAX_JSON_BYTES, data={
        "client": key, "duration": str(int(duration)), "fingerprint": fingerprint,
        "meta": "recordingids", "format": "json"}))
    score, recording_id = _best_recording(answer)
    if score < MIN_SCORE:
        raise _GaveUp(f"best match scored {score:.2f}, below {MIN_SCORE}")

    recording = _json(_fetch("GET", RECORDING_URL.format(id=recording_id), deadline,
                             MAX_JSON_BYTES))
    if not isinstance(recording, dict):
        raise _GaveUp("MusicBrainz sent no recording")
    artist = _artist(recording.get("artist-credit"))
    title = recording.get("title")
    title = title.strip() if isinstance(title, str) else ""
    if not artist or not title:
        raise _GaveUp("MusicBrainz has no artist or no title for it")
    year, group_id = _earliest_release(recording.get("releases"))
    artwork = _cover(group_id, deadline, name) if group_id else None
    return Metadata(artist, title, year, artwork)


# -- HTTP ----------------------------------------------------------------------------------

def _send(method: str, url: str, *, timeout: float, allow_redirects: bool,
          data: dict | None = None) -> requests.Response:
    """One streamed request. The only place that talks to the network; tests replace it."""
    return requests.request(
        method, url, data=data, timeout=(timeout, timeout), stream=True,
        allow_redirects=allow_redirects,
        headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})


def _fetch(method: str, url: str, deadline: float, cap: int, *,
           allow_redirects: bool = False, data: dict | None = None) -> bytes:
    """The body of a 200 answer, read before `deadline` and no longer than `cap` bytes."""
    remaining = deadline - _clock()
    if remaining <= 0:
        raise TimeoutError(f"no time left to ask {url}")
    response = _send(method, url, timeout=remaining, allow_redirects=allow_redirects,
                     data=data)
    try:
        if response.status_code != 200:
            raise _GaveUp(f"{url} answered HTTP {response.status_code}")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = _read_some(response)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                raise _GaveUp(f"{url} answer is larger than {cap} bytes")
            if _clock() > deadline:
                raise TimeoutError(f"{url} answer was not complete in time")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        response.close()


def _read_some(response: requests.Response) -> bytes:
    """What one socket read brings, at most READ_CHUNK bytes; b"" at the end."""
    return response.raw.read1(READ_CHUNK)


def _json(body: bytes) -> object:
    return json.loads(body.decode("utf-8"))


# -- reading the answers -------------------------------------------------------------------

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
    names: list[tuple[str, str]] = []  # (credited name, join phrase after it)
    for item in credit:
        if not isinstance(item, dict):
            continue
        artist = item.get("artist")
        name = item.get("name") or (artist.get("name") if isinstance(artist, dict) else None)
        if not isinstance(name, str) or not name.strip():
            continue
        join = item.get("joinphrase")
        names.append((name.strip(), join if isinstance(join, str) else ""))
    parts: list[str] = []
    for i, (name, join) in enumerate(names):
        parts.append(name)
        if i < len(names) - 1:
            parts.append(join or ", ")
    return "".join(parts).strip()


def _earliest_release(releases: object) -> tuple[str | None, str | None]:
    """(year, release group id) of the earliest dated release.

    With no dated release: no year, and the first release's group.
    """
    if not isinstance(releases, list):
        return None, None
    usable = [r for r in releases if isinstance(r, dict)]
    dated = [r for r in usable if isinstance(r.get("date"), str)
             and len(r["date"]) >= 4 and r["date"][:4].isdigit()]
    if dated:
        first = min(dated, key=lambda r: r["date"])
        return first["date"][:4], _group_id(first)
    return None, (_group_id(usable[0]) if usable else None)


def _group_id(release: dict) -> str | None:
    group = release.get("release-group")
    gid = group.get("id") if isinstance(group, dict) else None
    return gid if isinstance(gid, str) and gid else None


def _cover(group_id: str, deadline: float, name: str) -> bytes | None:
    """The release group's front cover if it is a JPEG or PNG of at most 5 MB, else None."""
    try:
        # The Cover Art Archive redirects to where the image is stored; follow that one.
        data = _fetch("GET", COVER_URL.format(id=group_id), deadline, MAX_ART_BYTES,
                      allow_redirects=True)
    except Exception as e:
        log.debug("%s: no cover from the Cover Art Archive: %s: %s", name, type(e).__name__, e)
        return None
    if not (data.startswith(_JPEG_MAGIC) or data.startswith(_PNG_MAGIC)):
        log.debug("%s: cover dropped, it is not a JPEG or PNG", name)
        return None
    return data
