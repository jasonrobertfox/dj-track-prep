"""Previews and waveform outlines made ahead of time, the grid carried to both ends, and the
search box that stays put."""
import threading

import numpy as np
import pytest
from fastapi.testclient import TestClient

from trackprep import preview
from trackprep.analysis import load_audio
from trackprep.models import Analysis
from trackprep.moods import MoodModel
from trackprep.preview import PEAK_HOP, Preparer, is_ready
from trackprep.web.app import create_app, extended_grid


@pytest.fixture
def client(settings, store):
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        yield c


def folder_of(settings):
    return settings.db_path.parent / preview.FOLDER


def test_the_outline_is_the_lowest_and_highest_sample_of_every_stretch(client, processed_track, settings, store):
    track_id, path = processed_track
    r = client.get(f"/peaks/{track_id}")
    assert r.status_code == 200 and r.headers["content-type"] == "application/octet-stream"
    pairs = np.frombuffer(r.content, dtype=np.int8).reshape(-1, 2)
    samples = load_audio(path)
    assert len(pairs) == len(samples) // PEAK_HOP
    block = samples[10 * PEAK_HOP: 11 * PEAK_HOP]
    assert pairs[10, 0] == int(np.clip(round(float(block.min()) * 127), -127, 127))
    assert pairs[10, 1] == int(np.clip(round(float(block.max()) * 127), -127, 127))
    assert (pairs[:, 0] <= pairs[:, 1]).all()
    # One decode made both the outline and the preview.
    assert is_ready(store.get_track(track_id)["file_hash"], folder_of(settings))


def test_the_worker_prepares_every_track_and_then_rests(settings, store, processed_track, monkeypatch):
    track_id, path = processed_track
    worker = Preparer(store, folder_of(settings))
    assert worker.snapshot() == {"ready": 0, "total": 1, "doing": None}
    assert worker.step() is True
    assert worker.snapshot()["ready"] == 1
    monkeypatch.setattr(preview, "load_audio", lambda *a, **k: pytest.fail("decoded it again"))
    assert worker.step() is False  # nothing left to do


def test_the_worker_skips_a_track_it_cannot_prepare(settings, store, processed_track, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("cannot decode")
    monkeypatch.setattr(preview, "load_audio", boom)
    worker = Preparer(store, folder_of(settings))
    assert worker.step() is True and worker.step() is False
    processed_track[1].unlink()
    assert Preparer(store, folder_of(settings)).step() is True  # a missing file is skipped too


def test_the_worker_waits_while_a_new_track_is_being_processed(settings, store, processed_track):
    worker = Preparer(store, folder_of(settings), busy=lambda: True)
    stop = threading.Event()
    thread = worker.start(stop)
    stop.wait(0.3)
    stop.set()
    thread.join(timeout=5)
    assert worker.snapshot()["ready"] == 0


def test_progress_says_how_many_waveforms_are_ready(client, processed_track):
    assert client.get("/progress").json()["waveforms"] == {"ready": 0, "total": 1, "doing": None}
    client.get(f"/peaks/{processed_track[0]}")
    assert client.get("/progress").json()["waveforms"]["ready"] == 1


def _grid(beats, downbeats, duration):
    return Analysis(duration=duration, bpm=120.0, key=None, beats=beats, downbeats=downbeats,
                    sections=[], energy=5, energy_curve=[])


def test_the_grid_is_carried_back_to_the_start_and_on_to_the_end():
    # Beats heard only from 20.0 s to 39.5 s of a 60 s track, a bar line every 2 s.
    beats = [20.0 + 0.5 * i for i in range(40)]
    bars = [20.0 + 2.0 * i for i in range(10)]
    every, lines = extended_grid(_grid(beats, bars, 60.0))
    assert every[0] == 0.0 and abs(every[-1] - 59.5) < 1e-6
    assert all(abs((y - x) - 0.5) < 1e-6 for x, y in zip(every, every[1:]))
    assert lines[0] == 0.0 and abs(lines[-1] - 58.0) < 1e-6
    assert all(abs((y - x) - 2.0) < 1e-6 for x, y in zip(lines, lines[1:]))
    assert set(beats) <= set(every) and set(bars) <= set(lines)  # what was heard is untouched


def test_bar_lines_keep_their_count_when_the_first_one_heard_is_not_the_first_beat():
    beats = [10.25 + 0.5 * i for i in range(40)]
    bars = [11.25 + 2.0 * i for i in range(9)]  # the first bar line is the third beat heard
    every, lines = extended_grid(_grid(beats, bars, 40.0))
    assert abs(lines[0] - 1.25) < 1e-6  # 11.25 less five bars
    assert all(abs((y - x) - 2.0) < 1e-6 for x, y in zip(lines, lines[1:]))


def test_a_track_with_no_grid_gets_none():
    assert extended_grid(_grid([], [], 30.0)) == ([], [])
    assert extended_grid(_grid([1.0], [1.0], 30.0)) == ([1.0], [1.0])


def test_the_grid_route_says_where_the_beats_were_really_heard(client, processed_track, store):
    track_id, _ = processed_track
    a = store.get_track(track_id)["analysis"]
    grid = client.get(f"/tracks/{track_id}/grid").json()
    assert grid["heard"] == [round(a.beats[0], 3), round(a.beats[-1], 3)]
    assert len(grid["beats"]) >= len(a.beats) and grid["beats"][-1] > a.duration - 1.0


def test_the_search_box_stays_at_the_top_and_the_deck_uses_the_outline(client, processed_track):
    page = client.get("/").text
    assert '<div id="topbar"><input id="find"' in page and "position: sticky" in page
    assert "/peaks/" in page and "Waveforms ready" in page
