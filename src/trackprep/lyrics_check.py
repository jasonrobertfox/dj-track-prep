"""Check the words Whisper heard against the song's published lyrics (R111).

Jason asked "is there a way you can cross reference the lyrics discovered to publicly
available lyrics for double checking?" and said yes to doing it. The published words come
from LRCLIB (lrclib.net), a free, open lyrics database with no account. What it is sent is
the artist and title, nothing else.

Whisper's timing is kept: it is timed to this very file, remix or extended mix, which the
published lyrics are not. Only the words are checked. Both are lined up word by word; where
they agree, the published spelling is used, and where one word stands where one published
word stands in the same place, it is taken as misheard and replaced. Anything else is left
as Whisper heard it. How many words agreed is kept, so the page can say how far to trust
the lines. The published lyrics themselves are not stored.

Offline, or when the song is not found, nothing changes: the lines stay Whisper's.
"""
from __future__ import annotations

import difflib
import logging
import re

import requests

from trackprep.lyrics import Line

log = logging.getLogger(__name__)

SEARCH_URL = "https://lrclib.net/api/search"
USER_AGENT = "trackprep (a personal DJ tool)"
TIMEOUT = 10
MIN_AGREEMENT = 0.2  # under this share of lines matching, it is taken to be another song
_TOKEN = re.compile(r"[\w']+")


def _plain(word: str) -> str:
    return "".join(ch for ch in word.lower() if ch.isalnum())


def published(artist: str, title: str, get=requests.get) -> list[str] | None:
    """Up to five different published versions of the song's lyrics, as plain text: empty
    when the song is not found or is instrumental, None when the site was not reached
    (offline, too slow, busy, an answer it could not read): then it is asked again later.
    The title is looked up without "(feat. ...)", which the site's titles often lack."""
    plain_title = re.sub(r"\s*[\(\[](feat|ft)\.?[^\)\]]*[\)\]]", "", title, flags=re.I).strip() or title
    try:
        r = get(SEARCH_URL, params={"track_name": plain_title, "artist_name": artist},
                headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        if r.status_code == 404:
            return []
        if r.status_code != 200:
            return None
        found = r.json()
    except (requests.RequestException, ValueError) as e:
        log.info("published lyrics for %s - %s not reached: %s", artist, title, e)
        return None
    if not isinstance(found, list):
        return None
    texts: list[str] = []
    for entry in found:
        if not isinstance(entry, dict) or entry.get("instrumental"):
            continue
        text = entry.get("plainLyrics")
        if isinstance(text, str) and text.strip() and text not in texts:
            texts.append(text)
        if len(texts) == 5:
            break
    return texts


LINE_AGREES = 0.5  # a heard line this close to a published line is taken to be that line


def check(lines: list[Line], reference: str) -> tuple[list[Line], float]:
    """`lines` with misheard words put right from `reference`, and the share of the heard
    lines that matched a published line (0 to 1).

    A remix chops and reorders the vocal, so each heard line is matched on its own, against
    the published line (or two lines run together) it is closest to, wherever that is in
    the song. In a line that matches, a word that lines up with a published word takes the
    published spelling, and one heard word standing where one published word stands is
    taken as misheard and replaced. Under `MIN_AGREEMENT` of the lines matching, the
    reference is taken to be another song and the lines come back as they were."""
    ref_lines = [_TOKEN.findall(l) for l in reference.splitlines() if _TOKEN.findall(l)]
    candidates = ref_lines + [x + y for x, y in zip(ref_lines, ref_lines[1:])]
    if not lines or not candidates:
        return lines, 0.0
    plain_candidates = [[_plain(w) for w in c] for c in candidates]
    out, agreed = [], 0
    for line in lines:
        words = _words(line)
        heard = [_plain(w) for _, _, w in words]
        best, best_ratio = None, 0.0
        for c, plain in zip(candidates, plain_candidates):
            ratio = difflib.SequenceMatcher(None, heard, plain, autojunk=False).ratio()
            if ratio > best_ratio:
                best, best_ratio = (c, plain), ratio
        if best is None or best_ratio <= LINE_AGREES:  # more than half must agree
            out.append(line)
            continue
        agreed += 1
        published_words, plain = best
        fixed = list(words)
        match = difflib.SequenceMatcher(None, heard, plain, autojunk=False)
        for op, i1, i2, j1, j2 in match.get_opcodes():
            if op == "equal" or (op == "replace" and i2 - i1 == j2 - j1):
                for n in range(i2 - i1):
                    s0, e0, w = fixed[i1 + n]
                    fixed[i1 + n] = (s0, e0, _with_punctuation(published_words[j1 + n], w))
        text = " ".join(w for _, _, w in fixed)
        out.append(Line(line.start, line.end, text, tuple(fixed) if line.words else ()))
    share = round(agreed / len(lines), 2)
    if share < MIN_AGREEMENT:
        return lines, share
    return out, share


def best_of(lines: list[Line], references: list[str]) -> tuple[list[Line], float] | None:
    """The check against whichever of several published versions agrees best, or None."""
    best = None
    for text in references:
        got = check(lines, text)
        if best is None or got[1] > best[1]:
            best = got
    return best


def _words(line: Line) -> list[tuple[float, float, str]]:
    return list(line.words) or [(line.start, line.end, w) for w in line.text.split()]


def _with_punctuation(word: str, heard: str) -> str:
    """The published word, with the punctuation and "..." Whisper's word had after it."""
    tail = heard[len(heard.rstrip(",.!?;:")):] if not heard.endswith("...") else "..."
    return word + tail
