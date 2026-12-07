"""Two listeners that know nothing of the section model say whether the sound changes at a spot."""
import numpy as np
import pytest
import soundfile as sf

from trackprep import agreement
from trackprep.agreement import checked_cues, cue_flags, unsure_names, votes
from trackprep.models import Analysis, Cue, Section

SR = 22050
BAR = 2.0  # 120 bpm


class Listener:
    """Stands in for the mood model: a clip's embedding points along axis 0 or 1 by which
    of two tones it holds more of, so a clip pair across a tone change is far apart."""

    def __init__(self):
        self.calls = 0

    def clips(self, clips):
        self.calls += 1
        rows = []
        for clip in clips:
            spectrum = np.abs(np.fft.rfft(clip)) ** 2
            freqs = np.fft.rfftfreq(len(clip), 1 / agreement.CLAP_SR)
            low, high = spectrum[freqs < 600].sum(), spectrum[freqs >= 600].sum()
            v = np.array([low, high], dtype=np.float32)
            rows.append(v / np.linalg.norm(v))
        return np.array(rows)


@pytest.fixture
def two_part_track(tmp_path):
    """64 s at 120 bpm: a 220 Hz tone for 32 s, then a 1760 Hz tone with noise. One real change."""
    t = np.arange(int(64 * SR)) / SR
    noise = np.random.default_rng(3).standard_normal(t.size).astype(np.float32)
    first = 0.4 * np.sin(2 * np.pi * 220 * t) + 0.01 * noise
    second = 0.4 * np.sin(2 * np.pi * 1760 * t) + 0.1 * noise
    samples = np.where(t < 32, first, second).astype(np.float32)
    path = tmp_path / "two-part.wav"
    sf.write(path, samples, SR)
    analysis = Analysis(
        duration=64.0, bpm=120.0, key=None,
        beats=[i * 0.5 for i in range(128)], downbeats=[i * BAR for i in range(32)],
        sections=[Section(0, 16, "intro"), Section(16, 32, "verse"), Section(32, 64, "chorus")],
        energy=5, energy_curve=[])
    return path, analysis


def test_both_listeners_hear_the_real_change_and_neither_the_made_up_one(two_part_track):
    path, a = two_part_track
    assert votes(path, a, [16.0, 32.0], Listener()) == {16.0: 0, 32.0: 2}


def test_a_band_change_at_the_spot_is_a_third_vote(two_part_track):
    from dataclasses import replace
    path, a = two_part_track
    # The highs come in at bar 16 (32 s); nothing happens at bar 8 (16 s).
    bands = [(i * BAR, -15.0, -18.0, -20.0 if i >= 16 else -45.0) for i in range(32)]
    assert votes(path, replace(a, bar_bands=bands), [16.0, 32.0], Listener()) == {16.0: 0, 32.0: 3}


def test_the_made_up_change_is_marked_in_the_cues(two_part_track):
    path, a = two_part_track
    cues = checked_cues(path, a, Listener())
    assert [c.name for c in cues] == ["Start", "Beat in", "Chorus", "Verse?"]
    assert unsure_names(cues) == ["Verse"]


def test_nothing_is_checked_without_the_second_model(two_part_track):
    path, a = two_part_track
    assert votes(path, a, [16.0, 32.0], object()) == {16.0: None, 32.0: None}
    assert unsure_names(checked_cues(path, a, object())) == []


def test_a_spot_too_near_either_end_is_not_checked(two_part_track):
    path, a = two_part_track
    heard = votes(path, a, [4.0, 32.0, 60.0], Listener())
    assert heard[4.0] is None and heard[60.0] is None and heard[32.0] == 2


def test_no_tempo_or_no_bars_means_no_check(two_part_track):
    from dataclasses import replace
    path, a = two_part_track
    listener = Listener()
    assert votes(path, replace(a, bpm=0.0), [32.0], listener) == {32.0: None}
    assert votes(path, replace(a, downbeats=[]), [32.0], listener) == {32.0: None}
    assert votes(path, a, [], listener) == {}
    assert listener.calls == 0


def test_a_failed_check_still_gives_the_cues(two_part_track):
    path, a = two_part_track

    class Broken:
        def clips(self, clips):
            raise RuntimeError("model fell over")
    assert [c.name for c in checked_cues(path, a, Broken())] == ["Start", "Beat in", "Chorus", "Verse"]


def _kick_track(first_kick_beat: int):
    """32 s at 120 bpm: a 60 Hz thump on every beat from `first_kick_beat` on, a quiet
    1 kHz tone throughout."""
    t = np.arange(int(32 * SR)) / SR
    tone = 0.05 * np.sin(2 * np.pi * 1000 * t)
    in_beat = np.mod(t, 0.5) < 0.2
    kick = 0.6 * np.sin(2 * np.pi * 60 * t) * in_beat * (t >= first_kick_beat * 0.5)
    analysis = Analysis(
        duration=32.0, bpm=120.0, key=None,
        beats=[i * 0.5 for i in range(64)], downbeats=[i * BAR for i in range(16)],
        sections=[], energy=5, energy_curve=[])
    return (tone + kick).astype(np.float32), analysis


def test_a_drop_cue_moves_to_the_first_beat_with_the_kick_in():
    from trackprep.agreement import drop_beats
    samples, a = _kick_track(first_kick_beat=34)  # the kick comes in 2 beats after bar 8
    assert drop_beats(samples, a, [16.0]) == {16.0: 17.0}


def test_a_drop_cue_already_on_that_beat_is_left():
    from trackprep.agreement import drop_beats
    samples, a = _kick_track(first_kick_beat=32)
    assert drop_beats(samples, a, [16.0]) == {}


def test_a_drop_with_no_clear_first_beat_is_left():
    from trackprep.agreement import drop_beats
    samples, a = _kick_track(first_kick_beat=0)  # the kick never left
    assert drop_beats(samples, a, [16.0]) == {}
    assert drop_beats(samples, a, []) == {}


def test_unsure_names_strips_the_mark():
    cues = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 9.0, "Chorus 2?", "#CC0000")]
    assert unsure_names(cues) == ["Chorus 2"]


def test_the_pipeline_flags_unsure_cues_by_name():
    from trackprep.flags import UNSURE_CUES_START
    from trackprep.pipeline import cue_flags  # the pipeline uses the one in agreement
    cues = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 9.0, "Chorus 2?", "#CC0000"),
            Cue(3, 40.0, "Inst?", "#CC8800")]
    (flag,) = cue_flags(cues)
    assert flag.startswith(UNSURE_CUES_START) and flag.endswith(": Chorus 2, Inst.")
    assert cue_flags(cues[:1]) == []


def test_a_breakdown_that_is_not_8_16_or_32_bars_to_the_drop_is_flagged():
    from trackprep.agreement import with_cue_flags
    from trackprep.flags import BREAKDOWN_BARS_START, FLAG_BREAKDOWN_BARS
    start = Cue(0, 0.0, "Start", "#CCCCCC")
    cues = [start, Cue(2, 64.0, "Breakdown", "#CC0000"), Cue(3, 88.0, "Drop", "#CC0000")]
    assert cue_flags(cues, 120.0) == [FLAG_BREAKDOWN_BARS.format(bars=12)]  # 24 s at 120 bpm
    for phrase in (16.0, 32.0, 64.0):  # 8, 16 and 32 bars pass
        ok = [start, Cue(2, 64.0, "Breakdown", "#CC0000"), Cue(3, 64.0 + phrase, "Drop", "#CC0000")]
        assert cue_flags(ok, 120.0) == []
    standard = [start, Cue(2, 64.0, "Breakdown", "#CC0000"), Cue(3, 128.0, "Drop", "#CC0000")]
    assert cue_flags(standard, 120.0) == []
    near = [start, Cue(2, 64.0, "Breakdown", "#CC0000"), Cue(3, 130.0, "Drop", "#CC0000")]
    assert cue_flags(near, 120.0) == []  # 33 bars: the section model can be a bar out
    # Brought up to date: the old flag goes when the cues change, other flags stay.
    flags = with_cue_flags(["Other.", FLAG_BREAKDOWN_BARS.format(bars=12)], standard, 120.0)
    assert flags == ["Other."] and not any(f.startswith(BREAKDOWN_BARS_START) for f in flags)
