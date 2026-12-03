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
    i = next(i for i, c in enumerate(cues) if c.pad == 2)
    cues[i] = Cue(2, cues[i].seconds, cues[i].name + "?", cues[i].color)
    serato.write_cues(path, cues, replace=True)
    store.save_cues(track_id, cues)
    store.set_flags(track_id, [FLAG_UNSURE_CUES.format(names=cues[i].name[:-1])])
    assert move(client, store, track_id, 2, 40.0).status_code == 200
    assert not store.get_cues(track_id)[i].name.endswith("?")
    assert not any(f.startswith(UNSURE_CUES_START) for f in store.get_track(track_id)["flags"])


def test_moving_the_start_saves_it_in_the_record_and_in_the_files_own_tag(client, processed_track,
                                                                        store):
    """The start is a marker of its own, not a hot cue (R106). Moving it saves the record
    and the file's TRACKPREP_START tag (R107). The hot cues stay exactly as they were."""
    from trackprep.tags import read_start
    track_id, path = processed_track
    before, hot_before = store.get_cues(track_id), serato.read_cues(path)
    assert before[0].pad == 0 and before[0].name == "Start"
    assert all(c.pad >= 1 for c in hot_before)  # it is on no pad
    assert read_start(path) == before[0].seconds  # the pipeline wrote it
    assert move(client, store, track_id, 0, 1.5).status_code == 200
    after = store.get_cues(track_id)
    assert (after[0].pad, after[0].seconds, after[0].edited) == (0, 1.5, True)
    assert after[1:] == before[1:] and serato.read_cues(path) == hot_before
    assert read_start(path) == 1.5


def test_a_start_move_that_cannot_be_saved_puts_the_files_tag_back(client, processed_track, store,
                                                                   monkeypatch):
    """File first, then record. If the record cannot be saved, the file's tag goes back to
    what the record holds, so the two never sit apart."""
    from trackprep.tags import read_start
    track_id, path = processed_track
    was = store.get_cues(track_id)[0].seconds

    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(store, "save_cues", broken)
    with pytest.raises(RuntimeError):
        move(client, store, track_id, 0, 3.0)
    assert read_start(path) == was and store.get_cues(track_id)[0].seconds == was


def test_the_start_can_be_moved_on_a_file_whose_hot_cues_were_changed_elsewhere(client, processed_track,
                                                                               store):
    """Cues set in the DJ software stop a hot cue being moved from the page. The start is
    the tool's own tag, so moving it is still allowed and those cues are not touched."""
    from trackprep.tags import read_start
    track_id, path = processed_track
    theirs = [Cue(1, 5.0, "Mine", "#CC0000")]
    serato.write_cues(path, theirs, replace=True)
    assert move(client, store, track_id, 0, 2.5).status_code == 200
    assert marks(serato.read_cues(path)) == marks(theirs) and read_start(path) == 2.5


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


def test_cues_changed_in_serato_are_taken_in_before_a_move(client, processed_track, store):
    """R113: where a file's cues were changed in Serato, the record takes them first. Here
    every cue but one was taken off there, so the cue the page meant to move is gone."""
    track_id, path = processed_track
    theirs = [Cue(1, 5.0, "Mine", "#CC0000")]
    serato.write_cues(path, theirs, replace=True)  # as if set in Serato
    r = client.post(f"/tracks/{track_id}/cues/2", json={"seconds": 33.5, "was": 56.0, "name": "Chorus"})
    assert r.status_code == 404
    assert marks(serato.read_cues(path)) == marks(theirs)  # his file is not touched
    mine = [c for c in store.get_cues(track_id) if c.pad >= 1]
    assert [(c.pad, c.seconds, c.name, c.by) for c in mine] == [(1, 5.0, "Mine", "serato")]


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

PICKS = [Cue(0, 0.0, "Start", "#CCCCCC"), Cue(1, 28.0, "Verse", "#0000CC"),
         Cue(2, 56.0, "Chorus", "#CC00CC"), Cue(3, 84.0, "Breakdown", "#00CCCC"),
         Cue(4, 196.0, "Outro", "#00CC00"), Cue(5, 112.0, "Chorus 2", "#CC00CC"),
         Cue(6, 140.0, "Breakdown 2", "#00CCCC"), Cue(7, 168.0, "Verse 2", "#0000CC")]


def moved(picks, pad, seconds):
    """`picks` as the store holds them after he moves the cue on `pad` to `seconds`."""
    return [Cue(c.pad, seconds, c.name.removesuffix("?"), c.color, True, c.seconds) if c.pad == pad else c
            for c in picks]


def at(cues, pad):
    return next(c for c in cues if c.pad == pad)


@pytest.mark.parametrize("pad, seconds", [(1, 30.0), (1, 29.0), (1, 44.0), (3, 2.0), (0, 12.0), (4, 150.0)])
def test_with_the_same_picks_a_track_with_a_moved_cue_comes_back_exactly_as_saved(pad, seconds):
    saved = moved(PICKS, pad, seconds)
    assert with_edited(saved, list(PICKS), GAP) == saved


def test_moving_two_cues_close_together_still_costs_nothing_else():
    saved = moved(moved(PICKS, 1, 30.0), 2, 34.0)  # his Verse and Chorus now four seconds apart
    assert with_edited(saved, list(PICKS), GAP) == saved


def test_a_cue_moved_a_long_way_does_not_get_a_twin_at_the_old_spot():
    saved = moved(PICKS, 3, 2.0)  # the Breakdown, moved 82 seconds
    again = with_edited(saved, list(PICKS), GAP)
    assert [c.name for c in again].count("Breakdown") == 1 and at(again, 3).seconds == 2.0
    assert len(again) == 8


def test_cues_near_his_are_not_dropped_and_no_pad_moves():
    saved = moved(PICKS, 1, 3.0)  # his Verse now sits 3 seconds from Start
    again = with_edited(saved, list(PICKS), GAP)
    assert [(c.pad, c.name) for c in again] == [(c.pad, c.name) for c in PICKS]


def test_when_the_model_renumbers_his_cue_keeps_its_pad_and_name():
    """R109: a cue he touched comes back exactly as he left it, whatever a new model does.
    The pick it stands in for does not appear again; a pick that wants its pad moves, and
    a pick that wants its name takes the next number."""
    saved = moved(PICKS, 5, 118.0)  # his Chorus 2, on pad 5
    new = [Cue(0, 0.0, "Start", "#CCCCCC"), Cue(1, 28.0, "Verse", "#0000CC"),
           Cue(2, 60.0, "Chorus 2", "#CC00CC"), Cue(3, 196.0, "Outro", "#00CC00"),
           Cue(4, 56.0, "Chorus", "#CC00CC"), Cue(5, 112.5, "Drop", "#CC0000")]
    again = with_edited(saved, new, GAP)
    his = next(c for c in again if c.edited)
    assert (his.pad, his.name, his.seconds) == (5, "Chorus 2", 118.0)
    assert his.origin == 112.5  # it follows the pick it stands in for, the Drop: not shown twice
    assert "Drop" not in [c.name for c in again]
    assert at(again, 2).name == "Chorus 3"  # the pick that had his name takes the next number
    names = [c.name for c in again]
    assert len(set(names)) == len(names) and len({c.pad for c in again}) == len(again)


def test_his_cue_never_regains_a_question_mark():
    saved = moved(PICKS, 2, 60.0)
    new = [Cue(c.pad, c.seconds, c.name + "?", c.color) if c.pad == 2 else c for c in PICKS]
    assert at(with_edited(saved, new, GAP), 2).name == "Chorus"


def test_his_cue_is_kept_on_its_pad_when_the_model_no_longer_picks_anything_there():
    saved = moved(PICKS, 6, 141.0)  # Breakdown 2
    new = [c for c in PICKS if c.pad != 6] + [Cue(6, 100.0, "Drop", "#CC0000")]
    new = [c for c in new if c.seconds != 140.0]
    again = with_edited(saved, new, GAP)
    his = next(c for c in again if c.edited)
    assert (his.pad, his.name, his.seconds) == (6, "Breakdown 2", 141.0)
    assert at(again, 8).name == "Drop"  # the pick that wanted pad 6 went to the free one
    assert len({c.pad for c in again}) == len(again)


def test_a_moved_start_stays_the_start():
    saved = moved(PICKS, 0, 54.0)
    again = with_edited(saved, list(PICKS), GAP)
    starts = [c for c in again if c.name == "Start"]
    assert len(starts) == 1 and (starts[0].pad, starts[0].seconds, starts[0].edited) == (0, 54.0, True)


def test_cues_he_swapped_stay_swapped():
    """He put the Outro on pad 1 and the Verse on pad 4. Both are his now, both stay."""
    saved = [Cue(4, 28.0, "Verse", "#0000CC", True, 28.0) if c.pad == 1 else
             Cue(1, 196.0, "Outro", "#00CC00", True, 196.0) if c.pad == 4 else c for c in PICKS]
    assert with_edited(saved, list(PICKS), GAP) == sorted(saved, key=lambda c: c.pad)
    # And through a model that moves the picks a little.
    nudged = [Cue(c.pad, c.seconds + 0.5, c.name, c.color) for c in PICKS]
    again = with_edited(saved, nudged, GAP)
    assert (at(again, 1).name, at(again, 4).name) == ("Outro", "Verse")
    assert len(again) == 8


def test_a_cue_he_added_stands_in_for_no_pick():
    from trackprep.cues import ADDED
    saved = PICKS + [Cue(8, 113.0, "Cue", "#CC8800", True, ADDED)]  # a spot of his own, by Chorus 2
    again = with_edited(saved, list(PICKS), GAP)
    assert again == sorted(saved, key=lambda c: c.pad)  # Chorus 2 is still there


def test_a_cue_he_deleted_stays_deleted():
    saved = [c for c in PICKS if c.pad != 3]  # he deleted the Breakdown at 84
    again = with_edited(saved, list(PICKS), GAP, removed=[84.0])
    assert [c.name for c in again] == [c.name for c in saved]
    # A later model that hears it a bar off still leaves it out; the others are untouched.
    nudged = [Cue(c.pad, c.seconds + 2.0 if c.pad == 3 else c.seconds, c.name, c.color) for c in PICKS]
    assert [c.seconds for c in with_edited(saved, nudged, GAP, removed=[84.0])] == [c.seconds for c in saved]
    assert at(with_edited(PICKS, PICKS, GAP, removed=[0.0]), 0).name == "Start"  # never the start


def test_a_band_change_cue_he_moved_stays_as_a_cue_of_his_own():
    """An old "Lows in" he moved is his: it keeps its time, pad and the plain name Cue,
    and never stands in for a section cue that happens to be near."""
    old = PICKS[:4] + [Cue(5, 30.0, "Lows in 2", "#4466CC", True, 26.0),
                       Cue(6, 120.0, "Highs in", "#4466CC", True, 110.0)]
    again = with_edited(old, list(PICKS), GAP)
    assert [(c.pad, c.name, c.seconds) for c in again if c.edited] == [(5, "Cue 2", 30.0), (6, "Cue", 120.0)]
    assert at(again, 1).name == "Verse"  # not taken over by his cue at 30
    names = [c.name for c in again]
    assert len(set(names)) == len(names) and len({c.pad for c in again}) == len(again)


def test_each_pick_goes_to_the_cue_that_was_moved_from_it():
    """Two cues of his close together, and the pick one of them was moved from is gone.
    It does not take the other one's pick: that stays with the cue moved from it."""
    old = [Cue(0, 0.0, "Start", "#CCCCCC"),
           Cue(3, 196.0, "Verse", "#0000CC", True, 195.0),     # its pick is gone in the new model
           Cue(4, 203.0, "Chorus", "#CC00CC", True, 202.5)]
    new = [Cue(0, 0.0, "Start", "#CCCCCC"), Cue(1, 202.5, "Chorus", "#CC00CC"),
           Cue(2, 260.0, "Outro", "#00CC00")]
    again = with_edited(old, new, GAP)
    his = {c.seconds: (c.name, c.origin, c.pad) for c in again if c.edited}
    assert his == {203.0: ("Chorus", 202.5, 4), 196.0: ("Verse", 195.0, 3)}


def test_a_save_from_a_row_showing_the_new_word_for_an_old_name_goes_through(client, processed_track,
                                                                           store):
    """A track not yet on cue model 2 holds "Break"; the row shows and sends "Breakdown"."""
    import re
    track_id, path = processed_track
    cues = store.get_cues(track_id)
    i = next(i for i, c in enumerate(cues) if c.pad == 3)
    cues[i] = Cue(3, cues[i].seconds, "Break", cues[i].color)
    serato.write_cues(path, cues, replace=True)
    store.save_cues(track_id, cues)
    row = client.get(f"/tracks/{track_id}/row").text
    chip = next(m for m in re.findall(r"<button[^>]*class=\"cue[^>]*>", row) if 'data-pad="3"' in m)
    name = re.search(r'data-name="([^"]*)"', chip).group(1)
    assert name == "Breakdown"
    r = client.post(f"/tracks/{track_id}/cues/3",
                    json={"seconds": 90.0, "was": round(cues[i].seconds, 3), "name": name})
    assert r.status_code == 200
    assert next(c for c in store.get_cues(track_id) if c.pad == 3).seconds == 90.0


def test_a_cue_moved_before_origins_were_kept_is_matched_by_name():
    saved = [Cue(c.pad, 31.0, c.name, c.color, True) if c.pad == 1 else c for c in PICKS]  # no origin
    again = with_edited(saved, list(PICKS), GAP)
    assert [(c.pad, c.name) for c in again] == [(c.pad, c.name) for c in PICKS]
    his = at(again, 1)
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
