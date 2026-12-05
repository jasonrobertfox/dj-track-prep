"""SQLite store: tracks, cues, embeddings, tags, vocabulary."""
from __future__ import annotations

import functools
import json
import sqlite3
import threading
from dataclasses import asdict, fields
from pathlib import Path

import numpy as np

from trackprep.added import added_now
from trackprep.config import DEFAULT_MOOD_PROMPTS, DEFAULT_SCALES, DEFAULT_VOCABULARY
from trackprep.models import Analysis, Cue, Leveling, Loop, Section, TrackName

ART_SOURCES = ("file", "lookup", "generated")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_hash TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    version TEXT,
    analysis TEXT NOT NULL,
    art_source TEXT,
    file_stale INTEGER NOT NULL DEFAULT 0,
    cover_hash TEXT,
    gain_steps INTEGER NOT NULL DEFAULT 0,
    measured_lufs REAL,
    flags TEXT,
    checks TEXT
);
CREATE TABLE IF NOT EXISTS cues (
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    pad INTEGER NOT NULL,
    seconds REAL NOT NULL,
    name TEXT NOT NULL,
    color TEXT NOT NULL,
    edited INTEGER NOT NULL DEFAULT 0,
    origin REAL,
    by TEXT
);
CREATE TABLE IF NOT EXISTS lyrics (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    stretches TEXT NOT NULL,
    lines TEXT NOT NULL,
    checked TEXT
);
CREATE TABLE IF NOT EXISTS cue_colors (
    name TEXT PRIMARY KEY,
    color TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cue_writes (
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    pad INTEGER NOT NULL,
    ms INTEGER NOT NULL,
    name TEXT NOT NULL,
    color TEXT NOT NULL,
    UNIQUE (track_id, pad, ms, name, color)
);
CREATE TABLE IF NOT EXISTS cue_removals (
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    seconds REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS loops (
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    slot INTEGER NOT NULL,
    start REAL NOT NULL,
    stop REAL NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (track_id, slot)
);
CREATE TABLE IF NOT EXISTS embeddings (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    vec BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS tags (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    energy INTEGER NOT NULL,
    confirmed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT NOT NULL UNIQUE,
    prompt TEXT,
    scale TEXT,
    scale_rank INTEGER
);
CREATE TABLE IF NOT EXISTS track_words (
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    PRIMARY KEY (track_id, word_id)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS playlist_items (
    key TEXT PRIMARY KEY,
    video_id TEXT,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    duration TEXT NOT NULL,
    position INTEGER NOT NULL,
    on_playlist INTEGER NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    thumbnail TEXT
);
CREATE TABLE IF NOT EXISTS playlist_pairs (
    key TEXT NOT NULL,
    label TEXT NOT NULL,
    file_hash TEXT,
    same INTEGER NOT NULL,
    PRIMARY KEY (key, label)
);
"""


_ANALYSIS_FIELDS = {f.name for f in fields(Analysis)}


def _analysis_from_json(text: str) -> Analysis:
    # A field this code does not know (written by a newer version running beside it) is
    # dropped, not an error: an older page must still open a newer record.
    d = {k: v for k, v in json.loads(text).items() if k in _ANALYSIS_FIELDS}
    d["sections"] = [Section(**s) for s in d["sections"]]
    d["energy_curve"] = [tuple(point) for point in d["energy_curve"]]
    for per_bar in ("bar_levels", "bar_bands", "bar_stems"):
        if d.get(per_bar) is not None:
            d[per_bar] = [tuple(bar) for bar in d[per_bar]]
    return Analysis(**d)


def _locked(method):
    """Run the method holding the store's lock, so one connection serves one call at a time."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class Store:
    """One SQLite connection. Safe to use from any thread: calls take turns on a lock.

    Separate parts of the program (the inbox pipeline, the review page) each open their own
    Store, so a slow job in one never waits on the other's lock; SQLite's own file locking
    keeps their writes apart.
    """

    def __init__(self, db_path: Path, mood_prompts: dict[str, str] | None = None):
        """Open (and if needed make or upgrade) the database at `db_path`.

        `mood_prompts` (the settings' prompts, word -> text) is read only once per database,
        to give the starting words their first-guess prompts; after that each word's prompt
        lives in the store and travels with the word.
        """
        db_path = Path(db_path)
        mood_prompts = DEFAULT_MOOD_PROMPTS if mood_prompts is None else mood_prompts
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        with self._db:
            self._db.executescript(_SCHEMA)
            columns = {r["name"] for r in self._db.execute("PRAGMA table_info(tracks)")}
            if "file_stale" not in columns:  # a database made before the flag existed
                self._db.execute(
                    "ALTER TABLE tracks ADD COLUMN file_stale INTEGER NOT NULL DEFAULT 0")
            if "cover_hash" not in columns:  # a database made before covers were hashed
                self._db.execute("ALTER TABLE tracks ADD COLUMN cover_hash TEXT")
            if "gain_steps" not in columns:  # a database made before volume leveling
                self._db.execute(
                    "ALTER TABLE tracks ADD COLUMN gain_steps INTEGER NOT NULL DEFAULT 0")
            if "measured_lufs" not in columns:
                self._db.execute("ALTER TABLE tracks ADD COLUMN measured_lufs REAL")
            if "flags" not in columns:  # a database made before tracks carried review flags
                self._db.execute("ALTER TABLE tracks ADD COLUMN flags TEXT")
            if "cue_version" not in columns:  # a database made before cues had a model version
                self._db.execute(
                    "ALTER TABLE tracks ADD COLUMN cue_version INTEGER NOT NULL DEFAULT 0")
            if "checks" not in columns:  # made before the second opinions on key and grid (R114)
                self._db.execute("ALTER TABLE tracks ADD COLUMN checks TEXT")
            if "added" not in columns:  # made before the date added was kept (R116)
                self._db.execute("ALTER TABLE tracks ADD COLUMN added TEXT")
            columns = {r["name"] for r in self._db.execute("PRAGMA table_info(cues)")}
            if "edited" not in columns:  # a database made before cues could be moved by hand
                self._db.execute("ALTER TABLE cues ADD COLUMN edited INTEGER NOT NULL DEFAULT 0")
            if "origin" not in columns:  # made before a moved cue remembered where it came from
                self._db.execute("ALTER TABLE cues ADD COLUMN origin REAL")
            if "by" not in columns:  # made before cues set in Serato came back (R113)
                self._db.execute("ALTER TABLE cues ADD COLUMN by TEXT")
            if not self._db.execute("SELECT 1 FROM cue_writes LIMIT 1").fetchone():
                # What the records hold now is what the tool wrote into the files.
                self._db.execute(
                    "INSERT OR IGNORE INTO cue_writes (track_id, pad, ms, name, color)"
                    " SELECT track_id, pad, CAST(ROUND(seconds * 1000) AS INTEGER), name, UPPER(color)"
                    " FROM cues WHERE pad >= 1")
            columns = {r["name"] for r in self._db.execute("PRAGMA table_info(lyrics)")}
            if columns and "checked" not in columns:  # made before lyrics were checked
                self._db.execute("ALTER TABLE lyrics ADD COLUMN checked TEXT")
            columns = {r["name"] for r in self._db.execute("PRAGMA table_info(playlist_items)")}
            if "thumbnail" not in columns:  # a database made before covers came from the playlist
                self._db.execute("ALTER TABLE playlist_items ADD COLUMN thumbnail TEXT")
            columns = {r["name"] for r in self._db.execute("PRAGMA table_info(words)")}
            for column, kind in (("prompt", "TEXT"), ("scale", "TEXT"), ("scale_rank", "INTEGER")):
                if column not in columns:  # a database made before words carried these
                    self._db.execute(f"ALTER TABLE words ADD COLUMN {column} {kind}")
            if not self._meta("vocab_seeded"):
                self._db.executemany("INSERT OR IGNORE INTO words (word) VALUES (?)",
                                     [(w,) for w in DEFAULT_VOCABULARY])
                self._db.execute("INSERT OR IGNORE INTO meta VALUES ('vocab_seeded', '1')")
            if not self._meta("word_traits_seeded"):
                # Once per database, new or upgraded: the starting words still spelled as
                # seeded get their prompt and scale. Never again, so a word renamed away or
                # removed and added back later is left as the user made it.
                for word in DEFAULT_VOCABULARY:
                    scale, rank = DEFAULT_SCALES.get(word, (None, None))
                    self._db.execute(
                        "UPDATE words SET prompt = ?, scale = ?, scale_rank = ? WHERE word = ?",
                        (mood_prompts.get(word), scale, rank, word))
                self._db.execute("INSERT OR IGNORE INTO meta VALUES ('word_traits_seeded', '1')")

    def _meta(self, key: str) -> bool:
        return self._db.execute("SELECT 1 FROM meta WHERE key = ?", (key,)).fetchone() is not None

    @_locked
    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- tracks --------------------------------------------------------------

    @_locked
    def add_track(self, file_hash: str, path: Path, name: TrackName, analysis: Analysis) -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO tracks (file_hash, path, artist, title, version, analysis, added)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (file_hash, str(path), name.artist, name.title, name.version,
                 json.dumps(asdict(analysis)), added_now()))
        return cur.lastrowid

    def _row_to_track(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "file_hash": row["file_hash"],
            "path": Path(row["path"]),
            "name": TrackName(row["artist"], row["title"], row["version"]),
            "analysis": _analysis_from_json(row["analysis"]),
            "art_source": row["art_source"],
            "file_stale": bool(row["file_stale"]),
            "cover_hash": row["cover_hash"],
            "gain_steps": row["gain_steps"],
            "measured_lufs": row["measured_lufs"],
            "flags": json.loads(row["flags"]) if row["flags"] else [],
            "cue_version": row["cue_version"],
            "added": row["added"],
            "checks": json.loads(row["checks"]) if "checks" in row.keys() and row["checks"] else None,
        }

    @_locked
    def rename_track(self, track_id: int, name: TrackName, path: Path) -> None:
        """The track's corrected name and where its file is now."""
        with self._db:
            cur = self._db.execute(
                "UPDATE tracks SET artist = ?, title = ?, version = ?, path = ? WHERE id = ?",
                (name.artist, name.title, name.version, str(path), track_id))
        if cur.rowcount == 0:
            raise KeyError(track_id)

    @_locked
    def set_key(self, track_id: int, key: str | None, confidence: float | None = None) -> None:
        """Replace the key in the track's stored analysis (musical notation, like `Am`) and
        how sure the estimate was; None for a key the owner gave."""
        row = self._db.execute("SELECT analysis FROM tracks WHERE id = ?", (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        analysis = json.loads(row["analysis"])
        analysis["key"] = key
        analysis["key_confidence"] = confidence
        with self._db:
            self._db.execute("UPDATE tracks SET analysis = ? WHERE id = ?",
                             (json.dumps(analysis), track_id))

    @_locked
    def set_bar_bands(self, track_id: int, bands: list[tuple[float, float, float, float]]) -> None:
        """Add the bar-by-bar low, mid and high levels to a track analysed before they were
        kept."""
        self._set_per_bar(track_id, "bar_bands", bands)

    @_locked
    def set_bar_levels(self, track_id: int, levels: list[tuple[float, float, float]]) -> None:
        """Add the bar-by-bar levels to a track analysed before they were kept."""
        self._set_per_bar(track_id, "bar_levels", levels)

    @_locked
    def set_stems(self, track_id: int, bar_stems: list[tuple], beat_drums: list[float]) -> None:
        """Add the per-stem levels to a track analysed before they were kept."""
        self._set_per_bar(track_id, "bar_stems", bar_stems)
        self._set_per_bar(track_id, "beat_drums", beat_drums)

    def _set_per_bar(self, track_id: int, field: str, levels: list) -> None:
        row = self._db.execute("SELECT analysis FROM tracks WHERE id = ?", (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        analysis = json.loads(row["analysis"])
        analysis[field] = [list(bar) if isinstance(bar, (tuple, list)) else bar for bar in levels]
        with self._db:
            self._db.execute("UPDATE tracks SET analysis = ? WHERE id = ?",
                             (json.dumps(analysis), track_id))

    @_locked
    def set_analysed_energy(self, track_id: int, energy: int) -> None:
        """Replace the energy in the track's stored analysis (the tool's own score, as
        distinct from the energy in its tags, which the owner may have nudged)."""
        row = self._db.execute("SELECT analysis FROM tracks WHERE id = ?", (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        analysis = json.loads(row["analysis"])
        analysis["energy"] = int(energy)
        with self._db:
            self._db.execute("UPDATE tracks SET analysis = ? WHERE id = ?",
                             (json.dumps(analysis), track_id))

    @_locked
    def set_checks(self, track_id: int, result: dict, flags: list[str]) -> None:
        """The second opinions on the track's key and grid, and its flags, together."""
        with self._db:
            self._db.execute("UPDATE tracks SET checks = ?, flags = ? WHERE id = ?",
                             (json.dumps(result), json.dumps(list(flags)) if flags else None, track_id))

    @_locked
    def set_flags(self, track_id: int, flags: list[str]) -> None:
        """What the review page asks the owner to look at for this track: plain sentences."""
        with self._db:
            cur = self._db.execute("UPDATE tracks SET flags = ? WHERE id = ?",
                                   (json.dumps(list(flags)) if flags else None, track_id))
        if cur.rowcount == 0:
            raise KeyError(track_id)

    @_locked
    def get_track(self, track_id: int) -> dict:
        row = self._db.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        return self._row_to_track(row)

    @_locked
    def find_by_hash(self, file_hash: str) -> int | None:
        row = self._db.execute("SELECT id FROM tracks WHERE file_hash = ?", (file_hash,)).fetchone()
        return None if row is None else row["id"]

    @_locked
    def delete_track(self, track_id: int) -> None:
        """Remove a track with its cues, embedding, tags and art source. Vocabulary stays."""
        with self._db:
            cur = self._db.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
        if cur.rowcount == 0:
            raise KeyError(track_id)

    @_locked
    def recent_tracks(self, limit: int = 100, offset: int = 0) -> list[dict]:
        """Newest first, skipping the `offset` newest. A negative `limit` means no limit."""
        rows = self._db.execute("SELECT * FROM tracks ORDER BY id DESC LIMIT ? OFFSET ?",
                                (limit, offset))
        return [self._row_to_track(r) for r in rows]

    # -- date added (R116) ----------------------------------------------------

    @_locked
    def tracks_without_added(self) -> list[dict]:
        """Tracks processed before the date added was kept, oldest first."""
        rows = self._db.execute("SELECT * FROM tracks WHERE added IS NULL ORDER BY id")
        return [self._row_to_track(r) for r in rows]

    @_locked
    def set_added(self, track_id: int, added: str) -> None:
        """Fill in a track's date added. Never changes one that is already set."""
        with self._db:
            self._db.execute("UPDATE tracks SET added = ? WHERE id = ? AND added IS NULL",
                             (added, track_id))

    # -- cue model version ---------------------------------------------------

    @_locked
    def set_cue_version(self, track_id: int, version: int) -> None:
        """Record which version of the cue model chose the track's cues."""
        with self._db:
            cur = self._db.execute("UPDATE tracks SET cue_version = ? WHERE id = ?",
                                   (int(version), track_id))
        if cur.rowcount == 0:
            raise KeyError(track_id)

    @_locked
    def next_behind(self, version: int, skip: set[int] = frozenset()) -> dict | None:
        """The newest track whose cues were chosen by an older model than `version`, leaving
        out the ids in `skip`; None when every track is up to date."""
        for row in self._db.execute(
                "SELECT * FROM tracks WHERE cue_version < ? ORDER BY id DESC", (int(version),)):
            if row["id"] not in skip:
                return self._row_to_track(row)
        return None

    @_locked
    def cue_version_counts(self, version: int) -> tuple[int, int]:
        """(tracks whose cues are on `version` or newer, all tracks)."""
        row = self._db.execute(
            "SELECT COALESCE(SUM(cue_version >= ?), 0), COUNT(*) FROM tracks", (int(version),)
        ).fetchone()
        return int(row[0]), int(row[1])

    # -- playlist ------------------------------------------------------------

    @_locked
    def save_playlist(self, entries: list, when: str) -> None:
        """Record one reading of the playlist, taken at `when` (an ISO time).

        The record only grows: an entry seen before keeps its `first_seen`, and an entry
        that has left the playlist is kept and marked as no longer on it. Nothing about the
        library is touched. An empty reading is ignored, so a failed read can never mark
        every song as gone.
        """
        if not entries:
            return
        with self._db:
            self._db.execute("UPDATE playlist_items SET on_playlist = 0")
            for position, e in enumerate(entries):
                self._db.execute(
                    "INSERT INTO playlist_items (key, video_id, title, artist, duration,"
                    " position, on_playlist, first_seen, last_seen, thumbnail)"
                    " VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET video_id = excluded.video_id,"
                    " title = excluded.title, artist = excluded.artist,"
                    " duration = excluded.duration, position = excluded.position,"
                    " on_playlist = 1, last_seen = excluded.last_seen,"
                    " thumbnail = COALESCE(excluded.thumbnail, playlist_items.thumbnail)",
                    (e.key, e.video_id, e.title, e.artist, e.duration, position, when, when,
                     getattr(e, "thumbnail", None)))
            self._db.execute("INSERT OR REPLACE INTO meta VALUES ('playlist_read', ?)", (when,))

    @_locked
    def playlist_items(self) -> list[dict]:
        """Every entry ever seen on the playlist: those on it now first, in playlist order."""
        rows = self._db.execute(
            "SELECT * FROM playlist_items ORDER BY on_playlist DESC, position, title")
        return [dict(r) | {"on_playlist": bool(r["on_playlist"])} for r in rows]

    @_locked
    def set_pair(self, key: str, label: str, file_hash: str | None, same: bool) -> None:
        """Record the owner's word on one playlist entry and one file: the same song, or not."""
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO playlist_pairs (key, label, file_hash, same)"
                " VALUES (?, ?, ?, ?)", (key, label, file_hash, int(same)))

    @_locked
    def pairs(self) -> list[dict]:
        rows = self._db.execute("SELECT key, label, file_hash, same FROM playlist_pairs")
        return [dict(r) | {"same": bool(r["same"])} for r in rows]

    @_locked
    def playlist_read_at(self) -> str | None:
        """When the playlist was last read successfully, or None if never."""
        row = self._db.execute("SELECT value FROM meta WHERE key = 'playlist_read'").fetchone()
        return None if row is None else row["value"]

    # -- cues ----------------------------------------------------------------

    @_locked
    def save_cues(self, track_id: int, cues: list[Cue], removed=(),
                  moved: list[tuple[float, float]] = ()) -> None:
        """The track's cues, and in the same transaction any pick he deleted (`removed`:
        where it was) and any deleted pick a new model hears somewhere else (`moved`)."""
        with self._db:
            self._db.execute("DELETE FROM cues WHERE track_id = ?", (track_id,))
            self._db.executemany(
                "INSERT INTO cues (track_id, pad, seconds, name, color, edited, origin, by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(track_id, c.pad, c.seconds, c.name, c.color, int(c.edited), c.origin, c.by)
                 for c in cues])
            self._db.executemany("INSERT INTO cue_removals (track_id, seconds) VALUES (?, ?)",
                                 [(track_id, round(at, 3)) for at in removed])
            # Every hot cue the record has ever had, so an older copy of the file coming
            # back can be told from his edits in Serato (R113).
            self._db.executemany(
                "INSERT OR IGNORE INTO cue_writes (track_id, pad, ms, name, color) VALUES (?, ?, ?, ?, ?)",
                [(track_id, c.pad, round(c.seconds * 1000), c.name, c.color.upper())
                 for c in cues if c.pad >= 1])
            for old, new in moved:
                self._db.execute("UPDATE cue_removals SET seconds = ? WHERE track_id = ? AND seconds = ?",
                                 (round(new, 3), track_id, old))

    @_locked
    def get_cues(self, track_id: int) -> list[Cue]:
        rows = self._db.execute(
            "SELECT pad, seconds, name, color, edited, origin, by FROM cues"
            " WHERE track_id = ? ORDER BY pad", (track_id,))
        return [Cue(r["pad"], r["seconds"], r["name"], r["color"], bool(r["edited"]), r["origin"],
                    r["by"]) for r in rows]

    # -- cue colors (R109) and the picks he deleted ---------------------------

    @_locked
    def cue_colors(self) -> dict[str, str]:
        """The color Jason chose for each cue name, where he chose one."""
        return {r["name"]: r["color"] for r in self._db.execute("SELECT name, color FROM cue_colors")}

    @_locked
    def set_cue_color(self, name: str, color: str) -> None:
        with self._db:
            self._db.execute("INSERT INTO cue_colors (name, color) VALUES (?, ?)"
                             " ON CONFLICT(name) DO UPDATE SET color = excluded.color", (name, color))

    @_locked
    def written_cues(self, track_id: int) -> set[tuple[int, int, str, str]]:
        """Every hot cue the track's record has had: (pad, milliseconds, name, color)."""
        return {(r["pad"], r["ms"], r["name"], r["color"]) for r in self._db.execute(
            "SELECT pad, ms, name, color FROM cue_writes WHERE track_id = ?", (track_id,))}

    @_locked
    def removed_cues(self, track_id: int) -> list[float]:
        """Where each pick he deleted on this track was, so no later model puts it back."""
        return [r["seconds"] for r in self._db.execute(
            "SELECT seconds FROM cue_removals WHERE track_id = ? ORDER BY seconds", (track_id,))]

    @_locked
    def add_removed_cue(self, track_id: int, seconds: float) -> None:
        with self._db:
            self._db.execute("INSERT INTO cue_removals (track_id, seconds) VALUES (?, ?)",
                             (track_id, seconds))

    @_locked
    def forget_removed_cue(self, track_id: int, seconds: float) -> None:
        with self._db:
            self._db.execute("DELETE FROM cue_removals WHERE track_id = ? AND seconds = ?",
                             (track_id, seconds))

    # -- lyrics (R111) ---------------------------------------------------------
    # Kept in the record only, never in the music file.

    @_locked
    def save_lyrics(self, track_id: int, version: int, stretches, lines, checked: dict | None = None) -> None:
        """Where the vocals are ((start, end) seconds) and the lines sung (each with
        .start, .end, .text), made by lyrics version `version`."""
        with self._db:
            self._db.execute(
                "INSERT INTO lyrics (track_id, version, stretches, lines, checked) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(track_id) DO UPDATE SET version = excluded.version,"
                " stretches = excluded.stretches, lines = excluded.lines, checked = excluded.checked",
                (track_id, version, json.dumps([[a, b] for a, b in stretches]),
                 json.dumps([[l.start, l.end, l.text, [list(w) for w in getattr(l, "words", ())]]
                             for l in lines]),
                 json.dumps(checked) if checked is not None else None))

    @_locked
    def get_lyrics(self, track_id: int) -> dict | None:
        """{"vocals": [[start, end], ...], "lines": [[start, end, text, [[start, end, word],
        ...]], ...]}, or None."""
        r = self._db.execute("SELECT stretches, lines, checked FROM lyrics WHERE track_id = ?",
                             (track_id,)).fetchone()
        if r is None:
            return None
        return {"vocals": json.loads(r["stretches"]), "lines": json.loads(r["lines"]),
                "checked": json.loads(r["checked"]) if r["checked"] else None}

    @_locked
    def unchecked_lyrics(self) -> list[int]:
        """Tracks whose lines were kept without the published-lyrics check (site not reached)."""
        return [r["track_id"] for r in self._db.execute(
            "SELECT track_id FROM lyrics WHERE checked IS NULL AND lines != '[]' ORDER BY track_id DESC")]

    @_locked
    def lyrics_version(self, track_id: int) -> int:
        r = self._db.execute("SELECT version FROM lyrics WHERE track_id = ?", (track_id,)).fetchone()
        return 0 if r is None else r["version"]

    @_locked
    def lyrics_counts(self, version: int) -> tuple[int, int]:
        """(tracks with lyrics made by `version` or later, all tracks)."""
        done = self._db.execute("SELECT COUNT(*) FROM lyrics WHERE version >= ?", (version,)).fetchone()[0]
        total = self._db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        return done, total

    # -- loops ---------------------------------------------------------------
    # The saved loops the tool itself wrote into a track's file (R108). What a file holds
    # is read from the file; this is how the tool knows which of those are its own.

    @_locked
    def save_loops(self, track_id: int, loops: list[Loop]) -> None:
        with self._db:
            self._db.execute("DELETE FROM loops WHERE track_id = ?", (track_id,))
            self._db.executemany(
                "INSERT INTO loops (track_id, slot, start, stop, name) VALUES (?, ?, ?, ?, ?)",
                [(track_id, l.slot, l.start, l.end, l.name) for l in loops])

    @_locked
    def get_loops(self, track_id: int) -> list[Loop]:
        rows = self._db.execute(
            "SELECT slot, start, stop, name FROM loops WHERE track_id = ? ORDER BY slot", (track_id,))
        return [Loop(r["slot"], r["start"], r["stop"], r["name"]) for r in rows]

    # -- embeddings ----------------------------------------------------------

    @_locked
    def save_embedding(self, track_id: int, vec: np.ndarray) -> None:
        blob = np.asarray(vec, dtype=np.float32).tobytes()
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO embeddings VALUES (?, ?)", (track_id, blob))

    @_locked
    def get_embedding(self, track_id: int) -> np.ndarray:
        row = self._db.execute("SELECT vec FROM embeddings WHERE track_id = ?",
                               (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        return np.frombuffer(row["vec"], dtype=np.float32).copy()

    # -- tags ----------------------------------------------------------------

    @_locked
    def set_tags(self, track_id: int, words: set[str], energy: int, confirmed: bool) -> None:
        ids = dict(self._db.execute("SELECT word, id FROM words").fetchall())
        unknown = set(words) - ids.keys()
        if unknown:
            raise ValueError(f"not in vocabulary: {sorted(unknown)}")
        for group in self.scale_groups():
            clash = [w for w in group if w in words]
            if len(clash) > 1:
                raise ValueError(f"{' and '.join(clash)} are one scale: a track gets at most one")
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO tags VALUES (?, ?, ?)",
                             (track_id, energy, int(confirmed)))
            self._db.execute("DELETE FROM track_words WHERE track_id = ?", (track_id,))
            self._db.executemany("INSERT INTO track_words VALUES (?, ?)",
                                 [(track_id, ids[w]) for w in words])

    @_locked
    def _words_for(self, track_id: int) -> set[str]:
        rows = self._db.execute(
            "SELECT w.word FROM track_words tw JOIN words w ON w.id = tw.word_id"
            " WHERE tw.track_id = ?", (track_id,))
        return {r["word"] for r in rows}

    @_locked
    def get_tags(self, track_id: int) -> tuple[set[str], int, bool]:
        row = self._db.execute("SELECT energy, confirmed FROM tags WHERE track_id = ?",
                               (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        return self._words_for(track_id), row["energy"], bool(row["confirmed"])

    @_locked
    def all_embeddings(self) -> list[np.ndarray]:
        """Every stored track embedding, oldest track first."""
        rows = self._db.execute("SELECT vec FROM embeddings ORDER BY track_id").fetchall()
        return [np.frombuffer(r["vec"], dtype=np.float32).copy() for r in rows]

    @_locked
    def confirmed_examples(self) -> list[tuple[np.ndarray, set[str]]]:
        """(embedding, words) for every confirmed track that has an embedding."""
        rows = self._db.execute(
            "SELECT t.track_id, e.vec FROM tags t JOIN embeddings e ON e.track_id = t.track_id"
            " WHERE t.confirmed = 1 ORDER BY t.track_id").fetchall()
        return [(np.frombuffer(r["vec"], dtype=np.float32).copy(), self._words_for(r["track_id"]))
                for r in rows]

    # -- vocabulary ----------------------------------------------------------

    @_locked
    def tracks_with_word(self, word: str) -> list[int]:
        """Ids of the tracks tagged `word`, oldest first."""
        rows = self._db.execute(
            "SELECT tw.track_id FROM track_words tw JOIN words w ON w.id = tw.word_id"
            " WHERE w.word = ? ORDER BY tw.track_id", (word,))
        return [r["track_id"] for r in rows]

    @_locked
    def vocabulary(self) -> list[str]:
        return [r["word"] for r in self._db.execute("SELECT word FROM words ORDER BY id")]

    @_locked
    def prompts(self) -> dict[str, str]:
        """Word -> first-guess prompt, for the vocabulary words that have one."""
        rows = self._db.execute("SELECT word, prompt FROM words WHERE prompt IS NOT NULL"
                                " ORDER BY id")
        return {r["word"]: r["prompt"] for r in rows}

    @_locked
    def scale_groups(self) -> list[list[str]]:
        """One list per scale with two or more words in the vocabulary, lowest rank first.

        A scale left with one word is not a group: it constrains nothing.
        """
        rows = self._db.execute("SELECT word, scale FROM words WHERE scale IS NOT NULL"
                                " ORDER BY scale, scale_rank, id")
        scales: dict[str, list[str]] = {}
        for r in rows:
            scales.setdefault(r["scale"], []).append(r["word"])
        return [words for words in scales.values() if len(words) > 1]

    @_locked
    def add_word(self, word: str) -> None:
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO words (word) VALUES (?)", (word,))

    @_locked
    def rename_word(self, old: str, new: str) -> None:
        """Rename in place, so every track tagged `old` is now tagged `new`, and `new` keeps
        the word's prompt and scale."""
        if new in self.vocabulary():
            raise ValueError(f"{new!r} is already in the vocabulary")
        with self._db:
            cur = self._db.execute("UPDATE words SET word = ? WHERE word = ?", (new, old))
        if cur.rowcount == 0:
            raise KeyError(old)

    @_locked
    def remove_word(self, word: str) -> None:
        with self._db:
            self._db.execute("DELETE FROM words WHERE word = ?", (word,))

    # -- artwork -------------------------------------------------------------

    @_locked
    def set_art_source(self, track_id: int, source: str, cover_hash: str | None = None) -> None:
        """Where the track's cover came from, and for a cover the tool drew, the SHA-256 of
        the bytes it embedded. Any other source clears the hash."""
        if source not in ART_SOURCES:
            raise ValueError(f"art source must be one of {ART_SOURCES}, got {source!r}")
        if cover_hash is not None and source != "generated":
            raise ValueError("only a generated cover has a stored hash")
        with self._db:
            cur = self._db.execute(
                "UPDATE tracks SET art_source = ?, cover_hash = ? WHERE id = ?",
                (source, cover_hash, track_id))
        if cur.rowcount == 0:
            raise KeyError(track_id)

    @_locked
    def get_art_source(self, track_id: int) -> str | None:
        return self.get_track(track_id)["art_source"]

    # -- volume leveling -----------------------------------------------------

    @_locked
    def set_leveling(self, track_id: int, leveling: Leveling) -> None:
        """Record the loudness measured before leveling and the gain steps applied (0 when
        leveling was not applied)."""
        steps = leveling.steps if leveling.applied else 0
        with self._db:
            cur = self._db.execute(
                "UPDATE tracks SET gain_steps = ?, measured_lufs = ? WHERE id = ?",
                (steps, leveling.measured_lufs, track_id))
        if cur.rowcount == 0:
            raise KeyError(track_id)

    # -- file out of date ----------------------------------------------------

    @_locked
    def set_file_stale(self, track_id: int, stale: bool) -> None:
        """Mark that the track's file does not yet hold the words and energy stored here
        (a vocabulary change could not write it)."""
        with self._db:
            cur = self._db.execute("UPDATE tracks SET file_stale = ? WHERE id = ?",
                                   (int(stale), track_id))
        if cur.rowcount == 0:
            raise KeyError(track_id)
