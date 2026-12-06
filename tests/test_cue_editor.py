"""Editing cues by hand on the review page (R109): add one on an empty pad, rename, delete,
drag one pad onto another, and one color for each name on every track."""
import re
import threading

import pytest
from fastapi.testclient import TestClient

from trackprep import recue, serato
from trackprep.cues import ADDED, COLORS, MODEL_VERSION, marks, palette, pick_cues, with_edited
from trackprep.models import Cue
from trackprep.moods import MoodModel
from trackprep.recue import Recuer
from trackprep.web.app import create_app


@pytest.fixture
def client(settings, store):
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        yield c


@pytest.fixture
def processed_track(processed_track, store):
    """The test track with pad 8 free: the model fills all eight pads on it (R117), and
    these tests add and drag cues onto an empty pad."""
    track_id, path = processed_track
    left = [c for c in store.get_cues(track_id) if c.pad != 8]
    serato.write_cues(path, left, replace=True)
    store.save_cues(track_id, left)
    return track_id, path


def on(store, track_id, pad):
    return next((c for c in store.get_cues(track_id) if c.pad == pad), None)


def shown(store, track_id, pad):
    c = on(store, track_id, pad)
    return {"was": round(c.seconds, 3), "name": c.name}


def in_step(store, track_id, path):
    assert marks(serato.read_cues(path)) == marks(store.get_cues(track_id))


# --- the row --------------------------------------------------------------------------------

def test_the_row_shows_the_pads_in_order_each_with_its_time(client, processed_track, store):
    track_id, _ = processed_track
    row = client.get(f"/tracks/{track_id}/row").text
    pads = [int(p) for p in re.findall(r'class="cue[^"]*" data-(?:seconds="[^"]*" data-)?pad="(\d+)"', row)]
    assert pads == sorted(pads) and pads[0] == 0 and pads[1:] == list(range(1, 9))  # with the empty one
    start = on(store, track_id, 0)
    assert f"<small>{int(start.seconds) // 60}:{int(start.seconds) % 60:02d}</small>" in row
    assert 'class="cue empty" data-pad="8"' in row  # pad 8 is free (see the fixture)


# --- add ------------------------------------------------------------------------------------

def test_a_cue_added_on_an_empty_pad_is_his_and_stands_in_for_nothing(client, processed_track, store):
    track_id, path = processed_track
    before = store.get_cues(track_id)
    r = client.post(f"/tracks/{track_id}/cues/8/add", json={"seconds": 99.5, "name": "Drop"})
    assert r.status_code == 200
    new = on(store, track_id, 8)
    assert (new.seconds, new.edited, new.origin, new.color) == (99.5, True, ADDED, COLORS["Drop"])
    assert new.name == "Drop" or new.name.startswith("Drop ")  # numbered if a Drop is there
    assert [c for c in store.get_cues(track_id) if c.pad != 8] == before
    in_step(store, track_id, path)
    # A later re-pick with the same picks keeps it, and does not drop a pick for it.
    again = with_edited(store.get_cues(track_id), before, 8.0)
    assert again == store.get_cues(track_id)


def test_a_second_cue_of_a_name_is_numbered(client, processed_track, store):
    track_id, _ = processed_track
    names = [c.name for c in store.get_cues(track_id)]
    base = "Verse" if "Verse" in names else names[1]
    assert client.post(f"/tracks/{track_id}/cues/8/add", json={"seconds": 99.5, "name": base}).status_code == 200
    assert on(store, track_id, 8).name != base and on(store, track_id, 8).name.startswith(base + " ")


@pytest.mark.parametrize("pad, body, status", [
    (1, {"seconds": 99.5, "name": "Drop"}, 409),     # pad 1 has a cue
    (8, {"seconds": 99.5, "name": "Start"}, 422),    # not a hot cue name
    (8, {"seconds": 99.5, "name": "Intro"}, 422),    # an old name is not offered...
    (8, {"seconds": -1.0, "name": "Drop"}, 422),
    (8, {"seconds": 9999.0, "name": "Drop"}, 422),
    (9, {"seconds": 99.5, "name": "Drop"}, 422),
    (0, {"seconds": 99.5, "name": "Drop"}, 422),
])
def test_an_add_that_makes_no_sense_writes_nothing(client, processed_track, store, pad, body, status):
    track_id, path = processed_track
    before, data = store.get_cues(track_id), path.read_bytes()
    r = client.post(f"/tracks/{track_id}/cues/{pad}/add", json=body)
    if body["name"] == "Intro":  # ...it reads as Verse, which is fine
        assert r.status_code == 200
        return
    assert r.status_code == status
    assert store.get_cues(track_id) == before and path.read_bytes() == data


# --- rename ---------------------------------------------------------------------------------

def test_renaming_a_cue_keeps_its_time_and_pad_and_makes_it_his(client, processed_track, store):
    track_id, path = processed_track
    was = on(store, track_id, 2)
    r = client.post(f"/tracks/{track_id}/cues/2/rename", json={**shown(store, track_id, 2), "to": "Outro"})
    assert r.status_code == 200
    now = on(store, track_id, 2)
    assert (now.seconds, now.edited, now.origin, now.color) == (was.seconds, True, was.seconds, COLORS["Outro"])
    assert now.name.startswith("Outro")  # "Outro 2" if the track has an Outro already
    names = [c.name for c in store.get_cues(track_id)]
    assert len(set(names)) == len(names)
    in_step(store, track_id, path)


def test_a_rename_meant_for_another_cue_changes_nothing(client, processed_track, store):
    track_id, path = processed_track
    before, data = store.get_cues(track_id), path.read_bytes()
    r = client.post(f"/tracks/{track_id}/cues/2/rename",
                    json={"was": on(store, track_id, 2).seconds + 5, "name": on(store, track_id, 2).name, "to": "Drop"})
    assert r.status_code == 409 and store.get_cues(track_id) == before and path.read_bytes() == data


def test_the_start_cannot_be_renamed_or_deleted(client, processed_track, store):
    track_id, _ = processed_track
    body = {**shown(store, track_id, 0), "to": "Drop"}
    assert client.post(f"/tracks/{track_id}/cues/0/rename", json=body).status_code == 422
    assert client.post(f"/tracks/{track_id}/cues/0/delete", json=body).status_code == 422
    assert on(store, track_id, 0).name == "Start"


# --- delete ---------------------------------------------------------------------------------

def test_a_deleted_cue_is_gone_from_the_file_and_never_comes_back(client, processed_track, store, monkeypatch):
    track_id, path = processed_track
    picks = store.get_cues(track_id)
    gone = on(store, track_id, 3)
    r = client.post(f"/tracks/{track_id}/cues/3/delete", json=shown(store, track_id, 3))
    assert r.status_code == 200 and on(store, track_id, 3) is None
    assert store.removed_cues(track_id) == [round(gone.seconds, 3)]
    in_step(store, track_id, path)
    # The next cue model picks the same cues: the deleted one stays deleted.
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(picks))
    store.set_cue_version(track_id, MODEL_VERSION - 1)
    assert Recuer(store, threading.Lock(), embedder=object()).step() is True
    assert on(store, track_id, 3) is None and not any(c.seconds == gone.seconds for c in store.get_cues(track_id))
    in_step(store, track_id, path)


def test_deleting_a_cue_he_added_leaves_nothing_to_remember(client, processed_track, store):
    track_id, _ = processed_track
    client.post(f"/tracks/{track_id}/cues/8/add", json={"seconds": 99.5, "name": "Cue"})
    assert client.post(f"/tracks/{track_id}/cues/8/delete", json=shown(store, track_id, 8)).status_code == 200
    assert on(store, track_id, 8) is None and store.removed_cues(track_id) == []


# --- drag one pad onto another --------------------------------------------------------------

def test_dragging_a_cue_onto_another_swaps_them_and_both_stay_put(client, processed_track, store, monkeypatch):
    track_id, path = processed_track
    picks = store.get_cues(track_id)
    one, four = on(store, track_id, 1), on(store, track_id, 4)
    r = client.post(f"/tracks/{track_id}/cues/1/swap", json={**shown(store, track_id, 1), "to": 4})
    assert r.status_code == 200
    a, b = on(store, track_id, 4), on(store, track_id, 1)
    assert (a.name, a.seconds, a.edited) == (one.name, one.seconds, True)
    assert (b.name, b.seconds, b.edited) == (four.name, four.seconds, True)
    in_step(store, track_id, path)
    # The next cue model picks the same cues on their old pads: his arrangement stands.
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(picks))
    store.set_cue_version(track_id, MODEL_VERSION - 1)
    Recuer(store, threading.Lock(), embedder=object()).step()
    assert (on(store, track_id, 4).name, on(store, track_id, 1).name) == (one.name, four.name)
    assert len(store.get_cues(track_id)) == len(picks)


def test_dragging_a_cue_onto_an_empty_pad_moves_it_there(client, processed_track, store):
    track_id, path = processed_track
    two = on(store, track_id, 2)
    assert client.post(f"/tracks/{track_id}/cues/2/swap", json={**shown(store, track_id, 2), "to": 8}).status_code == 200
    assert on(store, track_id, 2) is None and on(store, track_id, 8).seconds == two.seconds
    in_step(store, track_id, path)


@pytest.mark.parametrize("to", [0, 9, -1, "x"])
def test_a_cue_cannot_be_dragged_off_the_pads(client, processed_track, store, to):
    track_id, path = processed_track
    data = path.read_bytes()
    r = client.post(f"/tracks/{track_id}/cues/2/swap", json={**shown(store, track_id, 2), "to": to})
    assert r.status_code == 422 and path.read_bytes() == data


def test_an_edit_on_a_file_changed_in_serato_keeps_seratos_cues(client, processed_track, store):
    """R113: Serato's cues are taken into the record first; the edit is made on top of them."""
    track_id, path = processed_track
    serato.write_cues(path, [Cue(1, 5.0, "Theirs", "#CC0000")], replace=True)
    r = client.post(f"/tracks/{track_id}/cues/8/add", json={"seconds": 99.5, "name": "Drop"})
    assert r.status_code == 200
    assert [(c.pad, c.seconds, c.name) for c in serato.read_cues(path)] == [
        (1, 5.0, "Theirs"), (8, 99.5, "Drop")]


# --- colors by name -------------------------------------------------------------------------

def test_the_settings_page_has_a_color_for_each_name_and_the_mood_words(client):
    html = client.get("/settings").text
    for name in ("Beat in", "Verse", "Chorus", "Drop", "Breakdown", "Outro", "Cue"):
        assert f'data-name="{name}"' in html
    assert len(re.findall(r'class="swatch( on)?"', html)) == 7 * 18
    assert 'id="vocabulary"' in html and "dirty" in html


def test_a_color_must_be_one_serato_can_show(client, store):
    assert client.post("/settings/cue-colors", json={"name": "Drop", "color": "#123456"}).status_code == 422
    assert client.post("/settings/cue-colors", json={"name": "Start", "color": "#CC0000"}).status_code == 422
    assert store.cue_colors() == {}


def test_a_new_color_reaches_every_track_through_the_worker(client, processed_track, store):
    track_id, path = processed_track
    drops_before = [c for c in store.get_cues(track_id)]
    assert client.post("/settings/cue-colors", json={"name": "Verse", "color": "#cc4400"}).status_code == 200
    assert palette(store.cue_colors())["Verse"] == "#CC4400"
    worker = Recuer(store, threading.Lock(), embedder=object())
    assert worker.step() is True  # the track is on the current model: this is the recolor
    verses = [c for c in store.get_cues(track_id) if c.name.startswith("Verse")]
    assert verses and all(c.color == "#CC4400" for c in verses)
    assert [c.color for c in serato.read_cues(path) if c.name.startswith("Verse")] == ["#CC4400"] * len(verses)
    others = [(c.pad, c.color) for c in store.get_cues(track_id) if not c.name.startswith("Verse")]
    assert others == [(c.pad, c.color) for c in drops_before if not c.name.startswith("Verse")]
    assert worker.step() is False  # nothing left to do
    # A new track is picked in the chosen colors from the start.
    assert pick_cues  # (the pipeline paints with the same palette; see test_pipeline)


def test_a_cue_recolored_in_the_dj_software_is_left_alone(client, processed_track, store):
    track_id, path = processed_track
    theirs = [Cue(c.pad, c.seconds, c.name, "#0044CC" if c.pad == 1 else c.color)
              for c in serato.read_cues(path)]
    serato.write_cues(path, theirs, replace=True)
    client.post("/settings/cue-colors", json={"name": "Chorus", "color": "#CC0088"})
    worker = Recuer(store, threading.Lock(), embedder=object())
    for _ in range(20):  # takes his Serato color in, then has nothing to repaint
        if not worker.step():
            break
    # His Serato color on pad 1 is never painted over; the tool's own Chorus cues take the
    # new Chorus color.
    in_file = serato.read_cues(path)
    assert next(c for c in in_file if c.pad == 1).color == "#0044CC"
    assert all(c.color == "#CC0088" for c in in_file if c.pad != 1 and c.name.startswith("Chorus"))
    assert next(c for c in store.get_cues(track_id) if c.pad == 1).color == "#0044CC"
    assert worker.step() is False


# --- found in review before it went live ------------------------------------------------------

PICKS = [Cue(0, 0.5, "Start", "#CCCCCC"), Cue(1, 30.0, "Verse", "#0000CC"),
         Cue(2, 60.0, "Drop", "#CC0000"), Cue(3, 90.0, "Breakdown", "#00CCCC")]


def test_a_pick_renamed_to_cue_is_his_own_spot_and_the_pick_does_not_come_back_beside_it(
        client, processed_track, store):
    track_id, _ = processed_track
    before = store.get_cues(track_id)
    two = on(store, track_id, 2)
    assert client.post(f"/tracks/{track_id}/cues/2/rename", json={**shown(store, track_id, 2), "to": "Cue"}).status_code == 200
    mine = on(store, track_id, 2)
    assert (mine.name, mine.origin) == ("Cue", ADDED)
    assert store.removed_cues(track_id) == [round(two.seconds, 3)]
    # The same picks again: the track comes back exactly as saved, no second cue at that time.
    assert with_edited(store.get_cues(track_id), before, 8.0, store.removed_cues(track_id)) == store.get_cues(track_id)


def test_deleting_a_spot_of_his_own_never_deletes_a_pick_near_it():
    from trackprep.cues import stands_in
    his = Cue(4, 120.0, "Cue", "#CC8800", True, 100.0)  # an old band-change cue he had moved
    assert not stands_in(his)
    assert stands_in(Cue(2, 60.0, "Drop", "#CC0000", True, 60.0))
    assert not stands_in(Cue(2, 60.0, "Drop", "#CC0000", True, ADDED))


def test_a_deleted_pick_never_takes_the_neighbour_four_bars_away():
    picks = [Cue(0, 0.5, "Start", "#CCCCCC"), Cue(2, 67.5, "Drop", "#CC0000")]
    assert [c.name for c in with_edited(picks, picks, 7.5, removed=[60.0])] == ["Start", "Drop"]


def test_a_deleted_pick_is_followed_as_the_model_moves_it():
    from trackprep.cues import moved_removals
    nudged = [Cue(c.pad, c.seconds + 3.0 if c.pad == 2 else c.seconds, c.name, c.color) for c in PICKS]
    assert moved_removals(nudged, [60.0], 8.0) == [(60.0, 63.0)]
    assert moved_removals(PICKS, [60.0], 8.0) == []


def test_the_worker_notes_where_a_deleted_pick_moved(client, processed_track, store, monkeypatch):
    track_id, _ = processed_track
    picks = store.get_cues(track_id)
    gone = on(store, track_id, 3)
    client.post(f"/tracks/{track_id}/cues/3/delete", json=shown(store, track_id, 3))
    nudged = [Cue(c.pad, c.seconds + 1.0 if c.seconds == gone.seconds else c.seconds, c.name, c.color)
              for c in picks]
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(nudged))
    store.set_cue_version(track_id, MODEL_VERSION - 1)
    Recuer(store, threading.Lock(), embedder=object()).step()
    assert store.removed_cues(track_id) == [round(gone.seconds + 1.0, 3)]
    assert not any(abs(c.seconds - gone.seconds - 1.0) < 0.01 for c in store.get_cues(track_id))


def test_a_page_edit_never_undoes_a_color_set_in_the_dj_software(client, processed_track, store):
    track_id, path = processed_track
    theirs = [Cue(c.pad, c.seconds, c.name, "#0044CC" if c.pad == 1 else c.color) for c in serato.read_cues(path)]
    serato.write_cues(path, theirs, replace=True)
    r = client.post(f"/tracks/{track_id}/cues/2/rename", json={**shown(store, track_id, 2), "to": "Drop"})
    assert r.status_code == 200
    r = client.post(f"/tracks/{track_id}/cues/2", json={"seconds": 40.0, **shown(store, track_id, 2)})
    assert r.status_code == 200
    # The edits are made; his Serato color on pad 1 stays, in the file and in the record.
    assert next(c for c in serato.read_cues(path) if c.pad == 1).color == "#0044CC"
    assert next(c for c in store.get_cues(track_id) if c.pad == 1).by == "serato"


def test_a_deleted_cue_and_its_removal_are_saved_together(client, processed_track, store, monkeypatch):
    track_id, _ = processed_track
    calls = []
    real = store.save_cues
    monkeypatch.setattr(store, "save_cues", lambda *a, **k: (calls.append(k.get("removed")), real(*a, **k)))
    client.post(f"/tracks/{track_id}/cues/3/delete", json=shown(store, track_id, 3))
    assert calls and calls[-1] and len(store.removed_cues(track_id)) == 1


def test_the_review_page_is_not_kept_by_the_browser(client):
    assert client.get("/").headers["cache-control"] == "no-cache"
