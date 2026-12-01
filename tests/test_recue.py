"""The background worker that keeps every track's cues on the current cue model."""
import threading

import pytest
from fastapi.testclient import TestClient

from trackprep import recue, serato
from trackprep.cues import MODEL_VERSION
from trackprep.models import Cue
from trackprep.moods import MoodModel
from trackprep.recue import Recuer
from trackprep.web.app import create_app

NEW = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 64.0, "Drop", "#CC0000"),
       Cue(3, 120.0, "Breakdown?", "#00CCCC")]


def marks(cues):
    return [(c.pad, round(c.seconds, 2), c.name) for c in cues]


@pytest.fixture
def worker(store, processed_track, monkeypatch):
    """A worker over one processed track whose cues are from an older model."""
    track_id, path = processed_track
    store.set_cue_version(track_id, 0)
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(NEW))
    return Recuer(store, threading.Lock(), embedder=object())


def test_a_new_track_is_already_on_the_current_model(store, processed_track):
    track_id, _ = processed_track
    assert store.get_track(track_id)["cue_version"] == MODEL_VERSION
    assert store.next_behind(MODEL_VERSION) is None
    assert store.cue_version_counts(MODEL_VERSION) == (1, 1)


def test_one_step_brings_one_track_up_to_date(worker, store, processed_track):
    track_id, path = processed_track
    assert worker.snapshot()["current"] == 0
    assert worker.step() is True
    assert marks(serato.read_cues(path)) == marks(NEW) == marks(store.get_cues(track_id))
    assert store.get_track(track_id)["cue_version"] == MODEL_VERSION
    assert any("Breakdown" in f for f in store.get_track(track_id)["flags"])
    snap = worker.snapshot()
    assert (snap["version"], snap["current"], snap["total"]) == (MODEL_VERSION, 1, 1)
    assert snap["updated"] == [(1, track_id)] and snap["doing"] is None
    assert worker.step() is False  # nothing left behind


def test_a_cue_placed_by_hand_stays_put(worker, store, processed_track):
    track_id, path = processed_track
    cues = store.get_cues(track_id)
    mine = Cue(2, 70.0, cues[1].name, cues[1].color, edited=True)
    cues[1] = mine
    serato.write_cues(path, cues, replace=True)
    store.save_cues(track_id, cues)
    worker.step()
    assert next(c for c in store.get_cues(track_id) if c.pad == 2) == mine
    assert marks(serato.read_cues(path)) == marks(store.get_cues(track_id))


def test_a_file_changed_in_other_software_is_left_alone(worker, store, processed_track):
    track_id, path = processed_track
    theirs = [Cue(1, 5.0, "Mine", "#CC0000")]
    serato.write_cues(path, theirs, replace=True)
    before = store.get_cues(track_id)
    assert worker.step() is True
    assert marks(serato.read_cues(path)) == marks(theirs)
    assert store.get_cues(track_id) == before
    assert store.get_track(track_id)["cue_version"] == MODEL_VERSION  # not tried for ever


def test_a_track_that_fails_is_skipped_not_retried_for_ever(worker, store, processed_track, monkeypatch):
    def boom(path, analysis, embedder):
        raise RuntimeError("no")
    monkeypatch.setattr(recue, "checked_cues", boom)
    assert worker.step() is True
    assert worker.step() is False
    assert store.get_track(processed_track[0])["cue_version"] == 0


def test_a_missing_file_does_not_stop_the_others(worker, store, processed_track):
    processed_track[1].unlink()
    assert worker.step() is True and worker.step() is False


def test_the_page_and_the_worker_share_one_lock_and_report_progress(settings, store, processed_track,
                                                                 monkeypatch):
    track_id, _ = processed_track
    store.set_cue_version(track_id, 0)
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(NEW))
    app = create_app(settings, store, MoodModel(), embedder=object())
    with TestClient(app, base_url="http://localhost") as client:
        assert 'class="cuerow behind"' in client.get("/").text
        before = client.get("/progress").json()["cues"]
        assert (before["current"], before["total"]) == (0, 1)
        assert app.state.recuer.step() is True
        after = client.get("/progress").json()["cues"]
        assert after["current"] == 1 and after["updated"] == [[1, track_id]]
        row = client.get(f"/tracks/{track_id}/row")
        assert row.status_code == 200 and "behind" not in row.text and ">D<" in row.text
    assert create_app(settings, store, MoodModel()).state.recuer is None  # pages only: no worker


def test_an_older_page_can_open_a_record_with_a_field_it_does_not_know(store, processed_track):
    import json
    track_id, _ = processed_track
    with store._db:
        data = json.loads(store._db.execute("SELECT analysis FROM tracks WHERE id = ?",
                                            (track_id,)).fetchone()["analysis"])
        data["something_newer"] = [1, 2, 3]
        store._db.execute("UPDATE tracks SET analysis = ? WHERE id = ?", (json.dumps(data), track_id))
    assert store.get_track(track_id)["analysis"].bpm == data["bpm"]
