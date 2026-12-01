"""Read the track list of a public YouTube Music playlist: names only, never audio.

The list is asked for the way the YouTube Music web page asks for it, so it is the same list
the owner sees there. No key and no sign-in are needed for a public playlist. (The regular
YouTube page and the official YouTube Data API show a different list for the same playlist:
they hide some music-only entries and the page appends recommended songs.) This is not an
official interface, so it can stop working when YouTube changes it; a failed read raises
PlaylistError and the last list saved in the store stays as it was.

This module only ever reads titles, artists, lengths and video ids. The tool's hard rule
stands: nothing here downloads, converts or fetches audio.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterator
from urllib.parse import parse_qs, urlsplit

import requests

BROWSE_URL = "https://music.youtube.com/youtubei/v1/browse?prettyPrint=false"
CLIENT = {"clientName": "WEB_REMIX", "clientVersion": "1.20241127.01.00", "hl": "en"}
HEADERS = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0",
           "Origin": "https://music.youtube.com"}
TIMEOUT_SECONDS = 30
MAX_PAGES = 100  # 100 tracks a page

SONG_URL = "https://music.youtube.com/watch?v={video_id}"
SEARCH_URL = "https://music.youtube.com/search?q={query}"

Post = Callable[[dict], dict]


class PlaylistError(Exception):
    """The playlist could not be read. The message is one sentence for the owner."""


@dataclass(frozen=True)
class Entry:
    video_id: str | None  # None when YouTube Music lists the entry but cannot play it
    title: str
    artist: str
    duration: str  # as shown, e.g. "4:36"; may be empty
    thumbnail: str | None = None  # the small picture the playlist shows beside the entry

    @property
    def key(self) -> str:
        """What identifies this entry from one reading of the playlist to the next."""
        return self.video_id or f"title:{self.title}|{self.artist}"


def playlist_id(text: str) -> str:
    """The playlist id from a link (`...playlist?list=PL...`) or from the id itself."""
    text = text.strip()
    if "://" in text or text.startswith(("music.youtube.com", "www.youtube.com", "youtube.com")):
        query = parse_qs(urlsplit(text if "://" in text else "https://" + text).query)
        ids = query.get("list")
        if not ids or not ids[0]:
            raise PlaylistError("The playlist link has no list= part.")
        return ids[0]
    if not text or any(c.isspace() for c in text):
        raise PlaylistError("The playlist setting is not a link or a playlist id.")
    return text


def fetch(playlist: str, post: Post | None = None) -> list[Entry]:
    """Every entry of the playlist, in the playlist's own order.

    `post(body) -> dict` sends one request; the default talks to YouTube Music. Raises
    PlaylistError when the playlist cannot be read or comes back empty.
    """
    post = _post if post is None else post
    browse_id = "VL" + playlist_id(playlist)
    try:
        data = post({"context": {"client": CLIENT}, "browseId": browse_id})
        entries = _entries(data)
        token = _continuation(data)
        pages = 1
        while token and pages < MAX_PAGES:
            data = post({"context": {"client": CLIENT}, "continuation": token})
            more = _entries(data)
            if not more:
                break
            entries += more
            token = _continuation(data)
            pages += 1
    except PlaylistError:
        raise
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
        raise PlaylistError(f"Could not read the playlist from YouTube Music: {e}") from e
    if not entries:
        raise PlaylistError("YouTube Music returned no tracks for this playlist. Is it public?")
    return _without_repeats(entries)


def song_url(entry_video_id: str | None, title: str) -> str:
    """A link straight to the song on YouTube Music, or a search for it when it has no id."""
    if entry_video_id:
        return SONG_URL.format(video_id=entry_video_id)
    return SEARCH_URL.format(query=requests.utils.quote(title))


def _post(body: dict) -> dict:
    response = requests.post(BROWSE_URL, json=body, headers=HEADERS, timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def _walk(node, key: str) -> Iterator:
    """Every value stored under `key`, anywhere in the nested answer."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                yield v
            yield from _walk(v, key)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v, key)


def _runs(text: dict | None) -> str:
    text = text or {}
    return ("".join(r.get("text", "") for r in text.get("runs", []))
            or text.get("simpleText", "")).strip()


def _entries(data: dict) -> list[Entry]:
    found = []
    for item in _walk(data, "musicResponsiveListItemRenderer"):
        columns = [_runs(c.get("musicResponsiveListItemFlexColumnRenderer", {}).get("text"))
                   for c in item.get("flexColumns", [])]
        title = columns[0] if columns else ""
        if not title:
            continue
        fixed = item.get("fixedColumns", [])
        duration = (_runs(fixed[0].get("musicResponsiveListItemFixedColumnRenderer", {})
                          .get("text")) if fixed else "")
        video_id = (item.get("playlistItemData") or {}).get("videoId") or None
        found.append(Entry(video_id, title, columns[1] if len(columns) > 1 else "", duration,
                           _thumbnail(item)))
    return found


def _thumbnail(item: dict) -> str | None:
    """The largest of the pictures listed for a playlist entry, or None."""
    try:
        listed = item["thumbnail"]["musicThumbnailRenderer"]["thumbnail"]["thumbnails"]
        url = listed[-1]["url"]
    except (KeyError, IndexError, TypeError):
        return None
    return url if isinstance(url, str) and url.startswith("https://") else None


def _continuation(data: dict) -> str | None:
    for command in _walk(data, "continuationCommand"):
        if isinstance(command, dict) and command.get("token"):
            return command["token"]
    for old in _walk(data, "nextContinuationData"):
        if isinstance(old, dict) and old.get("continuation"):
            return old["continuation"]
    return None


def _without_repeats(entries: list[Entry]) -> list[Entry]:
    seen: set[str] = set()
    kept = []
    for entry in entries:
        if entry.key not in seen:
            seen.add(entry.key)
            kept.append(entry)
    return kept
