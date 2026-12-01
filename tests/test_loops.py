"""Saved loops Jason sets by hand on the review page (R108): written into the file as Serato
saved loops, never over a loop that is already there, and never picked by the tool."""
import pytest
from fastapi.testclient import TestClient
from mutagen.id3 import ID3
from serato_tools.track_cues_v2 import TrackCuesV2

from trackprep import serato
from trackprep.cues import marks
from trackprep.models import Cue, Loop
from trackprep.moods import MoodModel
from trackprep.serato import (
    LoopSlotTaken, add_loop, loop_slots, read_cues, read_loops, remove_loop, write_cues,
)
from trackprep.tags import read_start
from trackprep.web.app import create_app

CUES = [Cue(1, 16.0, "Drop", "#CC0000"), Cue(2, 48.0, "Breakdown", "#00CCCC")]


def _audio(path):
    return path.read_bytes()[ID3(path).size:]


# --- the file -----------------------------------------------------------------------------

def test_a_loop_round_trips_beside_the_cues(make_mp3):
    p = make_mp3(seconds=60)
    write_cues(p, CUES)
    audio = _audio(p)
    add_loop(p, Loop(1, 16.0, 32.0, "8 bars"))
    add_loop(p, Loop(3, 4.5, 6.5, "1 bar"))
    assert read_loops(p) == [Loop(1, 16.0, 32.0, "8 bars"), Loop(3, 4.5, 6.5, "1 bar")]
    assert loop_slots(p) == [1, 3]
    assert read_cues(p) == CUES and _audio(p) == audio  # cues and music as they were


def test_serato_lists_the_color_then_cues_then_loops(make_mp3):
    p = make_mp3(seconds=60)
    add_loop(p, Loop(2, 8.0, 12.0, "2 bars"))
    write_cues(p, CUES)  # cues written after the loop still come before it
    add_loop(p, Loop(1, 1.0, 3.0, "1 bar"))
    kinds = [type(e).__name__ for e in serato._Markers2(serato._load(p)).entries
             if isinstance(e, (TrackCuesV2.CueEntry, TrackCuesV2.LoopEntry))]
    assert kinds == ["CueEntry", "CueEntry", "LoopEntry", "LoopEntry"]
    assert [l.slot for l in read_loops(p)] == [1, 2]


def test_a_slot_that_holds_a_loop_is_never_written_over(make_mp3):
    p = make_mp3(seconds=60)
    add_loop(p, Loop(1, 16.0, 32.0, "8 bars"))
    before = p.read_bytes()
    with pytest.raises(LoopSlotTaken):
        add_loop(p, Loop(1, 40.0, 44.0, "2 bars"))
    assert p.read_bytes() == before


def test_only_the_very_same_loop_is_removed(make_mp3):
    p = make_mp3(seconds=60)
    add_loop(p, Loop(1, 16.0, 32.0, "8 bars"))
    add_loop(p, Loop(2, 40.0, 44.0, "2 bars"))
    before = p.read_bytes()
    assert remove_loop(p, Loop(1, 16.0, 30.0, "8 bars")) is False  # moved in the DJ software
    assert remove_loop(p, Loop(5, 16.0, 32.0, "8 bars")) is False  # nothing in that slot
    assert p.read_bytes() == before
    assert remove_loop(p, Loop(1, 16.0, 32.0, "whatever it was called")) is True
    assert read_loops(p) == [Loop(2, 40.0, 44.0, "2 bars")]


def test_writing_cues_again_keeps_the_loops(make_mp3):
    p = make_mp3(seconds=60)
    write_cues(p, CUES)
    add_loop(p, Loop(1, 16.0, 32.0, "8 bars"))
    write_cues(p, [Cue(0, 0.5, "Start", "#CCCCCC"), Cue(1, 20.0, "Drop", "#CC0000")], replace=True)
    assert read_loops(p) == [Loop(1, 16.0, 32.0, "8 bars")]
    assert read_cues(p) == [Cue(1, 20.0, "Drop", "#CC0000")] and read_start(p) == 0.5


def test_a_frame_too_long_for_its_padding_still_reads_back(make_mp3):
    """Seven cues and eight loops make the frame far longer than the 470 bytes serato-tools
    pads to. It used to write such a frame with no end mark and then fail to read it, cues
    and all."""
    p = make_mp3(seconds=120)
    cues = [Cue(n, 10.0 * n, f"Breakdown {n}", "#00CCCC") for n in range(1, 8)]
    write_cues(p, cues)
    loops = [Loop(n, 4.0 * n, 4.0 * n + 16.0, "8 bars") for n in range(1, 9)]
    for loop in loops:
        add_loop(p, loop)
    frame = ID3(p)["GEOB:Serato Markers2"].data
    assert len(frame) > 470 and frame.endswith(b"\x00")
    assert read_cues(p) == cues and read_loops(p) == loops
    write_cues(p, cues[:3], replace=True)  # and it can still be rewritten
    assert read_cues(p) == cues[:3] and read_loops(p) == loops


def test_a_long_frame_with_no_end_mark_from_other_software_is_still_read(make_mp3):
    from mutagen.id3 import GEOB
    p = make_mp3(seconds=120)
    for n in range(1, 9):
        add_loop(p, Loop(n, 4.0 * n, 4.0 * n + 16.0, "8 bars"))
    tags = ID3(p)
    frame = tags["GEOB:Serato Markers2"]
    tags.add(GEOB(encoding=frame.encoding, mime=frame.mime, desc=frame.desc, data=frame.data.rstrip(b"\x00")))
    tags.save(p)
    assert b"\x00" not in ID3(p)["GEOB:Serato Markers2"].data[2:]
    assert len(read_loops(p)) == 8
    assert remove_loop(p, Loop(8, 32.0, 48.0, "8 bars")) is True and len(read_loops(p)) == 7


@pytest.mark.parametrize("bad", [Loop(0, 1.0, 2.0, "x"), Loop(9, 1.0, 2.0, "x"), Loop(1, 2.0, 2.0, "x"),
                                 Loop(1, 3.0, 2.0, "x"), Loop(1, -1.0, 2.0, "x"),
                                 Loop(1, 1.0, 1.0004, "x"), Loop(1, 1.0, float("nan"), "x")])
def test_a_loop_that_makes_no_sense_is_refused_without_writing(make_mp3, bad):
    p = make_mp3(seconds=60)
    before = p.read_bytes()
    with pytest.raises(ValueError):
        add_loop(p, bad)
    assert p.read_bytes() == before


def test_a_loop_keeps_an_older_tag_at_its_own_version(make_mp3):
    p = make_mp3(seconds=60)
    tags = ID3(p)
    tags.save(p, v2_version=3)
    add_loop(p, Loop(1, 16.0, 32.0, "8 bars"))
    assert ID3(p, translate=False).version[:2] == (2, 3)
    assert read_loops(p) == [Loop(1, 16.0, 32.0, "8 bars")]


# --- the older "Serato Markers_" frame, which Serato goes by where the two differ ---------

def _older_frame(p, loops=()):
    """Give the file a "Serato Markers_" frame as Serato writes one: five cues, nine loops,
    all unset, and the track color. `loops` are (slot, start ms, end ms) to set in it."""
    from mutagen.id3 import GEOB
    unset = b"\x7f" * 10 + b"\x00" + b"\x7f" * 5 + b"\x00" * 4
    frame = bytearray(b"\x02\x05" + (14).to_bytes(4, "big")
                      + b"".join(unset + bytes([kind, 0]) for kind in [1] * 5 + [3] * 9)
                      + b"\x07\x7f\x7f\x7f")
    for slot, start, end in loops:
        at = 6 + 22 * (5 + slot - 1)
        frame[at:at + 10] = b"\x00" + serato._serato32(start) + b"\x00" + serato._serato32(end)
    tags = ID3(p)
    tags.add(GEOB(encoding=0, mime="application/octet-stream", desc="Serato Markers_", data=bytes(frame)))
    tags.save(p)
    return bytes(frame)


def _older(p):
    from serato_tools.track_cues_v1 import TrackCuesV1
    v1 = TrackCuesV1(serato._load(p))
    return v1.raw_data, [(i - 4, serato._v1_ms(e.start_position), serato._v1_ms(e.end_position))
                         for i, e in enumerate(v1.entries[:14]) if i >= 5 and e.start_position_set]


def test_a_file_with_the_older_frame_gets_the_loop_in_both(make_mp3):
    p = make_mp3(seconds=60)
    before = _older_frame(p)
    add_loop(p, Loop(2, 16.0, 32.0, "8 bars"))
    raw, set_loops = _older(p)
    assert set_loops == [(2, 16000, 32000)] and read_loops(p) == [Loop(2, 16.0, 32.0, "8 bars")]
    at = 6 + 22 * 6
    assert raw[:at] == before[:at] and raw[at + 10:] == before[at + 10:]  # only that entry's positions
    assert loop_slots(p) == [2]


def test_deleting_a_loop_clears_its_copy_in_the_older_frame_too(make_mp3):
    p = make_mp3(seconds=60)
    before = _older_frame(p)
    add_loop(p, Loop(2, 16.0, 32.0, "8 bars"))
    assert remove_loop(p, Loop(2, 16.0, 32.0, "8 bars")) is True
    assert _older(p) == (before, []) and loop_slots(p) == [] and read_loops(p) == []
    add_loop(p, Loop(2, 4.0, 8.0, "2 bars"))  # the slot is free again


def test_a_loop_changed_in_the_older_frame_is_left_alone(make_mp3):
    p = make_mp3(seconds=60)
    _older_frame(p, loops=[(1, 16000, 30000)])  # theirs: same slot, another end
    before = p.read_bytes()
    assert remove_loop(p, Loop(1, 16.0, 32.0, "8 bars")) is False
    assert p.read_bytes() == before and loop_slots(p) == [1]
    with pytest.raises(LoopSlotTaken):
        add_loop(p, Loop(1, 40.0, 44.0, "2 bars"))


def test_a_file_without_the_older_frame_is_not_given_one(make_mp3):
    p = make_mp3(seconds=60)
    add_loop(p, Loop(1, 16.0, 32.0, "8 bars"))
    assert "GEOB:Serato Markers_" not in ID3(p)


@pytest.mark.parametrize("ms", [0, 1, 255, 65536, 16777215])
def test_positions_in_the_older_frame_read_back(make_mp3, ms):
    p = make_mp3(seconds=60)
    _older_frame(p, loops=[(3, ms, 16777215)])
    assert _older(p)[1] == [(3, ms, 16777215)]


def test_a_damaged_cue_frame_is_a_plain_error_not_a_crash(make_mp3):
    from mutagen.id3 import GEOB
    p = make_mp3(seconds=60)
    add_loop(p, Loop(1, 16.0, 32.0, "8 bars"))
    tags = ID3(p)
    frame = tags["GEOB:Serato Markers2"]
    tags.add(GEOB(encoding=frame.encoding, mime=frame.mime, desc=frame.desc, data=frame.data[:40] + b"\x00"))
    tags.save(p)
    before = p.read_bytes()
    with pytest.raises(ValueError):
        read_loops(p)
    with pytest.raises(ValueError):
        add_loop(p, Loop(2, 4.0, 8.0, "2 bars"))
    assert p.read_bytes() == before


# --- the page -----------------------------------------------------------------------------

@pytest.fixture
def client(settings, store):
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        yield c


def _add(client, track_id, start, end, bars=8):
    return client.post(f"/tracks/{track_id}/loops", json={"start": start, "end": end, "bars": bars})


def test_a_loop_set_on_the_page_is_saved_in_the_file_and_the_record(client, processed_track, store):
    track_id, path = processed_track
    cues, start = marks(read_cues(path)), read_start(path)
    r = _add(client, track_id, 28.0, 44.0)
    assert r.status_code == 200
    assert r.json()["loops"] == [{"slot": 1, "start": 28.0, "end": 44.0, "name": "8 bars", "mine": True}]
    assert read_loops(path) == [Loop(1, 28.0, 44.0, "8 bars")] == store.get_loops(track_id)
    assert marks(read_cues(path)) == cues and read_start(path) == start  # nothing else moved
    assert _add(client, track_id, 56.0, 58.0, bars=1).json()["loops"][1]["name"] == "1 bar"
    assert client.get(f"/tracks/{track_id}/grid").json()["loops"] == [
        {"slot": 1, "start": 28.0, "end": 44.0, "name": "8 bars", "mine": True},
        {"slot": 2, "start": 56.0, "end": 58.0, "name": "1 bar", "mine": True}]


def test_a_loop_made_in_the_dj_software_is_shown_but_is_not_the_tools_to_delete(client, processed_track,
                                                                              store):
    track_id, path = processed_track
    add_loop(path, Loop(1, 10.0, 18.0, "Theirs"))
    r = _add(client, track_id, 28.0, 44.0)
    assert [(l["slot"], l["mine"]) for l in r.json()["loops"]] == [(1, False), (2, True)]  # the next free slot
    gone = client.post(f"/tracks/{track_id}/loops/1/remove", json={"start": 10.0})
    assert gone.status_code == 404
    assert read_loops(path)[0] == Loop(1, 10.0, 18.0, "Theirs")


def test_deleting_a_loop_takes_it_out_of_the_file_and_the_record(client, processed_track, store):
    track_id, path = processed_track
    _add(client, track_id, 28.0, 44.0)
    _add(client, track_id, 56.0, 60.0, bars=2)
    stale = client.post(f"/tracks/{track_id}/loops/1/remove", json={"start": 30.0})  # not what is there
    assert stale.status_code == 404 and len(read_loops(path)) == 2
    r = client.post(f"/tracks/{track_id}/loops/1/remove", json={"start": 28.0})
    assert r.status_code == 200 and [l["slot"] for l in r.json()["loops"]] == [2]
    assert read_loops(path) == [Loop(2, 56.0, 60.0, "2 bars")] == store.get_loops(track_id)
    assert _add(client, track_id, 84.0, 100.0).json()["loops"][0]["slot"] == 1  # the freed slot is used again


def test_a_loop_changed_in_the_dj_software_stays_and_the_tool_forgets_its_own(client, processed_track,
                                                                            store):
    track_id, path = processed_track
    _add(client, track_id, 28.0, 44.0)
    remove_loop(path, Loop(1, 28.0, 44.0, "8 bars"))
    add_loop(path, Loop(1, 28.0, 36.0, "Shortened there"))
    r = client.post(f"/tracks/{track_id}/loops/1/remove", json={"start": 28.0})
    assert r.status_code == 200
    assert read_loops(path) == [Loop(1, 28.0, 36.0, "Shortened there")]  # theirs is untouched
    assert store.get_loops(track_id) == [] and r.json()["loops"][0]["mine"] is False


@pytest.mark.parametrize("start, end, bars", [(50.0, 40.0, 8), (-1.0, 4.0, 2), (10.0, 10.05, 1),
                                              (10.0, 200.0, 8), (220.0, 400.0, 8), (10.0, 18.0, 0),
                                              (10.0, 18.0, 65)])
def test_a_loop_that_makes_no_sense_is_refused_by_the_page(client, processed_track, start, end, bars):
    track_id, path = processed_track
    before = path.read_bytes()
    assert _add(client, track_id, start, end, bars).status_code == 422
    assert path.read_bytes() == before


def test_the_same_loop_is_not_saved_twice_and_eight_is_the_most(client, processed_track, store):
    track_id, path = processed_track
    assert _add(client, track_id, 28.0, 44.0).status_code == 200
    again = _add(client, track_id, 28.0, 44.0)
    assert again.status_code == 409 and "already" in again.json()["detail"]
    for n in range(1, 8):
        assert _add(client, track_id, 28.0 + 4 * n, 44.0 + 4 * n).status_code == 200
    full = _add(client, track_id, 100.0, 108.0)
    assert full.status_code == 409 and "eight" in full.json()["detail"]
    assert len(read_loops(path)) == 8 == len(store.get_loops(track_id))


def test_the_worker_choosing_cues_again_leaves_the_loops_alone(client, processed_track, store,
                                                              monkeypatch):
    import threading
    from trackprep import recue
    from trackprep.cues import MODEL_VERSION
    track_id, path = processed_track
    _add(client, track_id, 28.0, 44.0)
    picks = [Cue(0, 0.0, "Start", "#CCCCCC"), Cue(1, 64.0, "Drop", "#CC0000")]
    monkeypatch.setattr(recue, "checked_cues", lambda path, analysis, embedder: list(picks))
    store.set_cue_version(track_id, MODEL_VERSION - 1)
    assert recue.Recuer(store, threading.Lock(), embedder=object()).step() is True
    assert marks(read_cues(path)) == marks(picks)
    assert read_loops(path) == [Loop(1, 28.0, 44.0, "8 bars")] == store.get_loops(track_id)


def test_removing_a_track_drops_its_loop_record(client, processed_track, store):
    track_id, path = processed_track
    _add(client, track_id, 28.0, 44.0)
    assert client.delete(f"/tracks/{track_id}").status_code == 200
    assert store.get_loops(track_id) == []


def test_a_track_whose_cue_frame_cannot_be_rewritten_still_opens_its_deck(client, processed_track, store):
    """The frame holds an entry of a kind the tool does not know (a Serato Flip is one):
    rewriting the frame would lose it, so nothing is written, and the page says why."""
    import base64
    from mutagen.id3 import GEOB
    track_id, path = processed_track
    tags = ID3(path)
    frame = tags["GEOB:Serato Markers2"]
    payload = b"\x01\x01" + b"WEIRD\x00" + (3).to_bytes(4, "big") + b"abc" + b"\x00"
    data = (b"\x01\x01" + base64.b64encode(payload).rstrip(b"=")).ljust(470, b"\x00")
    tags.add(GEOB(encoding=frame.encoding, mime=frame.mime, desc=frame.desc, data=data))
    tags.save(path)
    grid = client.get(f"/tracks/{track_id}/grid")
    assert grid.status_code == 200 and grid.json()["loops"] == [] and grid.json()["beats"]
    before = path.read_bytes()
    refused = _add(client, track_id, 28.0, 44.0)
    assert refused.status_code == 409 and "DJ software" in refused.json()["detail"]
    assert "open in" not in refused.json()["detail"]  # not the "close it and try again" message
    assert path.read_bytes() == before and store.get_loops(track_id) == []


def test_a_loop_that_cannot_be_written_leaves_no_record(client, processed_track, store, monkeypatch):
    track_id, path = processed_track

    def busy(*args, **kwargs):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(serato, "add_loop", busy)
    r = _add(client, track_id, 28.0, 44.0)
    assert r.status_code == 409 and "open in" in r.json()["detail"]
    assert store.get_loops(track_id) == [] and read_loops(path) == []


def test_opening_a_deck_does_not_wait_on_a_long_write(store, processed_track):
    """The grid route reads the loops with a short wait for the lock, then goes ahead."""
    import time
    from trackprep.web.corrections import Corrections
    track_id, path = processed_track
    fixes = Corrections(store)
    add_loop(path, Loop(1, 16.0, 32.0, "8 bars"))
    with fixes.lock:
        began = time.monotonic()
        assert [l["slot"] for l in fixes.loops(track_id, wait=0.05)] == [1]
        assert time.monotonic() - began < 2
    assert fixes.lock.acquire(timeout=1)  # and it did not let go of a lock it never held
    fixes.lock.release()



# --- shifting a saved loop a beat keeps its slot ------------------------------------------

def test_a_saved_loop_moves_in_place(make_mp3):
    from trackprep.serato import move_loop
    p = make_mp3(seconds=60)
    add_loop(p, Loop(1, 16.0, 32.0, "8 bars"))
    add_loop(p, Loop(2, 40.0, 44.0, "2 bars"))
    assert move_loop(p, Loop(1, 16.0, 32.0, "8 bars"), Loop(1, 16.5, 32.5, "8 bars")) is True
    assert read_loops(p) == [Loop(1, 16.5, 32.5, "8 bars"), Loop(2, 40.0, 44.0, "2 bars")]


def test_a_loop_changed_elsewhere_is_not_moved(make_mp3):
    from trackprep.serato import move_loop
    p = make_mp3(seconds=60)
    add_loop(p, Loop(1, 16.0, 30.0, "Theirs"))
    before = p.read_bytes()
    assert move_loop(p, Loop(1, 16.0, 32.0, "8 bars"), Loop(1, 16.5, 32.5, "8 bars")) is False
    assert p.read_bytes() == before


def test_a_loop_moves_in_the_older_frame_too(make_mp3):
    from trackprep.serato import move_loop
    p = make_mp3(seconds=60)
    _older_frame(p)
    add_loop(p, Loop(3, 16.0, 32.0, "8 bars"))
    assert move_loop(p, Loop(3, 16.0, 32.0, "8 bars"), Loop(3, 16.5, 32.5, "8 bars")) is True
    assert _older(p)[1] == [(3, 16500, 32500)] and loop_slots(p) == [3]


def test_the_page_moves_a_saved_loop_and_keeps_its_slot(client, processed_track, store):
    track_id, path = processed_track
    _add(client, track_id, 28.0, 44.0)
    _add(client, track_id, 56.0, 60.0, bars=2)
    r = client.post(f"/tracks/{track_id}/loops/1/move",
                    json={"was": 28.0, "start": 28.5, "end": 44.5, "bars": 8})
    assert r.status_code == 200
    assert [(l["slot"], l["start"], l["mine"]) for l in r.json()["loops"]] == [(1, 28.5, True), (2, 56.0, True)]
    assert read_loops(path)[0] == Loop(1, 28.5, 44.5, "8 bars") == store.get_loops(track_id)[0]
    stale = client.post(f"/tracks/{track_id}/loops/1/move",
                        json={"was": 28.0, "start": 29.0, "end": 45.0, "bars": 8})
    assert stale.status_code == 404 and read_loops(path)[0].start == 28.5


def test_moving_a_loop_changed_in_the_dj_software_leaves_theirs(client, processed_track, store):
    track_id, path = processed_track
    _add(client, track_id, 28.0, 44.0)
    remove_loop(path, Loop(1, 28.0, 44.0, "8 bars"))
    add_loop(path, Loop(1, 28.0, 36.0, "Theirs"))
    r = client.post(f"/tracks/{track_id}/loops/1/move",
                    json={"was": 28.0, "start": 28.5, "end": 44.5, "bars": 8})
    assert r.status_code == 409 and "changed in your DJ software" in r.json()["detail"]
    assert read_loops(path) == [Loop(1, 28.0, 36.0, "Theirs")] and store.get_loops(track_id) == []


# --- half a bar, and In and Out -----------------------------------------------------------------

def test_half_a_bar_and_an_in_and_out_loop_are_saved_and_named(client, processed_track, store):
    track_id, path = processed_track
    assert _add(client, track_id, 28.0, 29.0, bars=0.5).json()["loops"][0]["name"] == "1/2 bar"
    r = client.post(f"/tracks/{track_id}/loops", json={"start": 40.0, "end": 45.3})  # In and Out
    assert r.status_code == 200 and r.json()["loops"][1]["name"] == "Loop"
    assert [l.name for l in read_loops(path)] == ["1/2 bar", "Loop"]
    r = client.post(f"/tracks/{track_id}/loops/1/move", json={"was": 28.0, "start": 28.0, "end": 32.0, "bars": 2})
    assert r.status_code == 200 and read_loops(path)[0] == Loop(1, 28.0, 32.0, "2 bars")


@pytest.mark.parametrize("bars", [0.25, 0, 65, -1])
def test_a_bar_count_outside_half_a_bar_to_64_is_refused(client, processed_track, bars):
    track_id, path = processed_track
    before = path.read_bytes()
    assert _add(client, track_id, 28.0, 30.0, bars=bars).status_code == 422
    assert path.read_bytes() == before
