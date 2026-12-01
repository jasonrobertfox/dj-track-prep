"""Low, mid and high levels bar by bar, where one of them comes in or drops out, and how
the pages show them."""
import json
import re

import numpy as np
import pytest
from fastapi.testclient import TestClient

from trackprep.energy import band_changes, bar_bands
from trackprep.models import Cue
from trackprep.moods import MoodModel
from trackprep.web.app import create_app

SR = 22050


def tone(hz, seconds, level=0.4):
    t = np.arange(int(seconds * SR)) / SR
    return (level * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_each_range_is_measured_on_its_own():
    samples = np.concatenate([tone(80, 4), tone(1000, 4), tone(8000, 4)])
    bands = bar_bands(samples, SR, [0.0, 2.0, 4.0, 6.0, 8.0, 10.0])
    assert [start for start, *_ in bands] == [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
    low, mid, high = (np.array([bar[i] for bar in bands]) for i in (1, 2, 3))
    assert low[0] - low[3] > 30 and mid[3] - mid[0] > 30 and high[5] - high[0] > 30
    assert bar_bands(samples, SR, []) == []


def test_a_range_coming_in_or_dropping_out_is_found_once_at_its_bar():
    # 24 bars: the lows drop out at bar 8 and come back at bar 16; the highs come in at bar 12.
    bands = [(i * 2.0, -40.0 if 8 <= i < 16 else -12.0, -15.0, -20.0 if i >= 12 else -45.0)
             for i in range(24)]
    assert band_changes(bands) == [(8, "low", -28.0), (12, "high", 25.0), (16, "low", 28.0)]


def test_a_small_move_or_a_short_track_is_not_a_change():
    steady = [(i * 2.0, -12.0 - (3.0 if i >= 10 else 0.0), -15.0, -20.0) for i in range(24)]
    assert band_changes(steady) == []
    assert band_changes(steady[:6]) == []


@pytest.fixture
def client(settings, store):
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        yield c


@pytest.fixture
def track(make_stored_track, store):
    made = make_stored_track("Artist", "Title")
    store.save_cues(made["id"], [Cue(1, 0.5, "Start", "#CCCCCC"), Cue(2, 30.0, "Drop", "#CC0000"),
                                 Cue(5, 12.0, "Breakdown?", "#00CCCC")])
    return made


def test_the_review_page_lists_each_tracks_cues_by_short_code_in_pad_order_with_its_time(client, track):
    """R109: in pad order, as the controller has them, each code with its time under it."""
    page = client.get("/").text
    chips = re.findall(r'class="cue[^"]*" data-seconds="([\d.]+)"[^>]*style="background: (#\w+);[^"]*" '
                       r'title="([^"]+)"[^>]*><b>([^<]+)</b><small>([^<]+)</small>', page)
    assert [(c[3], c[4], float(c[0]), c[1], c[2]) for c in chips] == [
        ("S", "0:00", 0.5, "#CCCCCC", "Start at 0:00, pad 1"),
        ("D", "0:30", 30.0, "#CC0000", "Drop at 0:30, pad 2"),
        ("B?", "0:12", 12.0, "#00CCCC", "Breakdown? at 0:12, pad 5")]


def test_the_cue_page_measures_the_ranges_once_for_an_older_track(client, track, store, monkeypatch):
    assert store.get_track(track["id"])["analysis"].bar_bands is None  # as stored before
    r = client.get(f"/tracks/{track['id']}/cues")
    data = json.loads(re.search(r"const D = (\{.*\});", r.text).group(1))
    analysis = store.get_track(track["id"])["analysis"]
    assert analysis.bar_bands is not None and len(analysis.bar_bands) == len(analysis.downbeats)
    assert len(data["bands"]) == len(analysis.downbeats)
    assert all(0.0 <= v <= 1.0 for bar in data["bands"] for v in bar)
    assert [c["letter"] for c in data["cues"]] == ["S", "D", "B?"]

    def boom(*a, **k):
        raise AssertionError("measured again")
    monkeypatch.setattr("trackprep.web.app.bar_bands", boom)
    assert client.get(f"/tracks/{track['id']}/cues").status_code == 200
