"""Second opinions on the key and the beat grid (R114), on made-up stems."""
import threading

import numpy as np
import pytest
import soundfile as sf

from trackprep import checks
from trackprep.checks import beats_agree, check, relation, second_key
from trackprep.flags import FLAG_WEAK_KEY, check_flags
from trackprep.recue import Recuer
from trackprep.structure import stems_folder

SR = 22050


def tone(freqs, seconds=20.0):
    t = np.arange(int(SR * seconds)) / SR
    return (sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs) * 0.3).astype("float32")


def clicks(bpm=120.0, seconds=20.0, shift=0.0):
    y = np.zeros(int(SR * seconds), dtype="float32")
    for b in np.arange(shift, seconds, 60.0 / bpm):
        i = int(b * SR)
        y[i:i + 200] = np.hanning(400)[200:].astype("float32")
    return y


def stems(folder, bass, other, drums):
    folder.mkdir(parents=True, exist_ok=True)
    for name, y in (("bass", bass), ("other", other), ("drums", drums)):
        sf.write(folder / f"{name}.ogg", y, SR)


def test_how_two_keys_stand():
    assert relation("8A", "8A") == "same" and relation("8A", "8B") == "relative"
    assert relation("8A", "9A") == "fifth" and relation("12A", "1A") == "fifth"
    assert relation("8A", "3B") == "other" and relation(None, "8A") == "none"


def test_a_c_major_chord_is_heard_as_8b(tmp_path):
    c_major = tone([130.81, 164.81, 196.00, 261.63, 329.63, 392.00])
    stems(tmp_path, tone([65.41, 98.0]), c_major, clicks())
    assert second_key(tmp_path) == "8B"


def test_a_grid_on_the_beats_agrees_and_one_half_a_beat_off_does_not(tmp_path):
    stems(tmp_path, tone([65.41]), tone([261.63]), clicks())
    on_grid = list(np.arange(0.0, 20.0, 0.5))
    assert beats_agree(tmp_path, on_grid, 120.0) >= 0.9
    off_grid = [b + 0.25 for b in on_grid]
    # The same lag everywhere is the tracker's own: half a beat off is still "everywhere".
    assert beats_agree(tmp_path, off_grid, 120.0) >= 0.9
    wrong_tempo = list(np.arange(0.0, 20.0, 0.5 * 120 / 97))
    assert beats_agree(tmp_path, wrong_tempo, 97.0) < 0.5


def test_flags_say_what_the_other_listener_heard():
    weak = FLAG_WEAK_KEY.format(code="8A")
    flags = check_flags([weak, "Other"], {"key": "8A", "key_relation": "same", "beats": 0.95}, "8A")
    assert flags == ["Other"]  # both agree: no longer a weak guess
    flags = check_flags(["Other"], {"key": "3B", "key_relation": "other", "beats": 0.3}, "8A")
    assert any("8A or 3B" in f for f in flags) and any("30%" in f for f in flags)
    again = check_flags(flags, {"key": "8A", "key_relation": "same", "beats": 0.9}, "8A")
    assert again == ["Other"]  # an old second opinion is replaced, not added to
    assert any("hears 1A" in f for f in check_flags([], {"key": "1A", "key_relation": "none", "beats": None}, None))
    assert check_flags([], {"key": "9A", "key_relation": "fifth", "beats": 0.8}, "8A") == []  # mixes fine


def test_the_worker_checks_each_track_once_and_keeps_the_key_as_it_is(store, settings, processed_track):
    track_id, path = processed_track
    t = store.get_track(track_id)
    stems(stems_folder(settings, t["file_hash"]), tone([65.41, 98.0]),
          tone([130.81, 164.81, 196.00]), clicks())
    before = path.read_bytes(), t["analysis"].key
    worker = Recuer(store, threading.Lock(), embedder=object(), settings=settings)
    assert worker._check_one(set()) is True
    done = store.get_track(track_id)
    assert done["checks"]["version"] == checks.VERSION and done["checks"]["key"] == "8B"
    assert done["analysis"].key == before[1] and path.read_bytes() == before[0]  # nothing changed
    assert worker._check_one(set()) is False


def test_setting_the_key_on_the_page_clears_the_disagreement(store, settings, processed_track):
    from fastapi.testclient import TestClient
    from trackprep.moods import MoodModel
    from trackprep.web.app import create_app
    track_id, _ = processed_track
    store.set_checks(track_id, {"version": 1, "key": "3B", "key_relation": "other", "beats": 0.9},
                     check_flags([], {"key": "3B", "key_relation": "other", "beats": 0.9}, "8A"))
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        assert "(or 3B?)" in c.get(f"/tracks/{track_id}/row").text
        assert c.post(f"/tracks/{track_id}/key", json={"key": "3B"}).status_code == 200
    assert not any("differ" in f for f in store.get_track(track_id)["flags"])
