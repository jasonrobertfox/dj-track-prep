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

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from trackprep.config import Settings
from trackprep.models import TrackName
from trackprep.playlist import song_url
from trackprep.titles import UNKNOWN_ARTIST, clean_name
from trackprep.store import Store
from trackprep.unzip import AUDIO_SUFFIXES, audio_entries, entry_sha256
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
_DASH = re.compile(r"\s[-–—]\s")  # "Artist - Title"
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
    path: Path | None = None  # the file itself, or the zip it is inside
    arcname: str | None = None  # its name inside that zip
    file_hash: str | None = None  # known already for a processed track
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
            files += [File(name, f"Inside {path.name}", IN_ZIP, path=path, arcname=arcname)
                      for name, arcname in audio_entries(path)]
        elif suffix in AUDIO_SUFFIXES:
            files.append(File(path.name, "Loose file in the intake folder", UNPACKED, path=path))
    for path in _listing(settings.needs_attention):
        if path.suffix.lower() in AUDIO_SUFFIXES:
            files.append(File(path.name, "In Needs attention", 0, problem=_reason(path),
                              path=path))
    for track in store.recent_tracks(limit=EVERY_TRACK):
        name = track["name"]
        label = " ".join(p for p in (name.artist, name.title, name.version) if p)
        try:
            confirmed = store.get_tags(track["id"])[2]
        except KeyError:
            confirmed = False
        files.append(File(label, f"In Set Bucket as {track['path'].name}",
                          CHECKED if confirmed else PROCESSED, track_id=track["id"],
                          file_hash=track["file_hash"]))
    return files


def queue(settings: Settings) -> list[str]:
    """The files waiting in the intake folder, in the order the watcher takes them: oldest
    first, then by name."""
    def order(path: Path) -> tuple[int, str]:
        try:
            return path.stat().st_mtime_ns, path.name
        except OSError:
            return 0, path.name
    return [p.name for p in sorted(_listing(settings.inbox), key=order)]


def settle(settings: Settings, store: Store, key: str, label: str, same: bool) -> None:
    """Record the owner's word that playlist entry `key` and the file shown as `label` are
    the same song, or are not. The file's contents are fingerprinted, so the answer still
    holds after the file is unpacked, renamed and filed. Raises KeyError when there is no
    such entry or no such file any more."""
    if not any(item["key"] == key for item in store.playlist_items()):
        raise KeyError(key)
    for file in library_files(settings, store):
        if file.label == label:
            store.set_pair(key, label, _fingerprint(file), same)
            return
    raise KeyError(label)


def playlist_name(store: Store, filename: str, file_hash: str | None) -> TrackName | None:
    """The artist and title the playlist gives for a file in the intake folder, or None when
    no entry clearly belongs to it.

    A ripped file is usually named "Title - Uploader", which reads backwards as a track
    name. The playlist entry knows better. An entry the owner called the same song wins;
    otherwise the best-scoring entry is used, and only when it is a clear match. An entry
    whose title already reads "Artist - Title" (a video upload) is taken apart as written;
    for any other, the entry's artist is the artist.
    """
    items = {item["key"]: item for item in store.playlist_items()}
    if not items:
        return None
    chosen = None
    for verdict in store.pairs():
        mine = verdict["label"] == filename or (
            file_hash is not None and verdict["file_hash"] == file_hash)
        if verdict["same"] and mine and verdict["key"] in items:
            chosen = items[verdict["key"]]
            break
    if chosen is None:
        words = File(filename, "", UNPACKED).words
        best = max(items.values(), key=lambda i: score(i["title"], i["artist"], words))
        if score(best["title"], best["artist"], words) < HAVE_SCORE:
            return None
        chosen = best
    title, artist = chosen["title"], _artists(chosen["artist"])
    if _DASH.search(title):
        # A video upload: the title reads "Artist - Title" and the entry's artist is the
        # uploader. A dash that is only inside the brackets ("Remix - Instrumental") leaves
        # no artist, and then the entry's artist is the artist after all.
        as_written = clean_name(title + ".mp3", None, None)
        if as_written.artist != UNKNOWN_ARTIST:
            return as_written
    return clean_name(title + ".mp3", artist, title)


def _artists(text: str) -> str:
    """The entry's artist line with the uploader mark and repeated names taken out:
    `A, B, B` -> `A & B`."""
    text = text.removesuffix(" - Topic").strip()
    names: list[str] = []
    for name in re.split(r"\s*(?:,|&)\s*", text):
        if name and name.lower() not in (n.lower() for n in names):
            names.append(name)
    if len(names) <= 1:
        return text if not names else names[0]
    return ", ".join(names[:-1]) + " & " + names[-1]


def _fingerprint(file: File) -> str | None:
    """The SHA-256 the pipeline will know this file by, or None if it cannot be read."""
    if file.file_hash is not None:
        return file.file_hash
    try:
        if file.arcname is not None:
            return entry_sha256(file.path, file.arcname)
        digest = hashlib.sha256()
        with open(file.path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    except Exception:
        return None


def build(settings: Settings, store: Store) -> dict:
    """Everything the status page shows."""
    items = store.playlist_items()
    files = library_files(settings, store)
    pairs = _pair(items, files, store.pairs())
    used = {id(f) for f, _ in pairs.values()}

    need, unsure, problems, have, left = [], [], [], [], []
    for item in items:
        row = {"key": item["key"], "title": item["title"], "artist": item["artist"],
               "duration": item["duration"],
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


def paired_tracks(settings: Settings, store: Store) -> list[tuple[int, dict]]:
    """(track id, playlist entry) for every processed track that clearly is a playlist
    entry: the pairs the status page lists under "have"."""
    items = {item["key"]: item for item in store.playlist_items()}
    pairs = _pair(list(items.values()), library_files(settings, store), store.pairs())
    return [(file.track_id, items[key]) for key, (file, how_sure) in pairs.items()
            if file.track_id is not None and how_sure >= HAVE_SCORE]


def _pair(items: list[dict], files: list[File],
          verdicts: list[dict]) -> dict[str, tuple[File, float]]:
    """Playlist entry key -> (its file, how sure). Best pairs first, each file used once.

    The owner's own answers come first: a pair they called the same song is made outright,
    and a pair they called different is never made. An answer finds its file by name, or by
    fingerprint once the file has been processed under a new name.
    """
    def is_file(verdict: dict, file: File) -> bool:
        return (file.label == verdict["label"]
                or (verdict["file_hash"] is not None and file.file_hash == verdict["file_hash"]))

    pairs: dict[str, tuple[File, float]] = {}
    taken: set[int] = set()
    keys = {item["key"] for item in items}
    for verdict in verdicts:
        if not verdict["same"] or verdict["key"] not in keys or verdict["key"] in pairs:
            continue
        for n, file in enumerate(files):
            if n not in taken and is_file(verdict, file):
                pairs[verdict["key"]] = (file, 1.0)
                taken.add(n)
                break
    refused = [v for v in verdicts if not v["same"]]

    scored = []
    for item in items:
        if item["key"] in pairs:
            continue
        no = [v for v in refused if v["key"] == item["key"]]
        for n, file in enumerate(files):
            if n in taken or any(is_file(v, file) for v in no):
                continue
            s = score(item["title"], item["artist"], file.words)
            if s >= MAYBE_SCORE:
                scored.append((s, item["key"], n))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))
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
