"""Moving a cue by hand on the review page: it is written into the file, kept through a
re-pick, and never done over cues changed in other software."""
import pytest
from fastapi.testclient import TestClient

from trackprep import cli, serato
from trackprep.cues import with_edited
from trackprep.models import Cue
from trackprep.moods import MoodModel
from trackprep.web.app import create_app


@pytest.fixture
def client(settings, store):
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        yield c


def marks(cues):
    return [(c.pad, round(c.seconds, 2), c.name) for c in cues]


def test_moving_a_cue_writes_the_file_and_marks_it_as_placed_by_hand(client, processed_track, store):
    track_id, path = processed_track
    before = store.get_cues(track_id)
    r = client.post(f"/tracks/{track_id}/cues/2", json={"seconds": 33.5})
    assert r.status_code == 200 and f'id="track-{track_id}"' in r.text
    after = store.get_cues(track_id)
    assert marks(serato.read_cues(path)) == marks(after)
    moved = next(c for c in after if c.pad == 2)
    assert moved.seconds == 33.5 and moved.edited and moved.name == before[1].name
    assert [c for c in after if c.pad != 2] == [c for c in before if c.pad != 2]
    assert 'class="cue mine"' in r.text  # the row shows which cue is his


def test_moving_an_unsure_cue_confirms_it(client, processed_track, store):
    from trackprep.flags import FLAG_UNSURE_CUES, UNSURE_CUES_START
    track_id, path = processed_track
    cues = store.get_cues(track_id)
    cues[1] = Cue(2, cues[1].seconds, cues[1].name + "?", cues[1].color)
    serato.write_cues(path, cues, replace=True)
    store.save_cues(track_id, cues)
    store.set_flags(track_id, [FLAG_UNSURE_CUES.format(names=cues[1].name[:-1])])
    assert client.post(f"/tracks/{track_id}/cues/2", json={"seconds": 40.0}).status_code == 200
    assert not store.get_cues(track_id)[1].name.endswith("?")
    assert not any(f.startswith(UNSURE_CUES_START) for f in store.get_track(track_id)["flags"])


def test_cues_changed_in_other_software_are_left_alone(client, processed_track, store):
    track_id, path = processed_track
    theirs = [Cue(1, 5.0, "Mine", "#CC0000")]
    serato.write_cues(path, theirs, replace=True)  # as if set in Serato
    r = client.post(f"/tracks/{track_id}/cues/2", json={"seconds": 33.5})
    assert r.status_code == 409 and "other software" in r.json()["detail"]
    assert marks(serato.read_cues(path)) == marks(theirs)


def test_a_cue_cannot_be_put_outside_the_track_or_on_an_empty_pad(client, processed_track, store):
    track_id, path = processed_track
    before = marks(serato.read_cues(path))
    for seconds in (-1.0, 99999.0):
        assert client.post(f"/tracks/{track_id}/cues/2", json={"seconds": seconds}).status_code == 422
    store.save_cues(track_id, store.get_cues(track_id)[:3])
    assert client.post(f"/tracks/{track_id}/cues/8", json={"seconds": 10.0}).status_code == 404
    assert client.post("/tracks/999/cues/1", json={"seconds": 10.0}).status_code == 404
    assert marks(serato.read_cues(path)) == before


def test_the_grid_route_gives_beats_and_bars(client, processed_track, store):
    track_id, _ = processed_track
    a = store.get_track(track_id)["analysis"]
    grid = client.get(f"/tracks/{track_id}/grid").json()
    assert grid["bpm"] == a.bpm and len(grid["beats"]) == len(a.beats) and len(grid["bars"]) == len(a.downbeats)


def test_new_picks_go_around_a_cue_placed_by_hand():
    old = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(3, 70.0, "Drop", "#CC0000", edited=True)]
    new = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 30.0, "Breakdown", "#00CCCC"),
           Cue(3, 66.0, "Drop", "#CC0000"), Cue(4, 200.0, "Outro", "#00CC00")]
    assert with_edited(old, new, min_gap=8.0) == [
        Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 30.0, "Breakdown", "#00CCCC"),
        Cue(3, 70.0, "Drop", "#CC0000", edited=True), Cue(4, 200.0, "Outro", "#00CC00")]
    assert with_edited([c for c in old if not c.edited], new, 8.0) == new


def test_choosing_cues_again_keeps_a_cue_placed_by_hand(client, processed_track, store, settings,
                                                        monkeypatch):
    track_id, path = processed_track
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    assert client.post(f"/tracks/{track_id}/cues/2", json={"seconds": 33.5}).status_code == 200
    monkeypatch.setattr(cli, "_mood_parts", lambda store: (object(), None))
    assert cli.main(["rewrite-cues", str(path), "--repick", "--replace", "--yes"]) == 0
    kept = next(c for c in store.get_cues(track_id) if c.pad == 2)
    assert kept.seconds == 33.5 and kept.edited
    assert marks(serato.read_cues(path)) == marks(store.get_cues(track_id))


def test_each_row_carries_a_small_waveform(client, processed_track, store):
    track_id, _ = processed_track
    page = client.get("/").text
    a = store.get_track(track_id)["analysis"]
    assert 'class="wave"' in page
    bars = page.split('data-bars="')[1].split('"')[0]
    assert len(bars) == 4 * len(a.bar_levels) and set(bars) <= set("0123456789abcdef")
