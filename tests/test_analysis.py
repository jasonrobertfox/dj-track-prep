import math
import warnings

import numpy as np
import pytest

from trackprep.analysis import analyze, estimate_key
from trackprep.models import Section

SR = 22050
_NOTES = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9,
          "A#": 10, "B": 11}


def triad(root: str, quality: str, seconds: float = 4.0, sr: int = SR) -> np.ndarray:
    """Root, third and fifth as sines around octave 4 (C4 = MIDI 60)."""
    midi = 60 + _NOTES[root]
    third = 4 if quality == "major" else 3
    t = np.arange(int(seconds * sr)) / sr
    y = sum(np.sin(2 * np.pi * 440.0 * 2 ** ((m - 69) / 12) * t) for m in (midi, midi + third, midi + 7))
    return (0.2 * y).astype(np.float32)


class _Model:
    """A StructureModel that returns whatever it is given."""

    def __init__(self, bpm, beats, downbeats, sections=()):
        self.out = (bpm, beats, downbeats, list(sections))

    def run(self, path):
        return self.out


def test_analyze_uses_the_structure_model_it_is_given(make_mp3, fake_structure):
    path = make_mp3(seconds=60)
    a = analyze(path, fake_structure)
    assert a.bpm == fake_structure.bpm and a.sections == fake_structure.sections and 1 <= a.energy <= 10
    assert fake_structure.paths == [path]
    assert a.beats == fake_structure.beats and a.downbeats == fake_structure.downbeats


def test_analyze_fills_duration_curve_and_key(make_mp3, fake_structure):
    a = analyze(make_mp3(seconds=60), fake_structure)
    assert abs(a.duration - 60.0) < 0.2
    # Downbeats every 2 s from 0 to 58 s: blocks start every 16 s.
    assert [start for start, _ in a.energy_curve] == [0.0, 16.0, 32.0, 48.0]
    assert a.key in ("A", "Am")  # a lone 440 Hz sine has tonic A; major or minor is a toss-up


def test_analyze_emits_no_warnings(make_mp3, fake_structure):
    path = make_mp3(seconds=10)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        analyze(path, fake_structure)


def test_analyze_of_silence(make_mp3, fake_structure):
    a = analyze(make_mp3(seconds=10, kind="silence"), fake_structure)
    assert a.key is None and a.energy == 1
    assert all(db == -120.0 for _, db in a.energy_curve)


@pytest.mark.parametrize("bad", [0.0, -120.0, math.nan, math.inf])
def test_bad_bpm_is_estimated_from_the_beats(make_mp3, bad):
    beats = [i * 0.5 for i in range(20)]  # 120 bpm
    a = analyze(make_mp3(seconds=12), _Model(bad, beats, beats[::4]))
    assert a.bpm == pytest.approx(120.0)
    assert a.beats == beats


@pytest.mark.parametrize("beats", [[], [1.0]])
def test_bad_bpm_with_fewer_than_two_beats_gives_zero_and_an_empty_grid(make_mp3, beats):
    a = analyze(make_mp3(seconds=5), _Model(math.nan, beats, beats))
    assert a.bpm == 0.0 and a.beats == [] and a.downbeats == [] and a.energy_curve == []


def test_grid_is_sorted_and_every_downbeat_is_a_beat(make_mp3):
    beats = [2.0, 0.5, 1.0, 1.5, 0.0, 2.5, 3.0, 3.5]
    downbeats = [2.02, 0.0, 9.0]  # 2.02 snaps to the 2.0 beat; 9.0 is nowhere near a beat
    a = analyze(make_mp3(seconds=5), _Model(120, beats, downbeats))
    assert a.beats == sorted(beats)
    assert a.downbeats == [0.0, 2.0]
    assert isinstance(a.bpm, float) and a.bpm == 120.0


def test_sections_pass_through_unchanged(make_mp3):
    sections = [Section(0.0, 3.0, "intro"), Section(3.0, 5.0, "outro")]
    a = analyze(make_mp3(seconds=5), _Model(120, [0.5, 1.0], [0.5], sections))
    assert a.sections == sections


def test_estimate_key_on_a_major_triad():
    assert estimate_key(triad("C", "major"), 22050) == "C"


def test_estimate_key_on_a_minor_triad():
    assert estimate_key(triad("A", "minor"), 22050) == "Am"


def test_estimate_key_names_sharps():
    assert estimate_key(triad("F#", "minor"), 22050) == "F#m"


def test_estimate_key_of_silence_is_none():
    assert estimate_key(np.zeros(SR * 2, dtype=np.float32), SR) is None


@pytest.mark.parametrize("seed", range(6))
def test_estimate_key_of_noise_is_none(seed):
    noise = (0.1 * np.random.default_rng(seed).standard_normal(SR * 3)).astype(np.float32)
    assert estimate_key(noise, SR) is None


def test_duplicate_beats_are_merged_before_estimating_bpm(make_mp3):
    beats = [0.0, 0.0, 0.5, 0.5, 1.0, 1.0, 1.5]
    a = analyze(make_mp3(seconds=5), _Model(math.nan, beats, [0.0]))
    assert a.beats == [0.0, 0.5, 1.0, 1.5] and a.bpm == pytest.approx(120.0)


# -- long tracks skip section detection ---------------------------------------------------

class _MustNotRun:
    """A structure model that fails the test if it is asked for anything."""

    def run(self, path):
        pytest.fail("the structure model ran on a track over the length limit")


def test_track_over_the_length_limit_skips_the_structure_model(make_mp3, monkeypatch):
    from trackprep import cues

    monkeypatch.setattr(cues, "MAX_DURATION", 20.0)
    a = analyze(make_mp3(seconds=21, kind="clicks"), _MustNotRun())
    assert a.sections == []
    assert a.bpm > 0 and a.beats and a.downbeats
    assert a.duration > 20.0


def test_track_under_the_length_limit_uses_the_structure_model(make_mp3, monkeypatch):
    from trackprep import cues

    monkeypatch.setattr(cues, "MAX_DURATION", 20.0)
    model = _Model(120.0, [i * 0.5 for i in range(38)], [i * 2.0 for i in range(10)],
                   [Section(0.0, 10.0, "intro"), Section(10.0, 19.0, "chorus")])
    calls = []
    real_run = model.run

    def run(path):
        calls.append(path)
        return real_run(path)

    model.run = run
    a = analyze(make_mp3(seconds=19, kind="clicks"), model)
    assert len(calls) == 1
    assert [s.label for s in a.sections] == ["intro", "chorus"]

