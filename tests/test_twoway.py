"""Changes made in Serato come back into the record, and the key goes in front of the title
tag (R113)."""
import threading

import pytest
from fastapi.testclient import TestClient
from mutagen.id3 import ID3, TIT2

from trackprep import recue, serato
from trackprep.cues import ADDED, MODEL_VERSION, marks, with_edited
from trackprep.models import Cue, TrackName
from trackprep.moods import MoodModel
from trackprep.recue import Recuer
from trackprep.tags import read_basic_tags, read_title, title_text, without_key, write_key
from trackprep.twoway import SERATO, adopt
from trackprep.web.app import create_app

START = Cue(0, 0.5, "Start", "#CCCCCC")
PICKS = [START, Cue(1, 30.0, "Verse", "#0000CC"), Cue(2, 60.0, "Drop", "#CC0000"),
         Cue(3, 90.0, "Breakdown", "#00CCCC")]


# --- adopt ------------------------------------------------------------------------------------

def test_nothing_changed_in_serato_is_nothing_to_take():
    assert adopt(PICKS, PICKS[1:]) is None


def test_a_cue_moved_and_recolored_in_serato_is_his_and_keeps_its_pick():
    in_file = [PICKS[1], Cue(2, 62.0, "Drop", "#0044CC"), PICKS[3]]
    cues, gone = adopt(PICKS, in_file)
    moved = cues[2]
    assert (moved.pad, moved.seconds, moved.color, moved.edited, moved.origin, moved.by) == (
        2, 62.0, "#0044CC", True, 60.0, SERATO)
    assert cues[0] == START and cues[1] == PICKS[1] and gone == []
    # A later cue model with the same picks keeps it exactly, color too.
    assert with_edited(cues, PICKS, 8.0) == cues


def test_a_cue_added_in_serato_stands_in_for_nothing_and_a_removed_one_stays_removed():
    in_file = [PICKS[1], PICKS[2], Cue(5, 100.0, "My spot", "#88CC00")]  # Breakdown taken off
    cues, gone = adopt(PICKS, in_file)
    added = next(c for c in cues if c.pad == 5)
    assert (added.origin, added.edited, added.by, added.name) == (ADDED, True, SERATO, "My spot")
    assert gone == [90.0] and not any(c.pad == 3 for c in cues)
    again = with_edited(cues, PICKS, 8.0, gone)
    assert not any(abs(c.seconds - 90.0) < 1 for c in again) and any(c.pad == 5 for c in again)


def test_the_start_marker_is_never_touched():
    cues, _ = adopt(PICKS, [Cue(1, 31.0, "Verse", "#0000CC")])
    assert cues[0] == START


# --- through the worker and the page ----------------------------------------------------------

@pytest.fixture
def client(settings, store):
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        yield c


def test_the_worker_takes_seratos_changes_into_the_record(store, processed_track):
    track_id, path = processed_track
    saved = store.get_cues(track_id)
    in_file = serato.read_cues(path)
    in_file[0] = Cue(in_file[0].pad, in_file[0].seconds + 2.0, in_file[0].name, "#0044CC")
    serato.write_cues(path, in_file, replace=True)
    before = path.read_bytes()
    worker = Recuer(store, threading.Lock(), embedder=object())
    assert worker._adopt_some(set()) is True
    now = store.get_cues(track_id)
    taken = next(c for c in now if c.pad == in_file[0].pad)
    assert (taken.seconds, taken.color, taken.by, taken.edited) == (in_file[0].seconds, "#0044CC", SERATO, True)
    assert path.read_bytes() == before  # the file is never written for this
    assert marks(serato.read_cues(path)) == marks(now)
    assert now[0] == saved[0]  # the start marker


def test_a_recolor_on_the_settings_page_leaves_a_serato_color_alone(store, processed_track, client):
    track_id, path = processed_track
    in_file = serato.read_cues(path)
    in_file[0] = Cue(in_file[0].pad, in_file[0].seconds, in_file[0].name, "#0044CC")
    serato.write_cues(path, in_file, replace=True)
    worker = Recuer(store, threading.Lock(), embedder=object())
    worker._adopt_some(set())
    name = in_file[0].name.split(" ")[0].rstrip("?")
    client.post("/settings/cue-colors", json={"name": name if name != "Start" else "Verse", "color": "#CC4400"})
    while worker._paint_one(set()):
        pass
    assert next(c for c in serato.read_cues(path) if c.pad == in_file[0].pad).color == "#0044CC"


def _free_pad_8(store, track_id, path) -> None:
    """The model fills all eight pads on the test track (R117): take pad 8 off, in the file
    and the record, so a test can put a cue of its own there."""
    left = [c for c in store.get_cues(track_id) if c.pad != 8]
    serato.write_cues(path, left, replace=True)
    store.save_cues(track_id, left)


def test_a_page_edit_takes_seratos_changes_first_instead_of_refusing(client, store, processed_track):
    track_id, path = processed_track
    _free_pad_8(store, track_id, path)
    in_file = serato.read_cues(path)
    moved = Cue(in_file[0].pad, in_file[0].seconds + 2.0, in_file[0].name, in_file[0].color)
    serato.write_cues(path, [moved] + in_file[1:], replace=True)
    r = client.post(f"/tracks/{track_id}/cues/8/add", json={"seconds": 99.5, "name": "Cue"})
    assert r.status_code == 200
    now = store.get_cues(track_id)
    assert next(c for c in now if c.pad == moved.pad).seconds == moved.seconds  # his Serato move kept
    assert any(c.pad == 8 for c in now)
    assert marks(serato.read_cues(path)) == marks(now)
    assert "set by you in Serato" in client.get(f"/tracks/{track_id}/row").text


def test_a_re_pick_keeps_what_he_changed_in_serato(store, processed_track, monkeypatch):
    track_id, path = processed_track
    picks = store.get_cues(track_id)
    in_file = serato.read_cues(path)
    in_file[1] = Cue(in_file[1].pad, in_file[1].seconds + 1.5, in_file[1].name, in_file[1].color)
    serato.write_cues(path, in_file, replace=True)
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(picks))
    store.set_cue_version(track_id, MODEL_VERSION - 1)
    assert Recuer(store, threading.Lock(), embedder=object()).step() is True
    now = store.get_cues(track_id)
    assert next(c for c in now if c.pad == in_file[1].pad).seconds == in_file[1].seconds
    assert marks(serato.read_cues(path)) == marks(now)


# --- the key in front of the title ------------------------------------------------------------

def test_the_title_has_the_key_in_front_and_reading_it_takes_the_key_off():
    name = TrackName("Gotye", "Somebody", "4FRNT Remix")
    assert title_text(name, "8A") == "Somebody (4FRNT Remix) - 8A"  # at the end (R117)
    assert title_text(name) == "Somebody (4FRNT Remix)"
    assert without_key("Somebody - 12B") == "Somebody"
    assert without_key("12B - Somebody") == "Somebody"  # where R113 put it
    assert without_key("Track 5 - Somebody") == "Track 5 - Somebody"
    assert without_key("Somebody - Part 2") == "Somebody - Part 2"


def test_a_new_track_gets_the_key_in_its_title(store, processed_track):
    track_id, path = processed_track
    t = store.get_track(track_id)
    from trackprep.camelot import to_camelot
    assert read_title(path) == title_text(t["name"], to_camelot(t["analysis"].key))
    assert read_basic_tags(path)[1] == title_text(t["name"])  # read back without the key


def test_the_worker_puts_the_key_in_titles_and_leaves_one_changed_in_serato(store, processed_track):
    track_id, path = processed_track
    t = store.get_track(track_id)
    tags = ID3(path)
    tags.setall("TIT2", [TIT2(encoding=3, text=[title_text(t["name"])])])  # as before this change
    tags.save(path)
    worker = Recuer(store, threading.Lock(), embedder=object())
    assert worker._title_one(set()) is True
    from trackprep.camelot import to_camelot
    assert read_title(path) == title_text(t["name"], to_camelot(t["analysis"].key))
    # A title he changed in Serato is left alone.
    tags = ID3(path)
    tags.setall("TIT2", [TIT2(encoding=3, text=["My own title"])])
    tags.save(path)
    assert Recuer(store, threading.Lock(), embedder=object())._title_one(set()) is False
    assert read_title(path) == "My own title"


def test_a_corrected_key_changes_the_key_in_the_title(client, store, processed_track):
    track_id, path = processed_track
    t = store.get_track(track_id)
    assert client.post(f"/tracks/{track_id}/key", json={"key": "11B"}).status_code == 200
    assert read_title(path) == title_text(t["name"], "11B")
    write_key(path, "3A", TrackName("Someone", "Else", None))  # a title not the tool's: left
    assert read_title(path) == title_text(t["name"], "11B")


# --- an older copy is not an edit (found in review) ---------------------------------------------

from trackprep.twoway import STALE, key  # noqa: E402


def test_an_older_copy_of_the_tools_own_cues_is_not_taken_as_his():
    older = [Cue(1, 30.0, "Verse", "#0000CC"), Cue(2, 60.0, "Drop", "#CC0000")]  # model before
    now = [START, Cue(1, 30.0, "Verse", "#0000CC"), Cue(2, 62.0, "Drop", "#CC0000"),
           Cue(5, 120.0, "Breakdown", "#00CCCC")]
    written = {key(c) for c in older + now[1:]}
    assert adopt(now, older, written) == STALE  # nothing new in it: an old copy


def test_old_names_from_before_cue_model_2_count_as_the_tools():
    v1 = [Cue(1, 0.5, "Start", "#CCCCCC"), Cue(2, 30.0, "Bridge", "#0088CC")]
    assert adopt(PICKS, v1, set()) == STALE


def test_cues_only_taken_off_in_serato_are_his_removals():
    written = {key(c) for c in PICKS[1:]}
    cues, gone = adopt(PICKS, PICKS[1:3], written)  # he took the Breakdown off
    assert [c.pad for c in cues] == [0, 1, 2] and gone == [90.0]


def test_his_edit_mixed_with_an_older_cue_takes_only_his():
    older = Cue(3, 88.0, "Breakdown", "#00CCCC")  # an old pick of the tool's
    written = {key(c) for c in PICKS[1:]} | {key(older)}
    in_file = [Cue(1, 31.0, "Verse", "#0000CC"), PICKS[2], older]  # he moved the Verse
    cues, gone = adopt(PICKS, in_file, written)
    assert next(c for c in cues if c.pad == 1).by == SERATO
    assert next(c for c in cues if c.pad == 3) == PICKS[3]  # the record's, not the old one
    assert gone == []


def test_a_time_not_on_a_whole_millisecond_is_not_a_change():
    saved = [START, Cue(1, 30.0004, "Verse", "#0000CC")]
    assert adopt(saved, [Cue(1, 30.0, "Verse", "#0000cc")], set()) is None


def test_the_worker_puts_the_current_cues_back_over_an_older_copy(store, processed_track):
    track_id, path = processed_track
    saved = store.get_cues(track_id)
    older = [Cue(c.pad, c.seconds + 2.0, c.name, c.color) for c in saved if c.pad >= 1]
    serato.write_cues(path, older, replace=True)
    store.save_cues(track_id, [Cue(c.pad, c.seconds + 2.0, c.name, c.color) if c.pad >= 1 else c
                               for c in saved])  # as if the tool had written these once
    store.save_cues(track_id, saved)  # and the current ones since
    worker = Recuer(store, threading.Lock(), embedder=object())
    assert worker._adopt_some(set()) is True
    assert marks(serato.read_cues(path)) == marks(saved) and store.get_cues(track_id) == saved


def test_a_cue_from_serato_renamed_on_the_page_takes_the_names_color(client, store, processed_track):
    track_id, path = processed_track
    _free_pad_8(store, track_id, path)
    in_file = serato.read_cues(path)
    serato.write_cues(path, in_file + [Cue(8, 99.0, "", "#CC0000")], replace=True)
    Recuer(store, threading.Lock(), embedder=object())._adopt_some(set())
    added = next(c for c in store.get_cues(track_id) if c.pad == 8)
    assert added.by == SERATO
    r = client.post(f"/tracks/{track_id}/cues/8/rename", json={"was": 99.0, "name": "", "to": "Breakdown"})
    assert r.status_code == 200
    now = next(c for c in store.get_cues(track_id) if c.pad == 8)
    assert now.name.startswith("Breakdown") and (now.by, now.color) == (None, "#00CCCC")


def test_the_worker_moves_a_key_in_front_of_the_title_to_its_end(store, processed_track):
    """R117: titles written as "8A - Song" become "Song - 8A", so they sort by name."""
    from trackprep.camelot import to_camelot
    track_id, path = processed_track
    t = store.get_track(track_id)
    key = to_camelot(t["analysis"].key)
    tags = ID3(path)
    tags.setall("TIT2", [TIT2(encoding=3, text=[f"{key} - {title_text(t['name'])}"])])
    tags.save(path)
    assert Recuer(store, threading.Lock(), embedder=object())._title_one(set()) is True
    assert read_title(path) == f"{title_text(t['name'])} - {key}"
