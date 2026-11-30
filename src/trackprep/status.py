"""Where every song stands: the playlist's entries set against the files the tool can see.

A song moves through four steps: it is in the intake folder inside a zip, it is unpacked (a
loose file in the intake folder), it is processed (filed in `Set Bucket`), and it is checked
by the owner on the review page. A file parked in `Needs attention` is shown as a problem.

The playlist is a wish list only. An entry that has no file is "needed". Nothing here ever
removes or changes a file: a song that leaves the playlist stays in the library, and the
library may hold songs the playlist never had.

Matching is by name. Each playlist entry and each file is reduced to a set of plain words
(lower case, no accents, no "official video" style filler), and an entry is paired with the
file that covers its title best. Pairs are made best first and each file is used once, so two
remixes of one song each find their own file. A strong pair counts as "have"; a weak one is
shown as "not sure" for the owner to judge. A pair whose version words differ (one says
"extended" or "instrumental" and the other does not) is never more than "not sure".
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from trackprep.config import Settings
from trackprep.playlist import song_url
from trackprep.store import Store
from trackprep.unzip import AUDIO_SUFFIXES, audio_names
from trackprep.watcher import is_ignored

STEPS = ("In intake", "Unpacked", "Processed", "Checked by you")
IN_ZIP, UNPACKED, PROCESSED, CHECKED = 1, 2, 3, 4

HAVE_SCORE = 0.75
MAYBE_SCORE = 0.4
VERSION_CAP = 0.7  # the most a pair with different version words can score
LOOSE_CAP = 0.7  # ... and a pair found only because the file's few words are all in the entry
EVERY_TRACK = -1

# Words that say nothing about which song it is.
_FILLER = frozenset("""
    official video audio music lyric lyrics visual visualizer visualiser hd hq 4k topic
    feat ft featuring with vs the and original mix 128k 192k 256k 320k mp3 download
""".split())
# Words that tell two versions of one song apart.
_VERSION = frozenset("""
    extended radio edit instrumental club dub acoustic live remix bootleg mashup flip cover
""".split())
_WORD = re.compile(r"[a-z0-9]+")
_INITIALS = re.compile(r"(?:[a-z0-9]\.){2,}[a-z0-9]?")  # H.S.K.T. -> hskt
_GUESTS = re.compile(r"[(\[]\s*(?:feat\.?|ft\.?|featuring|with)\s[^)\]]*[)\]]", re.IGNORECASE)
_QUOTES = str.maketrans("", "", "'‘’`´")


@dataclass
class File:
    """One song file the tool can see."""
    label: str  # the text matched against: a file name, or "Artist Title Version"
    where: str  # shown to the owner
    step: int  # 1-4, or 0 for a problem
    problem: str | None = None
    track_id: int | None = None
    words: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        name = self.label
        if Path(name).suffix.lower() in AUDIO_SUFFIXES:
            name = name[: -len(Path(name).suffix)]
        self.words = words_of(name)


def words_of(text: str) -> frozenset[str]:
    """The plain words of a name, without accents, case, punctuation or filler."""
    plain = unicodedata.normalize("NFKD", text.translate(_QUOTES))
    plain = plain.encode("ascii", "ignore").decode("ascii").lower()
    plain = _INITIALS.sub(lambda m: m.group().replace(".", ""), plain)
    found = [w for w in _WORD.findall(plain)]
    kept = frozenset(w for w in found if w not in _FILLER and (len(w) > 1 or w.isdigit()))
    return kept or frozenset(found)


def score(title: str, artist: str, file_words: frozenset[str]) -> float:
    """0 to 1: how well a file's name fits a playlist entry. Most of the weight is on the
    file holding every word of the title; the rest on the artist and on the file not
    carrying many words the entry lacks."""
    title_words = words_of(_GUESTS.sub(" ", title))  # "(feat. X)" is not part of the title
    artist_words = words_of(artist)
    if not title_words or not file_words:
        return 0.0
    entry_words = title_words | artist_words | words_of(title)
    shared = entry_words & file_words
    covered = len(title_words & file_words) / len(title_words)
    by_artist = len(artist_words & file_words) / len(artist_words) if artist_words else 0.0
    exact = len(shared) / len(file_words)
    result = 0.6 * covered + 0.2 * by_artist + 0.2 * exact
    if len(shared) >= 2:  # a short file name whose words are nearly all in a long entry
        result = max(result, LOOSE_CAP * exact)
    if (title_words & _VERSION) != (file_words & _VERSION):
        result = min(result, VERSION_CAP)
    return result


def library_files(settings: Settings, store: Store) -> list[File]:
    """Every song file in the intake folder (inside zips too), in `Needs attention`, and
    every processed track in the store. A folder that cannot be read contributes nothing."""
    files: list[File] = []
    for path in _listing(settings.inbox):
        suffix = path.suffix.lower()
        if suffix == ".zip":
            files += [File(name, f"Inside {path.name}", IN_ZIP) for name in audio_names(path)]
        elif suffix in AUDIO_SUFFIXES:
            files.append(File(path.name, "Loose file in the intake folder", UNPACKED))
    for path in _listing(settings.needs_attention):
        if path.suffix.lower() in AUDIO_SUFFIXES:
            files.append(File(path.name, "In Needs attention", 0, problem=_reason(path)))
    for track in store.recent_tracks(limit=EVERY_TRACK):
        name = track["name"]
        label = " ".join(p for p in (name.artist, name.title, name.version) if p)
        try:
            confirmed = store.get_tags(track["id"])[2]
        except KeyError:
            confirmed = False
        files.append(File(label, f"In Set Bucket as {track['path'].name}",
                          CHECKED if confirmed else PROCESSED, track_id=track["id"]))
    return files


def build(settings: Settings, store: Store) -> dict:
    """Everything the status page shows."""
    items = store.playlist_items()
    files = library_files(settings, store)
    pairs = _pair(items, files)
    used = {id(f) for f, _ in pairs.values()}

    need, unsure, problems, have, left = [], [], [], [], []
    for item in items:
        row = {"title": item["title"], "artist": item["artist"], "duration": item["duration"],
               "url": song_url(item["video_id"], item["title"]),
               "playable": item["video_id"] is not None, "file": None, "where": None,
               "step": 0, "problem": None}
        pair = pairs.get(item["key"])
        if pair is not None:
            file, how_sure = pair
            row.update(file=file.label, where=file.where, step=file.step, problem=file.problem)
            if how_sure < HAVE_SCORE:
                unsure.append(row)
            elif file.problem is not None:
                problems.append(row)
            else:
                have.append(row)
        elif item["on_playlist"]:
            need.append(row)
        else:
            left.append(row)  # gone from the playlist and no file: nothing to chase
    extra = [{"file": f.label, "where": f.where, "step": f.step, "problem": f.problem}
             for f in files if id(f) not in used]
    return {"need": need, "unsure": unsure, "problems": problems, "have": have, "extra": extra,
            "left": left, "steps": STEPS, "on_playlist": sum(i["on_playlist"] for i in items),
            "read_at": store.playlist_read_at(), "configured": bool(settings.playlist)}


def _pair(items: list[dict], files: list[File]) -> dict[str, tuple[File, float]]:
    """Playlist entry key -> (its file, how sure). Best pairs first, each file used once."""
    scored = []
    for item in items:
        for n, file in enumerate(files):
            s = score(item["title"], item["artist"], file.words)
            if s >= MAYBE_SCORE:
                scored.append((s, item["key"], n))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))
    pairs: dict[str, tuple[File, float]] = {}
    taken: set[int] = set()
    for s, key, n in scored:
        if key in pairs or n in taken:
            continue
        pairs[key] = (files[n], s)
        taken.add(n)
    return pairs


def _listing(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_file() and not is_ignored(p.name))
    except OSError:
        return []


def _reason(parked: Path) -> str:
    """The one-line reason the pipeline left beside a parked file."""
    try:
        return parked.with_name(parked.name + ".txt").read_text(encoding="utf-8").strip()
    except OSError:
        return "No reason was recorded"
