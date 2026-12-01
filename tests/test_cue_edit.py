"""Moving a cue by hand on the review page: it is written into the file, kept through every
later re-pick, and never done over cues changed in other software (R93, R105)."""
import pytest
from fastapi.testclient import TestClient

from trackprep import cli, serato
from trackprep.cues import marks, with_edited
from trackprep.models import Cue
from trackprep.moods import MoodModel
from trackprep.web.app import create_app

GAP = 8.0  # four bars at 120 bpm


@pytest.fixture
def client(settings, store):
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        yield c


def move(client, store, track_id, pad, seconds):
    """Save a move the way the page does: saying which cue it was showing on that pad."""
    shown = next(c for c in store.get_cues(track_id) if c.pad == pad)
    return client.post(f"/tracks/{track_id}/cues/{pad}",
                       json={"seconds": seconds, "was": round(shown.seconds, 3), "name": shown.name})


# --- saving a move -------------------------------------------------------------------------

def test_moving_a_cue_writes_the_file_and_marks_it_as_placed_by_hand(client, processed_track, store):
    track_id, path = processed_track
    before = store.get_cues(track_id)
    was = next(c for c in before if c.pad == 2)
    r = move(client, store, track_id, 2, 33.5)
    assert r.status_code == 200 and f'id="track-{track_id}"' in r.text
    after = store.get_cues(track_id)
    assert marks(serato.read_cues(path)) == marks(after)
    moved = next(c for c in after if c.pad == 2)
    assert moved.seconds == 33.5 and moved.edited and moved.name == was.name
    assert moved.origin == was.seconds  # it remembers the pick it stands in for
    assert [c for c in after if c.pad != 2] == [c for c in before if c.pad != 2]
    assert 'class="cue mine"' in r.text  # the row shows which cue is his


def test_a_second_move_keeps_the_first_origin(client, processed_track, store):
    track_id, _ = processed_track
    origin = next(c for c in store.get_cues(track_id) if c.pad == 2).seconds
    assert move(client, store, track_id, 2, 33.5).status_code == 200
    assert move(client, store, track_id, 2, 90.0).status_code == 200
    again = next(c for c in store.get_cues(track_id) if c.pad == 2)
    assert again.seconds == 90.0 and again.origin == origin


def test_moving_an_unsure_cue_confirms_it(client, processed_track, store):
    from trackprep.flags import FLAG_UNSURE_CUES, UNSURE_CUES_START
    track_id, path = processed_track
    cues = store.get_cues(track_id)
    cues[1] = Cue(2, cues[1].seconds, cues[1].name + "?", cues[1].color)
    serato.write_cues(path, cues, replace=True)
    store.save_cues(track_id, cues)
    store.set_flags(track_id, [FLAG_UNSURE_CUES.format(names=cues[1].name[:-1])])
    assert move(client, store, track_id, 2, 40.0).status_code == 200
    assert not store.get_cues(track_id)[1].name.endswith("?")
    assert not any(f.startswith(UNSURE_CUES_START) for f in store.get_track(track_id)["flags"])


def test_a_save_meant_for_another_cue_moves_nothing(client, processed_track, store):
    """The page moves a cue by pad number. If the cue on that pad is no longer the one the
    page was showing (the worker re-picked the track, or another browser moved it), the
    move is refused and nothing is written."""
    track_id, path = processed_track
    before, in_file = store.get_cues(track_id), marks(serato.read_cues(path))
    shown = next(c for c in before if c.pad == 2)
    url = f"/tracks/{track_id}/cues/2"
    stale_name = client.post(url, json={"seconds": 33.5, "was": shown.seconds, "name": "Something Else"})
    stale_time = client.post(url, json={"seconds": 33.5, "was": shown.seconds + 4.0, "name": shown.name})
    for r in (stale_name, stale_time):
        assert r.status_code == 409 and "nothing was moved" in r.json()["detail"]
    assert client.post(url, json={"seconds": 33.5}).status_code == 422  # an old page cannot skip the check
    assert store.get_cues(track_id) == before and marks(serato.read_cues(path)) == in_file
    # A "?" on either side is not a different cue.
    assert client.post(url, json={"seconds": 33.5, "was": shown.seconds, "name": shown.name + "?"}).status_code == 200


def test_cues_changed_in_other_software_are_left_alone(client, processed_track, store):
    track_id, path = processed_track
    theirs = [Cue(1, 5.0, "Mine", "#CC0000")]
    serato.write_cues(path, theirs, replace=True)  # as if set in Serato
    r = move(client, store, track_id, 2, 33.5)
    assert r.status_code == 409 and "other software" in r.json()["detail"]
    assert marks(serato.read_cues(path)) == marks(theirs)


def test_a_cue_cannot_be_put_outside_the_track_or_on_an_empty_pad(client, processed_track, store):
    track_id, path = processed_track
    before = marks(serato.read_cues(path))
    for seconds in (-1.0, 99999.0):
        assert move(client, store, track_id, 2, seconds).status_code == 422
    kept = store.get_cues(track_id)[:3]
    store.save_cues(track_id, kept)
    body = {"seconds": 10.0, "was": 0.0, "name": "Start"}
    assert client.post(f"/tracks/{track_id}/cues/8", json=body).status_code == 404
    assert client.post("/tracks/999/cues/1", json=body).status_code == 404
    assert marks(serato.read_cues(path)) == before


def test_the_grid_route_gives_beats_and_bars(client, processed_track, store):
    track_id, _ = processed_track
    a = store.get_track(track_id)["analysis"]
    grid = client.get(f"/tracks/{track_id}/grid").json()
    assert grid["bpm"] == a.bpm and len(grid["beats"]) >= len(a.beats) and len(grid["bars"]) >= len(a.downbeats)


def test_each_row_carries_a_small_waveform(client, processed_track, store):
    track_id, _ = processed_track
    page = client.get("/").text
    a = store.get_track(track_id)["analysis"]
    assert 'class="wave"' in page
    bars = page.split('data-bars="')[1].split('"')[0]
    assert len(bars) == 4 * len(a.bar_levels) and set(bars) <= set("0123456789abcdef")


# --- a hand-placed cue through a re-pick ----------------------------------------------------

PICKS = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 28.0, "Verse", "#0000CC"),
         Cue(3, 56.0, "Chorus", "#CC00CC"), Cue(4, 196.0, "Outro", "#00CC00"),
         Cue(5, 84.0, "Break", "#0088CC"), Cue(6, 112.0, "Chorus 2", "#CC00CC"),
         Cue(7, 140.0, "Bridge", "#0088CC"), Cue(8, 168.0, "Verse 2", "#0000CC")]


def moved(picks, pad, seconds):
    """`picks` as the store holds them after he moves the cue on `pad` to `seconds`."""
    return [Cue(c.pad, seconds, c.name.removesuffix("?"), c.color, True, c.seconds) if c.pad == pad else c
            for c in picks]


@pytest.mark.parametrize("pad, seconds", [(2, 30.0), (2, 29.0), (2, 44.0), (5, 2.0), (1, 12.0), (4, 150.0)])
def test_with_the_same_picks_a_track_with_a_moved_cue_comes_back_exactly_as_saved(pad, seconds):
    saved = moved(PICKS, pad, seconds)
    assert with_edited(saved, list(PICKS), GAP) == saved


def test_moving_two_cues_close_together_still_costs_nothing_else():
    saved = moved(moved(PICKS, 2, 30.0), 3, 34.0)  # his Verse and Chorus now four seconds apart
    assert with_edited(saved, list(PICKS), GAP) == saved


def test_a_cue_moved_a_long_way_does_not_get_a_twin_at_the_old_spot():
    saved = moved(PICKS, 5, 2.0)  # the Break, moved 82 seconds
    again = with_edited(saved, list(PICKS), GAP)
    assert [c.name for c in again].count("Break") == 1
    assert next(c for c in again if c.name == "Break").seconds == 2.0
    assert len(again) == 8


def test_cues_near_his_are_not_dropped_and_no_pad_moves():
    saved = moved(PICKS, 2, 3.0)  # his Verse now sits 3 seconds from Start
    again = with_edited(saved, list(PICKS), GAP)
    assert [(c.pad, c.name) for c in again] == [(c.pad, c.name) for c in PICKS]


def test_when_the_model_renumbers_his_cue_takes_the_new_name_and_pad():
    saved = moved(PICKS, 6, 118.0)  # his Chorus 2
    # A new model drops Start from the pads, calls that section "Drop", and re-deals the pads.
    new = [Cue(1, 28.0, "Verse", "#0000CC"), Cue(2, 112.5, "Drop", "#CC0000"),
           Cue(3, 196.0, "Outro", "#00CC00"), Cue(4, 56.0, "Chorus", "#CC00CC")]
    again = with_edited(saved, new, GAP)
    his = next(c for c in again if c.edited)
    assert (his.pad, his.name, his.color, his.seconds) == (2, "Drop", "#CC0000", 118.0)
    assert his.origin == 112.5  # it follows the pick it stands in for
    assert [c.name for c in again] == ["Verse", "Drop", "Outro", "Chorus"]  # no name twice


def test_his_cue_never_regains_a_question_mark():
    saved = moved(PICKS, 3, 60.0)
    new = [Cue(c.pad, c.seconds, c.name + "?", c.color) if c.pad == 3 else c for c in PICKS]
    assert next(c for c in with_edited(saved, new, GAP) if c.pad == 3).name == "Chorus"


def test_his_cue_is_kept_when_the_model_no_longer_picks_anything_there():
    saved = moved(PICKS, 7, 141.0)  # the Bridge
    new = [c for c in PICKS if c.pad != 7][:6] + [Cue(7, 100.0, "Drop", "#CC0000")]
    again = with_edited(saved, new, GAP)
    his = next(c for c in again if c.edited)
    assert (his.pad, his.name, his.seconds) == (7, "Bridge", 141.0)
    # The pick the model gave pad 7 is not lost: it moves to the free pad.
    assert next(c for c in again if c.name == "Drop").pad == 8
    assert len({c.pad for c in again}) == len(again)


def test_a_moved_start_stands_in_for_start_wherever_the_model_puts_it():
    saved = moved(PICKS, 1, 54.0)
    new = [Cue(0, 0.0, "Start", "#CCCCCC")] + [Cue(c.pad - 1, c.seconds, c.name, c.color) for c in PICKS[1:]]
    again = with_edited(saved, new, GAP)
    starts = [c for c in again if c.name == "Start"]
    assert len(starts) == 1 and (starts[0].pad, starts[0].seconds, starts[0].edited) == (0, 54.0, True)


def test_a_cue_moved_before_origins_were_kept_is_matched_by_name():
    saved = [Cue(c.pad, 31.0, c.name, c.color, True) if c.pad == 2 else c for c in PICKS]  # no origin
    again = with_edited(saved, list(PICKS), GAP)
    assert [(c.pad, c.name) for c in again] == [(c.pad, c.name) for c in PICKS]
    his = next(c for c in again if c.pad == 2)
    assert his.seconds == 31.0 and his.edited and his.origin == 28.0  # and now it has one


def test_nothing_placed_by_hand_means_the_new_picks_as_they_are():
    assert with_edited(list(PICKS), PICKS[:3], GAP) == PICKS[:3]


def test_marks_leave_out_what_is_not_a_hot_cue():
    assert marks([Cue(0, 1.0, "Start", "#CCCCCC"), Cue(2, 9.004, "Drop", "#CC0000")]) == [(2, 9.0, "Drop")]


def test_choosing_cues_again_keeps_a_cue_placed_by_hand(client, processed_track, store, settings,
                                                        monkeypatch):
    track_id, path = processed_track
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    assert move(client, store, track_id, 2, 33.5).status_code == 200
    saved = store.get_cues(track_id)
    monkeypatch.setattr(cli, "_mood_parts", lambda store: (object(), None))
    assert cli.main(["rewrite-cues", str(path), "--repick", "--replace", "--yes"]) == 0
    assert store.get_cues(track_id) == saved  # the whole track, exactly as he left it
    assert marks(serato.read_cues(path)) == marks(saved)
