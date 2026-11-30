"""The energy score uses its range on real, loud masters, and `reguess` re-scores tracks."""
import numpy as np
import pytest

from trackprep import cli, energy
from trackprep.energy import energy_score
from trackprep.moods import MoodModel

SR = 22050


def bursts(rate_hz, db, seconds=6, seed=1):
    """Noise bursts at `rate_hz`, at a mastered level of `db` dBFS RMS-ish."""
    t = np.arange(int(seconds * SR)) / SR
    gate = (np.mod(t * rate_hz, 1.0) < 0.5).astype(np.float32)
    noise = np.random.default_rng(seed).standard_normal(t.size).astype(np.float32)
    return noise * gate * np.float32(10 ** (db / 20))


def soft_pulse(seconds=6):
    """A slow, dark, loud pulse: a 110 Hz tone swelling twice a second."""
    t = np.arange(int(seconds * SR)) / SR
    swell = 0.5 + 0.5 * np.sin(2 * np.pi * 2 * t)
    return (0.5 * swell * np.sin(2 * np.pi * 110 * t)).astype(np.float32)


def test_two_equally_loud_tracks_can_sit_far_apart():
    busy = energy_score(bursts(rate_hz=8, db=-10), SR, bpm=128)
    sparse = energy_score(soft_pulse(), SR, bpm=128)
    assert busy - sparse >= 4  # loudness alone no longer pins both near the top


def test_a_faster_tempo_scores_no_lower():
    samples = bursts(rate_hz=4, db=-12)
    scores = [energy_score(samples, SR, bpm=bpm) for bpm in (80, 110, 140)]
    assert scores == sorted(scores) and scores[0] < scores[-1]


def test_without_a_tempo_the_other_parts_carry_the_score():
    samples = bursts(rate_hz=6, db=-10)
    assert 1 <= energy_score(samples, SR) <= 10
    assert energy_score(samples, SR, bpm=0) == energy_score(samples, SR, bpm=None)


def test_a_leveled_file_scores_as_it_did_before_leveling():
    master = bursts(rate_hz=5, db=-9)
    leveled = master * np.float32(10 ** (-6.0 / 20))  # leveling took 6 dB off
    assert energy_score(leveled, SR, bpm=120, level_offset_db=6.0) == energy_score(master, SR, bpm=120)


def test_the_weights_add_up_to_one():
    assert sum(energy._WEIGHTS.values()) == pytest.approx(1.0)


# --- reguess re-scores energy ----------------------------------------------------

@pytest.fixture
def reguess(settings, store, fake_embedder, monkeypatch):
    monkeypatch.setattr(cli, "load_settings", lambda: settings)

    def parts(store):
        model = MoodModel()
        model.fit(store.confirmed_examples(), store.vocabulary())
        return fake_embedder, model
    monkeypatch.setattr(cli, "_mood_parts", parts)
    fake_embedder.audio_vec = fake_embedder.vec_near("chill")
    return lambda: cli.main(["reguess"])


def test_reguess_rescores_an_unchecked_track_and_writes_it_to_the_file(
        reguess, store, make_stored_track, monkeypatch):
    from mutagen.id3 import ID3
    monkeypatch.setattr(cli, "energy_score", lambda *a, **k: 3)
    track = make_stored_track("A", "B", energy=7)
    assert reguess() == 0
    assert store.get_tags(track["id"])[1] == 3
    assert store.get_track(track["id"])["analysis"].energy == 3
    assert ID3(track["path"])["COMM::eng"].text[0] == "E3"


def test_reguess_leaves_the_energy_of_a_checked_track(reguess, store, make_stored_track,
                                                     monkeypatch):
    from mutagen.id3 import ID3
    monkeypatch.setattr(cli, "energy_score", lambda *a, **k: 3)
    track = make_stored_track("A", "B", energy=9, words=("fresh",), confirmed=True)
    reguess()
    assert store.get_tags(track["id"])[1] == 9
    assert ID3(track["path"])["COMM::eng"].text[0] == "E9"


def test_reguess_scores_a_leveled_file_at_its_mastered_level(reguess, store, make_stored_track,
                                                            monkeypatch):
    from trackprep.models import Leveling
    seen = {}

    def spy(samples, sr, bpm=None, level_offset_db=0.0):
        seen.update(bpm=bpm, offset=level_offset_db)
        return 5
    monkeypatch.setattr(cli, "energy_score", spy)
    track = make_stored_track("A", "B")
    store.set_leveling(track["id"], Leveling(-8.0, -4, True, None))  # 4 steps, 6 dB, taken off
    reguess()
    assert seen["offset"] == pytest.approx(6.0)
    assert seen["bpm"] == store.get_track(track["id"])["analysis"].bpm
