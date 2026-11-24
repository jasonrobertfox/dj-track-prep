import importlib.util
import sys

import numpy as np
import pytest

from trackprep.moods import (
    CLAP_MODEL,
    ClapEmbedder,
    _feature_array,
    MoodModel,
    apply_scale_rule,
    clap_windows,
    first_guess,
    read_clap_windows,
)
from trackprep.store import Store
from trackprep.models import TrackName

VOCAB = ["dirty", "filthy", "chill", "cool down", "exotic", "erotic", "fresh"]
GROUPS = [["dirty", "filthy"]]


def _noisy(vec, rng, noise=0.05):
    return (vec + rng.normal(0.0, noise, vec.shape)).astype(np.float32)


def _examples(emb, word, n_with, n_without, with_near="x", without_near="y", seed=0):
    """`n_with` tracks tagged {word} near `with_near`, `n_without` untagged near `without_near`."""
    rng = np.random.default_rng(seed)
    base_with = emb.vec_near(with_near) if isinstance(with_near, str) else with_near
    base_without = emb.vec_near(without_near) if isinstance(without_near, str) else without_near
    return ([(_noisy(base_with, rng), {word}) for _ in range(n_with)]
            + [(_noisy(base_without, rng), set()) for _ in range(n_without)])


# -- first guess ------------------------------------------------------------------


def test_first_guess_picks_the_closest_word(fake_embedder, prompts):
    assert first_guess(fake_embedder.vec_near("chill"), fake_embedder, prompts, GROUPS) == {"chill"}


def test_first_guess_returns_nothing_for_neutral_audio(fake_embedder, prompts):
    assert first_guess(fake_embedder.vec_near("music"), fake_embedder, prompts, GROUPS) == set()


def test_first_guess_returns_nothing_for_audio_unlike_every_prompt(fake_embedder, prompts):
    # Every similarity is 0, so all 8 softmax entries are 1/8, under 0.20.
    assert first_guess(fake_embedder.vec_near("x"), fake_embedder, prompts, GROUPS) == set()


def test_first_guess_keeps_every_word_at_or_above_point_two(fake_embedder, prompts):
    vec = fake_embedder.mix({"chill": 1.0, "fresh": 1.0})
    assert first_guess(vec, fake_embedder, prompts, GROUPS) == {"chill", "fresh"}


def test_at_most_three_words(fake_embedder, prompts):
    # Four nearly equal words, each near 0.25: all clear 0.20, the weakest is cut.
    vec = fake_embedder.mix({"chill": 1.0, "fresh": 0.995, "erotic": 0.99, "cool down": 0.985})
    assert first_guess(vec, fake_embedder, prompts, GROUPS) == {"chill", "fresh", "erotic"}


def test_first_guess_normalizes_the_audio_vector(fake_embedder, prompts):
    assert first_guess(7.5 * fake_embedder.vec_near("chill"), fake_embedder, prompts, GROUPS) == {"chill"}


def test_first_guess_with_no_prompts_is_empty(fake_embedder):
    assert first_guess(fake_embedder.vec_near("chill"), fake_embedder, {}, []) == set()


# -- one scale -------------------------------------------------------------------


def test_two_words_on_one_scale_never_both(fake_embedder, prompts):
    words = MoodModel().predict(fake_embedder.vec_between("dirty", "filthy", lean=0.6),
                                fake_embedder, prompts, GROUPS)
    assert words == {"filthy"}


@pytest.mark.parametrize("lean, kept", [(0.52, "filthy"), (0.48, "dirty")])
def test_scale_rule_keeps_the_higher_when_both_clear_the_threshold(fake_embedder, prompts,
                                                                  lean, kept):
    # At lean 0.52 the softmax gives about 0.69 / 0.31: both clear 0.20 on their own.
    vec = fake_embedder.vec_between("dirty", "filthy", lean=lean)
    assert first_guess(vec, fake_embedder, prompts, GROUPS) == {kept}
    assert MoodModel().predict(vec, fake_embedder, prompts, GROUPS) == {kept}


def test_scale_rule_runs_after_the_cap(fake_embedder, prompts):
    # Top three are filthy, dirty, chill; fresh is cut by the cap and stays cut
    # when the scale rule then drops dirty.
    vec = fake_embedder.mix({"filthy": 1.0, "dirty": 0.99, "chill": 0.98, "fresh": 0.97})
    assert first_guess(vec, fake_embedder, prompts, GROUPS) == {"filthy", "chill"}


def test_apply_scale_rule_drops_the_lower_score():
    words = {"dirty", "filthy", "chill"}
    assert apply_scale_rule(words, {"dirty": 0.3, "filthy": 0.6, "chill": 0.9},
                            GROUPS) == {"filthy", "chill"}
    assert apply_scale_rule(words, {"dirty": 0.7, "filthy": 0.6, "chill": 0.9},
                            GROUPS) == {"dirty", "chill"}
    assert words == {"dirty", "filthy", "chill"}  # input left alone


def test_apply_scale_rule_leaves_other_sets_alone():
    assert apply_scale_rule({"dirty", "chill"}, {"dirty": 0.9, "chill": 0.1},
                            GROUPS) == {"dirty", "chill"}
    assert apply_scale_rule({"chill", "fresh"}, {"chill": 0.5, "fresh": 0.5},
                            GROUPS) == {"chill", "fresh"}
    assert apply_scale_rule(set(), {}, GROUPS) == set()
    assert apply_scale_rule({"dirty", "filthy"}, {"dirty": 0.9, "filthy": 0.1},
                            []) == {"dirty", "filthy"}  # no groups, no rule


def test_scale_rule_keeps_the_higher_score_and_breaks_ties_by_rank():
    assert apply_scale_rule({"dirty", "filthy"}, {"dirty": 0.8, "filthy": 0.4},
                            GROUPS) == {"dirty"}
    assert apply_scale_rule({"dirty", "filthy"}, {"dirty": 0.4, "filthy": 0.8},
                            GROUPS) == {"filthy"}
    assert apply_scale_rule({"dirty", "filthy"}, {"dirty": 0.5, "filthy": 0.5},
                            GROUPS) == {"filthy"}
    # The rank comes from the group's order, not from the words.
    assert apply_scale_rule({"dirty", "filthy"}, {"dirty": 0.5, "filthy": 0.5},
                            [["filthy", "dirty"]]) == {"dirty"}


def test_scale_rule_applies_within_each_group_and_to_larger_groups():
    groups = [["a", "b", "c"], ["d", "e"]]
    scores = {"a": 0.3, "b": 0.9, "c": 0.5, "d": 0.2, "e": 0.2, "f": 0.1}
    assert apply_scale_rule({"a", "b", "c", "d", "e", "f"}, scores, groups) == {"b", "e", "f"}


def test_scale_rule_follows_a_renamed_word(fake_embedder, prompts):
    renamed = {("nasty" if w == "filthy" else w): t for w, t in prompts.items()}
    groups = [["dirty", "nasty"]]
    for lean in (0.4, 0.48, 0.5, 0.52, 0.6):
        vec = fake_embedder.vec_between("dirty", "filthy", lean=lean)
        words = MoodModel().predict(vec, fake_embedder, renamed, groups)
        assert len(words & {"dirty", "nasty"}) == 1, (lean, words)
        assert first_guess(vec, fake_embedder, renamed, groups) == words
    # At lean 0.52 both clear the threshold on their own: only the rule keeps them apart.
    vec = fake_embedder.vec_between("dirty", "filthy", lean=0.52)
    assert MoodModel().predict(vec, fake_embedder, renamed, groups) == {"nasty"}
    assert MoodModel().predict(vec, fake_embedder, renamed, []) == {"dirty", "nasty"}


# -- learning ---------------------------------------------------------------------


def test_word_is_not_learned_below_ten_examples(fake_embedder):
    model = MoodModel()
    model.fit(_examples(fake_embedder, "exotic", 9, 20), VOCAB)
    assert "exotic" not in model.learned_words()
    model.fit(_examples(fake_embedder, "exotic", 20, 9), VOCAB)
    assert "exotic" not in model.learned_words()


def test_word_is_learned_at_ten_with_and_ten_without(fake_embedder):
    model = MoodModel()
    model.fit(_examples(fake_embedder, "exotic", 10, 10), VOCAB)
    assert model.learned_words() == {"exotic"}


def test_learned_word_overrides_first_guess(fake_embedder, prompts):
    model = MoodModel()
    model.fit(_examples(fake_embedder, "exotic", 12, 12), VOCAB)
    probe = fake_embedder.vec_near("x")
    assert first_guess(probe, fake_embedder, prompts, GROUPS) == set()
    assert model.predict(probe, fake_embedder, prompts, GROUPS) == {"exotic"}


def test_learned_word_can_say_no_where_the_first_guess_says_yes(fake_embedder, prompts):
    probe = fake_embedder.mix({"chill": 1.2, "fresh": 1.0, "exotic": 1.0, "erotic": 1.0})
    # With chill in the softmax: chill ~0.57, the other three ~0.145 each.
    assert first_guess(probe, fake_embedder, prompts, GROUPS) == {"chill"}
    model = MoodModel()
    model.fit(_examples(fake_embedder, "chill", 12, 12, with_near="x", without_near=probe), VOCAB)
    assert model.learned_words() == {"chill"}
    # chill's model says no, and with chill out of the softmax the other three reach ~0.33.
    assert model.predict(probe, fake_embedder, prompts, GROUPS) == {"fresh", "exotic", "erotic"}


def test_cap_applies_across_learned_and_guessed_words(fake_embedder, prompts):
    model = MoodModel()
    model.fit(_examples(fake_embedder, "exotic", 12, 12), VOCAB)
    probe = fake_embedder.mix({"x": 1.0, "chill": 1.0, "fresh": 0.99, "erotic": 0.98,
                               "cool down": 0.97})
    # exotic's model is near 1.0; the four guessed words sit around 0.21 to 0.27.
    assert model.predict(probe, fake_embedder, prompts, GROUPS) == {"exotic", "chill", "fresh"}


def test_new_word_added_to_vocabulary_is_learnable(fake_embedder, prompts):
    assert "hypnotic" not in prompts
    model = MoodModel()
    model.fit(_examples(fake_embedder, "hypnotic", 9, 10), VOCAB + ["hypnotic"])
    assert "hypnotic" not in model.learned_words()
    probe = fake_embedder.vec_near("x")
    assert "hypnotic" not in model.predict(probe, fake_embedder, prompts, GROUPS)  # no prompt: never guessed
    model.fit(_examples(fake_embedder, "hypnotic", 10, 10), VOCAB + ["hypnotic"])
    assert model.learned_words() == {"hypnotic"}
    assert model.predict(probe, fake_embedder, prompts, GROUPS) == {"hypnotic"}


def test_word_outside_the_vocabulary_is_not_learned(fake_embedder):
    model = MoodModel()
    model.fit(_examples(fake_embedder, "spicy", 12, 12), VOCAB)
    assert model.learned_words() == set()


def test_fit_with_a_single_class_does_not_raise(fake_embedder):
    model = MoodModel()
    model.fit(_examples(fake_embedder, "chill", 25, 0), VOCAB)
    assert model.learned_words() == set()


def test_refit_forgets_words_that_no_longer_qualify(fake_embedder):
    model = MoodModel()
    model.fit(_examples(fake_embedder, "exotic", 12, 12), VOCAB)
    model.fit(_examples(fake_embedder, "exotic", 5, 12), VOCAB)
    assert model.learned_words() == set()


def test_fit_is_deterministic(fake_embedder):
    examples = _examples(fake_embedder, "exotic", 15, 15, seed=3)
    a, b = MoodModel(), MoodModel()
    a.fit(examples, VOCAB)
    b.fit(list(examples), VOCAB)
    a_exotic, b_exotic = a._state[1]["exotic"], b._state[1]["exotic"]
    np.testing.assert_array_equal(a_exotic.coef_, b_exotic.coef_)
    np.testing.assert_array_equal(a_exotic.intercept_, b_exotic.intercept_)


def test_fit_normalizes_vectors(fake_embedder):
    examples = _examples(fake_embedder, "exotic", 12, 12, seed=4)
    scaled = [(vec * (3.0 + i), words) for i, (vec, words) in enumerate(examples)]
    a, b = MoodModel(), MoodModel()
    a.fit(examples, VOCAB)
    b.fit(scaled, VOCAB)
    np.testing.assert_allclose(a._state[1]["exotic"].coef_, b._state[1]["exotic"].coef_,
                               rtol=1e-5)


# -- predict before and without learning ------------------------------------------


@pytest.mark.parametrize("weights", [
    {"chill": 1.0}, {"music": 1.0}, {"dirty": 0.48, "filthy": 0.52},
    {"chill": 1.0, "fresh": 0.995, "erotic": 0.99, "cool down": 0.985},
])
def test_predict_before_fit_and_after_empty_fit_is_the_first_guess(fake_embedder, prompts,
                                                                   weights):
    vec = fake_embedder.mix(weights)
    expected = first_guess(vec, fake_embedder, prompts, GROUPS)
    assert MoodModel().predict(vec, fake_embedder, prompts, GROUPS) == expected
    model = MoodModel()
    model.fit([], VOCAB)
    assert model.learned_words() == set()
    assert model.predict(vec, fake_embedder, prompts, GROUPS) == expected


def test_after_fit_a_prompt_outside_the_vocabulary_is_not_guessed(fake_embedder, prompts):
    model = MoodModel()
    model.fit([], [w for w in VOCAB if w != "chill"])
    assert model.predict(fake_embedder.vec_near("chill"), fake_embedder, prompts, GROUPS) == set()


def test_learns_from_the_store(settings, sample_analysis, fake_embedder, prompts):
    store = Store(settings.db_path)
    store.add_word("hypnotic")
    for i, (vec, words) in enumerate(_examples(fake_embedder, "hypnotic", 10, 10, seed=5)):
        tid = store.add_track(f"h{i}", settings.root / f"{i}.mp3", TrackName("A", f"T{i}", None),
                              sample_analysis)
        store.save_embedding(tid, vec * 4.0)  # stored un-normalized
        store.set_tags(tid, words, 5, True)
    model = MoodModel()
    model.fit(store.confirmed_examples(), store.vocabulary())
    assert model.learned_words() == {"hypnotic"}
    assert model.predict(fake_embedder.vec_near("x"), fake_embedder, prompts, GROUPS) == {"hypnotic"}


def test_fit_that_fails_part_way_leaves_the_previous_model_in_place(fake_embedder, prompts):
    model = MoodModel()
    model.fit(_examples(fake_embedder, "exotic", 12, 12), VOCAB)
    probe = fake_embedder.vec_near("x")
    broken = _examples(fake_embedder, "chill", 12, 12)
    broken[-1] = (np.zeros(3, dtype=np.float32), {"chill"})  # wrong length: cannot be stacked
    with pytest.raises(ValueError):
        model.fit(broken, ["chill"])
    assert model.learned_words() == {"exotic"}
    assert model.predict(probe, fake_embedder, prompts, GROUPS) == {"exotic"}


def test_fit_swaps_in_the_new_state_in_one_step(fake_embedder, prompts, monkeypatch):
    """While a fit is building, predict on another thread still sees the whole old model."""
    from trackprep import moods

    model = MoodModel()
    model.fit(_examples(fake_embedder, "exotic", 12, 12), VOCAB)
    probe = fake_embedder.vec_near("x")
    seen = []
    real = moods.LogisticRegression

    class Watching(real):
        def fit(self, X, y):
            seen.append((model.learned_words(), model.predict(probe, fake_embedder, prompts, GROUPS)))
            return super().fit(X, y)

    monkeypatch.setattr(moods, "LogisticRegression", Watching)
    model.fit(_examples(fake_embedder, "chill", 12, 12), ["chill"])
    assert seen == [({"exotic"}, {"exotic"})]
    assert model.learned_words() == {"chill"}


# -- CLAP embedder ----------------------------------------------------------------


def test_clap_windows_are_ten_seconds_centred_at_quarters():
    sr = 10
    samples = np.arange(100 * sr, dtype=np.float32)
    windows = clap_windows(samples, sr)
    assert [len(w) for w in windows] == [10 * sr] * 3
    assert [w[0] / sr for w in windows] == [20.0, 45.0, 70.0]


def test_clap_windows_stay_inside_a_short_track():
    sr = 10
    samples = np.arange(12 * sr, dtype=np.float32)
    windows = clap_windows(samples, sr)
    assert [len(w) for w in windows] == [10 * sr] * 3
    assert [w[0] / sr for w in windows] == [0.0, 1.0, 2.0]


def test_clap_windows_use_the_whole_track_once_under_ten_seconds():
    samples = np.arange(60, dtype=np.float32)
    windows = clap_windows(samples, 10)
    assert len(windows) == 1
    np.testing.assert_array_equal(windows[0], samples)


def test_read_clap_windows_reads_only_three_ten_second_windows(make_mp3, monkeypatch):
    import soundfile as sf

    from trackprep import moods

    path = make_mp3(seconds=120)
    file_sr = sf.info(str(path)).samplerate
    read = []
    real_read = sf.read

    def counting_read(file, *args, **kwargs):
        data, sr = real_read(file, *args, **kwargs)
        read.append(len(data))
        return data, sr

    monkeypatch.setattr(moods.sf, "read", counting_read)
    windows = read_clap_windows(path)
    assert sum(read) <= 30 * file_sr
    assert len(windows) == 3
    assert all(len(w) == 10 * moods.CLAP_SR for w in windows)
    assert all(w.dtype == np.float32 and w.ndim == 1 for w in windows)


def test_read_clap_windows_matches_the_in_memory_windows(make_mp3):
    from trackprep.analysis import load_audio
    from trackprep.moods import CLAP_SR

    path = make_mp3(seconds=40)
    expected = clap_windows(load_audio(path, sr=CLAP_SR), CLAP_SR)
    got = read_clap_windows(path)
    assert [len(w) for w in got] == [len(w) for w in expected]
    for a, b in zip(got, expected):
        assert np.max(np.abs(a - b)) < 0.05  # the same audio, give or take resampling edges


def test_read_clap_windows_uses_a_short_track_whole(make_mp3):
    from trackprep.moods import CLAP_SR

    windows = read_clap_windows(make_mp3(seconds=4))
    assert len(windows) == 1
    assert abs(len(windows[0]) - 4 * CLAP_SR) < 0.1 * CLAP_SR


def test_clap_embedder_without_the_models_extra_raises_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.setitem(sys.modules, "transformers", None)
    with pytest.raises(RuntimeError, match=r"scripts/install_wsl\.sh again"):
        ClapEmbedder()


def test_clap_embedder_with_a_broken_torch_raises_the_same_clear_error(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def broken(name, *args, **kwargs):
        if name in ("torch", "transformers"):
            raise ValueError("numpy.dtype size changed, may indicate binary incompatibility")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", broken)
    with pytest.raises(RuntimeError, match="binary incompatibility"):
        ClapEmbedder()


class _StandInTensor:
    """Just the part of a torch tensor `_feature_array` uses."""

    def __init__(self, values):
        self._values = np.asarray(values, dtype=np.float32)

    def cpu(self):
        return self

    def numpy(self):
        return self._values


class _StandInOutput:
    """Like transformers v5's BaseModelOutputWithPooling: features in `.pooler_output`."""

    def __init__(self, pooler_output, last_hidden_state=None):
        self.pooler_output = pooler_output
        self.last_hidden_state = last_hidden_state


def test_feature_array_takes_a_plain_tensor():
    # transformers v4: get_*_features returns the tensor itself.
    out = _feature_array(_StandInTensor([[1.0, 2.0], [3.0, 4.0]]))
    np.testing.assert_array_equal(out, [[1.0, 2.0], [3.0, 4.0]])


def test_feature_array_takes_pooler_output_from_an_output_object():
    # transformers v5: get_*_features returns an output object.
    result = _StandInOutput(_StandInTensor([[0.5, 0.75]]),
                            last_hidden_state=_StandInTensor([[9.0, 9.0, 9.0]]))
    np.testing.assert_array_equal(_feature_array(result), [[0.5, 0.75]])


def test_feature_array_treats_a_none_pooler_output_as_absent():
    value = _StandInTensor([[1.0]])
    value.pooler_output = None
    np.testing.assert_array_equal(_feature_array(value), [[1.0]])


def _clap_is_cached() -> bool:
    if importlib.util.find_spec("torch") is None or importlib.util.find_spec("transformers") is None:
        return False
    from huggingface_hub import try_to_load_from_cache

    return isinstance(try_to_load_from_cache(CLAP_MODEL, "config.json"), str)


@pytest.mark.slow
@pytest.mark.skipif(not _clap_is_cached(),
                    reason="torch/transformers (models extra) or the cached CLAP model missing")
def test_clap_embedder_on_real_audio(make_mp3):
    emb = ClapEmbedder()
    audio = emb.audio(make_mp3(seconds=30))
    text = emb.text("relaxed, mellow, laid-back music")
    assert audio.shape == text.shape and audio.ndim == 1
    assert abs(np.linalg.norm(audio) - 1.0) < 1e-5
    assert abs(np.linalg.norm(text) - 1.0) < 1e-5
