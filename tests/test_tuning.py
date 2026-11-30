"""Mood guesses relative to the library, weaker key guesses with a flag, and `reguess`."""
import numpy as np
import pytest
from mutagen.id3 import ID3

from trackprep import analysis, cli, flags, moods
from trackprep.analysis import estimate_key, estimate_key_scored
from trackprep.moods import MoodModel, baseline_from
from trackprep.pipeline import key_flags

GROUPS = [["dirty", "filthy"]]


# --- mood guesses relative to the library ---------------------------------------

def _library(fake_embedder, n=30, lean="dirty", seed=0):
    """`n` tracks that all sit near one prompt, as one prompt can sit near all dance music."""
    rng = np.random.default_rng(seed)
    return [fake_embedder.mix({lean: 1.0, "music": 0.6 + 0.4 * rng.random(),
                               "chill": 0.2 * rng.random(), "fresh": 0.2 * rng.random(),
                               "erotic": 0.2 * rng.random(), "exotic": 0.2 * rng.random()})
            for _ in range(n)]


def test_too_few_tracks_give_no_baseline(fake_embedder, prompts):
    few = _library(fake_embedder, n=moods.MIN_BASELINE_TRACKS - 1)
    assert baseline_from(few, fake_embedder, prompts) is None
    assert baseline_from(_library(fake_embedder), fake_embedder, {}) is None


def test_a_baseline_holds_each_words_usual_closeness(fake_embedder, prompts):
    baseline = baseline_from(_library(fake_embedder), fake_embedder, prompts)
    assert set(baseline) == set(prompts)
    assert baseline["dirty"][0] > baseline["chill"][0]  # the library leans dirty
    assert all(std >= 0 for _, std in baseline.values())


def test_a_word_every_track_scores_high_on_is_not_guessed_for_all_of_them(fake_embedder, prompts):
    library = _library(fake_embedder)
    baseline = baseline_from(library, fake_embedder, prompts)
    guesses = [MoodModel().predict(v, fake_embedder, prompts, GROUPS, baseline=baseline)
               for v in library]
    assert sum("dirty" in g for g in guesses) < len(library) / 2


def test_the_word_a_track_stands_out_on_is_guessed(fake_embedder, prompts):
    library = _library(fake_embedder)
    baseline = baseline_from(library, fake_embedder, prompts)
    standout = fake_embedder.mix({"dirty": 1.0, "music": 0.8, "erotic": 0.9})
    assert "erotic" in MoodModel().predict(standout, fake_embedder, prompts, GROUPS,
                                           baseline=baseline)


def test_at_most_two_words_are_guessed_and_one_per_scale(fake_embedder, prompts):
    library = _library(fake_embedder, lean="chill")
    baseline = baseline_from(library, fake_embedder, prompts)
    busy = fake_embedder.mix({"dirty": 1.0, "filthy": 0.9, "erotic": 0.9, "exotic": 0.9, "fresh": 0.9})
    words = MoodModel().predict(busy, fake_embedder, prompts, GROUPS, baseline=baseline)
    assert 1 <= len(words) <= moods.MAX_GUESSED
    assert not {"dirty", "filthy"} <= words


def test_without_a_baseline_the_fixed_threshold_still_decides(fake_embedder, prompts):
    assert MoodModel().predict(fake_embedder.vec_near("chill"), fake_embedder, prompts,
                               GROUPS) == {"chill"}
    assert MoodModel().predict(fake_embedder.vec_near("music"), fake_embedder, prompts,
                               GROUPS, baseline=None) == set()


def test_the_mood_model_is_not_the_untrained_checkpoint():
    assert moods.CLAP_MODEL != "laion/larger_clap_music"


# --- key -------------------------------------------------------------------------

def _chord(freqs, seconds=4, sr=22050, noise=0.0, seed=0):
    t = np.arange(int(seconds * sr)) / sr
    wave = sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs)
    if noise:
        wave = wave + noise * np.random.default_rng(seed).standard_normal(t.size)
    return (0.4 * wave).astype(np.float32)


def test_a_clear_key_scores_as_sure():
    key, fit = estimate_key_scored(_chord([261.63, 329.63, 392.00]), 22050)  # C major triad
    assert key == "C" and fit >= analysis.SURE_KEY_CORRELATION
    assert estimate_key(_chord([261.63, 329.63, 392.00]), 22050) == "C"


def test_silence_and_noise_still_have_no_key():
    assert estimate_key_scored(np.zeros(44100, dtype=np.float32), 22050) == (None, None)
    noise = (0.3 * np.random.default_rng(1).standard_normal(22050 * 4)).astype(np.float32)
    assert estimate_key_scored(noise, 22050) == (None, None)


def test_the_bar_for_naming_a_key_is_lower_than_the_bar_for_being_sure():
    assert analysis.MIN_KEY_CORRELATION < analysis.SURE_KEY_CORRELATION


def test_key_flags(sample_analysis):
    from dataclasses import replace
    assert key_flags(replace(sample_analysis, key=None)) == [flags.FLAG_NO_KEY]
    weak = replace(sample_analysis, key="Am", key_confidence=0.4)
    assert key_flags(weak) == ["The key (8A) is a weak guess. Check it by ear."]
    assert key_flags(replace(sample_analysis, key="Am", key_confidence=0.8)) == []
    assert key_flags(replace(sample_analysis, key="Am", key_confidence=None)) == []


def test_an_analysis_stored_before_confidence_was_kept_still_loads(store, sample_analysis):
    import json
    from pathlib import Path

    from trackprep.models import TrackName
    track_id = store.add_track("h", Path("/nowhere/a.mp3"), TrackName("A", "B", None), sample_analysis)
    row = store._db.execute("select analysis from tracks where id = ?", (track_id,)).fetchone()
    old = json.loads(row["analysis"])
    old.pop("key_confidence")
    store._db.execute("update tracks set analysis = ? where id = ?", (json.dumps(old), track_id))
    assert store.get_track(track_id)["analysis"].key_confidence is None


def test_a_key_the_owner_gives_clears_a_weak_key_flag(settings, store, make_stored_track):
    from fastapi.testclient import TestClient

    from trackprep.web.app import create_app
    track = make_stored_track("A", "B")
    store.set_flags(track["id"], ["The key (8A) is a weak guess. Check it by ear.", flags.FLAG_NO_MOODS])
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        assert c.post(f"/tracks/{track['id']}/key", json={"key": "9A"}).status_code == 200
    assert store.get_track(track["id"])["flags"] == [flags.FLAG_NO_MOODS]


# --- reguess ---------------------------------------------------------------------

@pytest.fixture
def reguess(settings, store, fake_embedder, monkeypatch):
    """Run `trackprep reguess` on the test folders with the fake mood model."""
    monkeypatch.setattr(cli, "load_settings", lambda: settings)

    def parts(store):
        model = MoodModel()
        model.fit(store.confirmed_examples(), store.vocabulary())
        return fake_embedder, model
    monkeypatch.setattr(cli, "_mood_parts", parts)
    return lambda: cli.main(["reguess"])


def test_reguess_gives_unchecked_tracks_words_and_leaves_checked_ones(
        reguess, store, fake_embedder, make_stored_track, capsys):
    fake_embedder.audio_vec = fake_embedder.vec_near("chill")
    blank = make_stored_track("A", "Blank")
    checked = make_stored_track("B", "Checked", words=("fresh",), confirmed=True)
    store.set_flags(blank["id"], [flags.FLAG_NO_MOODS])
    assert reguess() == 0
    words, _, confirmed = store.get_tags(blank["id"])
    assert words == {"chill"} and confirmed is False
    assert ID3(blank["path"])["TCON"].text[0] == "chill"
    assert store.get_track(blank["id"])["flags"] == []
    assert store.get_tags(checked["id"])[0] == {"fresh"}
    assert ID3(checked["path"])["TCON"].text[0] == "fresh"
    assert "Mood words changed on 1 tracks" in capsys.readouterr().out


def test_reguess_replaces_every_stored_embedding(reguess, store, fake_embedder, make_stored_track):
    fake_embedder.audio_vec = fake_embedder.vec_near("exotic")
    track = make_stored_track("A", "B")
    before = store.get_embedding(track["id"])
    reguess()
    after = store.get_embedding(track["id"])
    assert after.shape != before.shape or not np.allclose(after, before)
    assert np.allclose(after, np.asarray(fake_embedder.audio_vec, dtype=np.float32))


def test_reguess_flags_a_track_it_still_cannot_word(reguess, store, fake_embedder, make_stored_track):
    fake_embedder.audio_vec = fake_embedder.vec_near("music")
    track = make_stored_track("A", "B")
    reguess()
    assert store.get_tags(track["id"])[0] == set()
    assert store.get_track(track["id"])["flags"] == [flags.FLAG_NO_MOODS]


def test_reguess_skips_a_missing_file_and_carries_on(reguess, store, fake_embedder,
                                                    make_stored_track, capsys):
    fake_embedder.audio_vec = fake_embedder.vec_near("chill")
    gone = make_stored_track("A", "Gone")
    here = make_stored_track("B", "Here")
    gone["path"].unlink()
    assert reguess() == 0
    assert "file not found, skipped" in capsys.readouterr().out
    assert store.get_tags(here["id"])[0] == {"chill"}


def test_reguess_leaves_a_key_that_is_already_there(reguess, store, fake_embedder,
                                                   make_stored_track, sample_analysis):
    fake_embedder.audio_vec = fake_embedder.vec_near("chill")
    track = make_stored_track("A", "B")
    assert sample_analysis.key is not None
    reguess()
    assert store.get_track(track["id"])["analysis"].key == sample_analysis.key
