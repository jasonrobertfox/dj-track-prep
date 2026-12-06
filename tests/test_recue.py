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

NEW = [Cue(0, 0.0, "Start", "#CCCCCC"), Cue(1, 64.0, "Drop", "#CC0000"),
       Cue(2, 120.0, "Breakdown?", "#00CCCC")]


def marks(cues):
    """The hot cues only: the start marker (pad 0) is in the record, not in the file."""
    return [(c.pad, round(c.seconds, 2), c.name) for c in cues if c.pad]


def test_a_track_with_a_moved_cue_is_not_rewritten_when_the_picks_are_the_same(store, processed_track,
                                                                             monkeypatch):
    """The no-op the audit asked for: same model, same picks, a hand-placed cue on the
    track. The worker must leave the file untouched and the store as it is."""
    import os
    track_id, path = processed_track
    picks = store.get_cues(track_id)
    pick = next(c for c in picks if c.pad == 2)
    his = Cue(2, pick.seconds + 3.0, pick.name, pick.color, True, pick.seconds)
    saved = [his if c.pad == 2 else c for c in picks]
    serato.write_cues(path, saved, replace=True)
    store.save_cues(track_id, saved)
    store.set_cue_version(track_id, 0)
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(picks))
    stamp = os.stat(path).st_mtime_ns
    assert Recuer(store, threading.Lock(), embedder=object()).step() is True
    assert os.stat(path).st_mtime_ns == stamp and store.get_cues(track_id) == saved
    assert store.get_track(track_id)["cue_version"] == MODEL_VERSION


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
    assert cues[1].pad == 1
    mine = Cue(1, 70.0, cues[1].name, cues[1].color, edited=True, origin=64.0)  # NEW's Drop
    cues[1] = mine
    serato.write_cues(path, cues, replace=True)
    store.save_cues(track_id, cues)
    worker.step()
    his = next(c for c in store.get_cues(track_id) if c.edited)
    # Exactly as he left it (R109): his time, his pad, his name. The pick it came from, NEW's
    # Drop, is not shown a second time.
    assert (his.seconds, his.name, his.pad) == (70.0, cues[1].name, 1)
    assert "Drop" not in [c.name for c in store.get_cues(track_id)]
    assert marks(serato.read_cues(path)) == marks(store.get_cues(track_id))


def test_a_track_from_the_model_with_start_on_pad_one_loses_only_that_pad(store, processed_track,
                                                                         monkeypatch):
    """The move to cue model 2: a track saved with Start as hot cue 1 comes out with the
    start as its own marker, the same cues one pad down, and nothing else changed."""
    track_id, path = processed_track
    v2 = [c for c in store.get_cues(track_id) if c.pad < 8]  # one pad free to move down into
    v1 = [Cue(c.pad + 1, c.seconds, c.name, c.color) for c in v2]
    serato.write_cues(path, v1, replace=True)
    store.save_cues(track_id, v1)
    store.set_cue_version(track_id, MODEL_VERSION - 1)
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(v2))
    assert Recuer(store, threading.Lock(), embedder=object()).step() is True
    assert store.get_cues(track_id) == v2
    assert marks(serato.read_cues(path)) == marks(v2)
    assert "Start" not in [c.name for c in serato.read_cues(path)]


def test_a_write_that_stopped_before_the_record_was_saved_is_finished(worker, store, processed_track):
    """The file already holds exactly the cues the worker is about to write, and the record
    is still the old one: that is its own write from a run that was stopped. It saves the
    record and does not call its own cues someone else's."""
    import os
    track_id, path = processed_track
    serato.write_cues(path, NEW, replace=True)
    stamp = os.stat(path).st_mtime_ns
    assert worker.step() is True
    assert store.get_cues(track_id) == [
        Cue(c.pad, c.seconds, c.name, c.color) for c in NEW]
    assert os.stat(path).st_mtime_ns == stamp  # nothing to write again


def test_a_track_with_no_start_tag_gets_one_and_nothing_else_changes(store, processed_track,
                                                                     monkeypatch):
    """How the tag reaches tracks processed before it existed (R107): the worker visits
    every track once. Same picks, so only the tag is written."""
    from mutagen.id3 import ID3
    from trackprep.tags import read_start
    track_id, path = processed_track
    tags = ID3(path)
    tags.delall("TXXX:TRACKPREP_START")
    tags.save(path)
    saved, hot = store.get_cues(track_id), serato.read_cues(path)
    assert read_start(path) is None
    store.set_cue_version(track_id, MODEL_VERSION - 1)
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(saved))
    assert Recuer(store, threading.Lock(), embedder=object()).step() is True
    assert read_start(path) == saved[0].seconds
    assert serato.read_cues(path) == hot and store.get_cues(track_id) == saved
    assert store.get_track(track_id)["cue_version"] == MODEL_VERSION


def test_cues_changed_in_serato_are_kept_through_a_re_pick(worker, store, processed_track):
    """R113: his Serato cue is taken in and kept exactly; the cues he took off there do not
    come back; the new model's own picks fill the other pads."""
    track_id, path = processed_track
    theirs = [Cue(1, 5.0, "Mine", "#CC0000")]
    serato.write_cues(path, theirs, replace=True)
    assert worker.step() is True
    now = store.get_cues(track_id)
    mine = next(c for c in now if c.pad == 1)
    assert (mine.seconds, mine.name, mine.color, mine.by) == (5.0, "Mine", "#CC0000", "serato")
    assert marks(serato.read_cues(path)) == marks(now)
    assert not any(abs(c.seconds - 28.0) < 0.5 for c in now if c.pad >= 1)  # his deletions stand
    assert store.get_track(track_id)["cue_version"] == MODEL_VERSION


def test_a_track_that_fails_is_skipped_not_retried_for_ever(worker, store, processed_track, monkeypatch):
    def boom(path, analysis, embedder):
        raise RuntimeError("no")
    monkeypatch.setattr(recue, "checked_cues", boom)
    assert worker.step() is True
    assert worker.step() is False
    assert store.get_track(processed_track[0])["cue_version"] == 0


def test_a_file_in_use_is_tried_again_later_not_passed_over(worker, store, processed_track,
                                                            monkeypatch):
    """On Windows a file that is open elsewhere cannot be swapped. Nothing was written, so
    the track is left for a few minutes and then done, without waiting for a restart."""
    track_id, path = processed_track
    real = serato.write_cues

    def busy(*args, **kwargs):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(recue.serato, "write_cues", busy)
    before = path.read_bytes()
    assert worker.step() is True
    assert path.read_bytes() == before and store.get_track(track_id)["cue_version"] == 0
    assert worker.step() is False  # nothing else to do while it waits
    monkeypatch.setattr(recue.serato, "write_cues", real)
    clock = recue.time.monotonic()
    monkeypatch.setattr(recue.time, "monotonic", lambda: clock + recue.RETRY_SECONDS + 1)
    assert worker.step() is True
    assert store.get_track(track_id)["cue_version"] == MODEL_VERSION
    assert marks(serato.read_cues(path)) == marks(NEW)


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


def test_the_worker_brings_cue_flags_up_to_the_current_rules(store, processed_track):
    """R117: the flags follow the cues the track has, without a re-pick; a confirmed track
    keeps the flags it has."""
    from trackprep.agreement import cue_flags
    track_id, _ = processed_track
    t = store.get_track(track_id)
    want = cue_flags(store.get_cues(track_id), t["analysis"].bpm)
    store.set_flags(track_id, ["Cues marked ? are a guess; nothing else heard a change there: Old."])
    worker = Recuer(store, threading.Lock(), embedder=object())
    assert worker._flag_one(set()) is True
    assert store.get_track(track_id)["flags"] == want
    assert worker._flag_one(set()) is False  # once a run


def test_a_confirmed_track_keeps_its_flags(store, processed_track):
    track_id, _ = processed_track
    words, energy, _ = store.get_tags(track_id)
    store.set_tags(track_id, words, energy, confirmed=True)
    store.set_flags(track_id, ["Cues marked ? are a guess; nothing else heard a change there: Old."])
    assert Recuer(store, threading.Lock(), embedder=object())._flag_one(set()) is False
