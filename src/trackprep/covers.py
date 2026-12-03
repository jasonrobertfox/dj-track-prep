"""Real covers for tracks that are on the playlist: the picture YouTube Music shows for the song.

Only an image is fetched, never audio. Only a cover the tool drew itself is replaced: a
picture that came with the file, or from the online lookup, is left alone. Optional and
needs the network; a failed fetch leaves the drawn cover where it is.
"""
from __future__ import annotations

import io
import logging
import re
from typing import Callable
from urllib.parse import urlsplit

import requests
from PIL import Image

log = logging.getLogger(__name__)

SIZE = 600  # the square cover that is embedded, the same size as a drawn one
JPEG_QUALITY = 90
TIMEOUT_SECONDS = 15
MAX_BYTES = 5 * 1024 * 1024
MIN_SIDE = 120  # a picture smaller than this is not worth embedding
# The only places a cover is fetched from: YouTube's own image servers.
ALBUM_HOSTS = ("yt3.googleusercontent.com", "lh3.googleusercontent.com", "yt3.ggpht.com")
VIDEO_HOST = "i.ytimg.com"
# A video's still, sharpest first. Not every video has the first two.
VIDEO_STILLS = ("maxresdefault.jpg", "hq720.jpg", "sddefault.jpg", "hqdefault.jpg",
                "mqdefault.jpg")
_SIZE_SUFFIX = re.compile(r"=w\d+-h\d+[^/]*$")

Get = Callable[[str], "bytes | None"]


def cover_for(thumbnail: str | None, video_id: str | None, get: Get | None = None) -> bytes | None:
    """A square JPEG cover for a playlist entry, or None when there is nothing usable.

    `thumbnail` is the small picture the playlist lists for the entry. An album picture is
    asked for again at full size; for a video, the widest still that exists is used and
    its middle square is kept. `get(url)` fetches one URL (None on any failure).
    """
    get = _get if get is None else get
    for url in _candidates(thumbnail, video_id):
        data = get(url)
        cover = _square(data) if data else None
        if cover is not None:
            return cover
    return None


def _candidates(thumbnail: str | None, video_id: str | None) -> list[str]:
    host = urlsplit(thumbnail).hostname if thumbnail else None
    if host in ALBUM_HOSTS:
        bigger = _SIZE_SUFFIX.sub(f"=w{SIZE}-h{SIZE}-l90-rj", thumbnail)
        return [bigger] if bigger == thumbnail else [bigger, thumbnail]
    if video_id and re.fullmatch(r"[\w-]{6,20}", video_id):
        return [f"https://{VIDEO_HOST}/vi/{video_id}/{still}" for still in VIDEO_STILLS]
    return []


def _square(data: bytes) -> bytes | None:
    """The middle square of the picture as a SIZE x SIZE JPEG; None if it is not a usable
    picture."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        return None
    img = img.convert("RGB")
    if abs(img.width / img.height - 4 / 3) < 0.02:
        # YouTube's 4:3 stills hold a 16:9 picture between black bars: keep the picture.
        band = round(img.width * 9 / 16)
        top = (img.height - band) // 2
        img = img.crop((0, top, img.width, top + band))
    side = min(img.size)
    if side < MIN_SIDE:
        return None
    left, top = (img.width - side) // 2, (img.height - side) // 2
    img = img.crop((left, top, left + side, top + side))
    if side != SIZE:
        img = img.resize((SIZE, SIZE), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def _get(url: str) -> bytes | None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in (*ALBUM_HOSTS, VIDEO_HOST):
        return None
    try:
        with requests.get(url, timeout=TIMEOUT_SECONDS, stream=True,
                          allow_redirects=False) as response:
            if response.status_code != 200:
                return None
            data = response.raw.read(MAX_BYTES + 1, decode_content=True)
    except requests.RequestException as e:
        log.info("cover not fetched from %s: %s", parts.hostname, e)
        return None
    return data if 0 < len(data) <= MAX_BYTES else None
