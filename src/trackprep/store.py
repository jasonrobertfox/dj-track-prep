"""SQLite store: tracks, cues, embeddings, tags, vocabulary."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

import numpy as np

from trackprep.config import DEFAULT_VOCABULARY
from trackprep.models import Analysis, Cue, Section, TrackName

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
    art_source TEXT
);
CREATE TABLE IF NOT EXISTS cues (
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    pad INTEGER NOT NULL,
    seconds REAL NOT NULL,
    name TEXT NOT NULL,
    color TEXT NOT NULL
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
    word TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS track_words (
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    PRIMARY KEY (track_id, word_id)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _analysis_from_json(text: str) -> Analysis:
    d = json.loads(text)
    d["sections"] = [Section(**s) for s in d["sections"]]
    d["energy_curve"] = [tuple(point) for point in d["energy_curve"]]
    return Analysis(**d)


class Store:
    def __init__(self, db_path: Path):
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        with self._db:
            self._db.executescript(_SCHEMA)
            seeded = self._db.execute("SELECT 1 FROM meta WHERE key = 'vocab_seeded'").fetchone()
            if not seeded:
                self._db.executemany("INSERT OR IGNORE INTO words (word) VALUES (?)",
                                     [(w,) for w in DEFAULT_VOCABULARY])
                self._db.execute("INSERT INTO meta VALUES ('vocab_seeded', '1')")

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- tracks --------------------------------------------------------------

    def add_track(self, file_hash: str, path: Path, name: TrackName, analysis: Analysis) -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO tracks (file_hash, path, artist, title, version, analysis)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (file_hash, str(path), name.artist, name.title, name.version,
                 json.dumps(asdict(analysis))))
        return cur.lastrowid

    def _row_to_track(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "file_hash": row["file_hash"],
            "path": Path(row["path"]),
            "name": TrackName(row["artist"], row["title"], row["version"]),
            "analysis": _analysis_from_json(row["analysis"]),
            "art_source": row["art_source"],
        }

    def get_track(self, track_id: int) -> dict:
        row = self._db.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        return self._row_to_track(row)

    def find_by_hash(self, file_hash: str) -> int | None:
        row = self._db.execute("SELECT id FROM tracks WHERE file_hash = ?", (file_hash,)).fetchone()
        return None if row is None else row["id"]

    def delete_track(self, track_id: int) -> None:
        """Remove a track with its cues, embedding, tags and art source. Vocabulary stays."""
        with self._db:
            cur = self._db.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
        if cur.rowcount == 0:
            raise KeyError(track_id)

    def recent_tracks(self, limit: int = 100) -> list[dict]:
        rows = self._db.execute("SELECT * FROM tracks ORDER BY id DESC LIMIT ?", (limit,))
        return [self._row_to_track(r) for r in rows]

    # -- cues ----------------------------------------------------------------

    def save_cues(self, track_id: int, cues: list[Cue]) -> None:
        with self._db:
            self._db.execute("DELETE FROM cues WHERE track_id = ?", (track_id,))
            self._db.executemany(
                "INSERT INTO cues VALUES (?, ?, ?, ?, ?)",
                [(track_id, c.pad, c.seconds, c.name, c.color) for c in cues])

    def get_cues(self, track_id: int) -> list[Cue]:
        rows = self._db.execute(
            "SELECT pad, seconds, name, color FROM cues WHERE track_id = ? ORDER BY pad",
            (track_id,))
        return [Cue(r["pad"], r["seconds"], r["name"], r["color"]) for r in rows]

    # -- embeddings ----------------------------------------------------------

    def save_embedding(self, track_id: int, vec: np.ndarray) -> None:
        blob = np.asarray(vec, dtype=np.float32).tobytes()
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO embeddings VALUES (?, ?)", (track_id, blob))

    def get_embedding(self, track_id: int) -> np.ndarray:
        row = self._db.execute("SELECT vec FROM embeddings WHERE track_id = ?",
                               (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        return np.frombuffer(row["vec"], dtype=np.float32).copy()

    # -- tags ----------------------------------------------------------------

    def set_tags(self, track_id: int, words: set[str], energy: int, confirmed: bool) -> None:
        ids = dict(self._db.execute("SELECT word, id FROM words").fetchall())
        unknown = set(words) - ids.keys()
        if unknown:
            raise ValueError(f"not in vocabulary: {sorted(unknown)}")
        if {"dirty", "filthy"} <= set(words):
            raise ValueError("dirty and filthy are one scale: a track gets one or neither")
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO tags VALUES (?, ?, ?)",
                             (track_id, energy, int(confirmed)))
            self._db.execute("DELETE FROM track_words WHERE track_id = ?", (track_id,))
            self._db.executemany("INSERT INTO track_words VALUES (?, ?)",
                                 [(track_id, ids[w]) for w in words])

    def _words_for(self, track_id: int) -> set[str]:
        rows = self._db.execute(
            "SELECT w.word FROM track_words tw JOIN words w ON w.id = tw.word_id"
            " WHERE tw.track_id = ?", (track_id,))
        return {r["word"] for r in rows}

    def get_tags(self, track_id: int) -> tuple[set[str], int, bool]:
        row = self._db.execute("SELECT energy, confirmed FROM tags WHERE track_id = ?",
                               (track_id,)).fetchone()
        if row is None:
            raise KeyError(track_id)
        return self._words_for(track_id), row["energy"], bool(row["confirmed"])

    def confirmed_examples(self) -> list[tuple[np.ndarray, set[str]]]:
        """(embedding, words) for every confirmed track that has an embedding."""
        rows = self._db.execute(
            "SELECT t.track_id, e.vec FROM tags t JOIN embeddings e ON e.track_id = t.track_id"
            " WHERE t.confirmed = 1 ORDER BY t.track_id").fetchall()
        return [(np.frombuffer(r["vec"], dtype=np.float32).copy(), self._words_for(r["track_id"]))
                for r in rows]

    # -- vocabulary ----------------------------------------------------------

    def vocabulary(self) -> list[str]:
        return [r["word"] for r in self._db.execute("SELECT word FROM words ORDER BY id")]

    def add_word(self, word: str) -> None:
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO words (word) VALUES (?)", (word,))

    def rename_word(self, old: str, new: str) -> None:
        """Rename in place, so every track tagged `old` is now tagged `new`."""
        if new in self.vocabulary():
            raise ValueError(f"{new!r} is already in the vocabulary")
        with self._db:
            cur = self._db.execute("UPDATE words SET word = ? WHERE word = ?", (new, old))
        if cur.rowcount == 0:
            raise KeyError(old)

    def remove_word(self, word: str) -> None:
        with self._db:
            self._db.execute("DELETE FROM words WHERE word = ?", (word,))

    # -- artwork -------------------------------------------------------------

    def set_art_source(self, track_id: int, source: str) -> None:
        if source not in ART_SOURCES:
            raise ValueError(f"art source must be one of {ART_SOURCES}, got {source!r}")
        with self._db:
            cur = self._db.execute("UPDATE tracks SET art_source = ? WHERE id = ?",
                                   (source, track_id))
        if cur.rowcount == 0:
            raise KeyError(track_id)

    def get_art_source(self, track_id: int) -> str | None:
        return self.get_track(track_id)["art_source"]
