"""Date added and the review page's sort and mood filter (R116)."""
import os
import re
import shutil
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from trackprep import added
from trackprep.moods import MoodModel
from trackprep.web.app import create_app, sort_rows


@pytest.fixture
def client(settings, store):
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        yield c


def _order(html):
    return [int(n) for n in re.findall(r'<li class="track[^"]*" id="track-(\d+)"', html)]


def test_a_new_track_gets_the_time_it_was_added(make_stored_track, store):
    before = datetime.now().replace(microsecond=0)
    t = make_stored_track()
    when = datetime.fromisoformat(store.get_track(t["id"])["added"])
    assert before <= when <= datetime.now()


def test_backfill_takes_the_date_from_the_original_and_never_changes_a_set_one(
        make_stored_track, store, settings):
    t = make_stored_track()
    store._db.execute("UPDATE tracks SET added = NULL WHERE id = ?", (t["id"],))
    store._db.commit()
    # Its original, in Originals, is a byte-for-byte copy of what came in.
    original = settings.originals / "came in.mp3"
    shutil.copyfile(t["path"], original)
    store._db.execute("UPDATE tracks SET file_hash = ? WHERE id = ?",
                      (added._sha256(original), t["id"]))
    store._db.commit()
    assert added.backfill(store, settings.originals) == 1
    assert store.get_track(t["id"])["added"] == added.created(original)
    store.set_added(t["id"], "2000-01-01T00:00:00")  # already set: left alone
    assert store.get_track(t["id"])["added"] == added.created(original)
    assert added.backfill(store, settings.originals) == 0


def test_backfill_falls_back_on_the_tracks_own_file(make_stored_track, store, settings):
    t = make_stored_track()
    store._db.execute("UPDATE tracks SET added = NULL WHERE id = ?", (t["id"],))
    store._db.commit()
    assert added.backfill(store, settings.originals) == 1
    assert store.get_track(t["id"])["added"] == added.created(t["path"])


def _row(i, added_at, bpm, camelot, energy, artist):
    return {"id": i, "added": added_at, "bpm": bpm, "camelot": camelot, "energy": energy,
            "artist": artist, "title": "t"}


ROWS = [_row(1, "2026-12-01T10:00:00", 124, "8A", 3, "bravo"),
        _row(2, None, 120, None, 7, "Alpha"),
        _row(3, "2026-12-03T10:00:00", 128, "12B", 5, "charlie"),
        _row(4, "2026-12-02T10:00:00", 0, "1B", 9, "delta")]


@pytest.mark.parametrize("sort, ids", [
    ("new", [3, 4, 1, 2]),      # newest first, no date last
    ("old", [1, 4, 3, 2]),
    ("bpm", [2, 1, 3, 4]),      # slowest first, unknown tempo last
    ("key", [4, 1, 3, 2]),      # round the wheel, no key last
    ("energy", [4, 2, 3, 1]),   # highest first
    ("name", [2, 1, 3, 4]),     # artist, ignoring case
])
def test_sort_rows(sort, ids):
    assert [r["id"] for r in sort_rows(ROWS, sort)] == ids


def test_page_sorts_and_filters_by_mood(client, make_stored_track, store):
    a = make_stored_track("Zed", "One", words=["chill"], energy=2)
    b = make_stored_track("Abe", "Two", words=["dirty"], energy=8)
    c = make_stored_track("Moe", "Three", words=["chill", "dirty"], energy=5)
    page = client.get("/").text
    assert _order(page) == [c["id"], b["id"], a["id"]]
    assert "added " in page and ">Name<" in page
    assert _order(client.get("/?sort=name").text) == [b["id"], c["id"], a["id"]]
    assert _order(client.get("/?sort=energy").text) == [b["id"], c["id"], a["id"]]
    chill = client.get("/?word=chill&sort=old").text
    assert _order(chill) == [a["id"], c["id"]]
    # The other links keep the order and the mood picked.
    assert 'href="/?show=flagged&amp;sort=old&amp;word=chill"' in chill
    assert client.get("/?sort=nonsense").status_code == 422
