from dataclasses import replace

from trackprep.cues import pick_cues
from trackprep.models import Analysis, Cue, Section

BLOCK = 16.0  # 8 bars at 120 bpm


def _analysis(duration: float = 224.0, sections=None, dbs=None, **overrides) -> Analysis:
    """120 bpm grid: a beat every 0.5 s, a downbeat every 2.0 s, an energy block every 16 s."""
    if sections is None:
        sections = [Section(0.0, duration, "inst")]
    if dbs is None:
        dbs = [-12.0] * int(duration / BLOCK)
    fields = dict(
        duration=duration, bpm=120.0, key=None,
        beats=[i * 0.5 for i in range(int(duration / 0.5))],
        downbeats=[i * 2.0 for i in range(int(duration / 2.0))],
        sections=sections, energy=5,
        energy_curve=[(i * BLOCK, db) for i, db in enumerate(dbs)],
    )
    fields.update(overrides)
    return Analysis(**fields)


def flat_analysis(duration: float, sections=None) -> Analysis:
    """No labels the cue picker knows and no energy change anywhere."""
    return _analysis(duration, sections=sections)


def _by_pad(a: Analysis) -> dict[int, float]:
    return {c.pad: c.seconds for c in pick_cues(a)}


def _secs(*spans):
    """(start, end, label) tuples -> Sections."""
    return [Section(s, e, label) for s, e, label in spans]


def test_full_structure_gets_eight_cues(labelled_analysis):
    # intro 0-32, verse 32-64, chorus 64-96, break 96-128, chorus 128-160, bridge 160-192, outro 192-224
    cues = {c.pad: c for c in pick_cues(labelled_analysis)}
    assert [cues[p].seconds for p in range(1, 9)] == [0.0, 64.0, 96.0, 192.0, 32.0, 128.0, 160.0, 222.0]
    assert cues[2].name == "Drop" and cues[2].color == "#CC0000"


def test_names_and_colors_are_fixed(labelled_analysis):
    assert [(c.pad, c.name, c.color) for c in pick_cues(labelled_analysis)] == [
        (1, "Start", "#CCCCCC"),
        (2, "Drop", "#CC0000"),
        (3, "Break", "#0000CC"),
        (4, "Outro", "#00CC00"),
        (5, "Build", "#CCCC00"),
        (6, "Drop 2", "#CC8800"),
        (7, "Break 2", "#00CCCC"),
        (8, "End", "#8800CC"),
    ]


def test_cues_snap_to_downbeats():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 63.4, "verse"), (63.4, 96, "chorus"),
                                 (96, 192, "verse"), (192, 224, "outro")))
    assert _by_pad(a)[2] == 64.0


def test_cue_snaps_to_nearest_beat_when_no_downbeat_within_two_beats():
    # Downbeats only every 8 s near the chorus: nearest downbeats to 61.3 are 56 and 64,
    # both more than 2 beats (1.0 s) away, so the cue lands on the nearest beat, 61.5.
    base = _analysis(sections=_secs((0, 32, "intro"), (32, 61.3, "verse"), (61.3, 96, "chorus"),
                                    (96, 192, "verse"), (192, 224, "outro")))
    sparse = [d for d in base.downbeats if not (56.0 < d < 64.0)]
    assert _by_pad(replace(base, downbeats=sparse))[2] == 61.5


def test_energy_fallback_when_no_chorus_label():
    # all labels "inst"; +6 dB at 64 s, -6 dB at 96 s -> pads 2 and 3 there
    dbs = [-20.0] * 4 + [-14.0] * 2 + [-20.0] * 8
    a = _analysis(sections=_secs((0, 64, "inst"), (64, 128, "inst"), (128, 224, "inst")), dbs=dbs)
    # Pad 5 falls back to the energy block before pad 2; pad 4 to the last section start.
    assert _by_pad(a) == {1: 0.0, 2: 64.0, 3: 96.0, 4: 128.0, 5: 48.0, 8: 222.0}


def test_energy_change_under_3db_does_not_count():
    dbs = [-20.0] * 4 + [-17.1] * 2 + [-20.0] * 8  # +2.9 dB, -2.9 dB
    a = _analysis(sections=_secs((0, 64, "inst"), (64, 128, "inst"), (128, 224, "inst")), dbs=dbs)
    assert sorted(_by_pad(a)) == [1, 4, 8]


def test_energy_change_of_exactly_3db_counts():
    dbs = [-20.0] * 4 + [-17.0] * 2 + [-20.0] * 8
    a = _analysis(sections=_secs((0, 64, "inst"), (64, 128, "inst"), (128, 224, "inst")), dbs=dbs)
    cues = _by_pad(a)
    assert cues[2] == 64.0 and cues[3] == 96.0


def test_chorus_label_with_energy_fallback_for_break():
    # No break or bridge label: pad 3 is the biggest fall after the chorus (-6 dB at 112 s).
    dbs = [-12.0] * 7 + [-18.0] * 7
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 64, "verse"), (64, 128, "chorus"),
                                 (128, 192, "verse"), (192, 224, "outro")), dbs=dbs)
    assert _by_pad(a) == {1: 0.0, 2: 64.0, 3: 112.0, 4: 192.0, 5: 32.0, 8: 222.0}


def test_energy_drop_with_break_label():
    # No chorus label: pad 2 from the +6 dB rise at 64 s, pad 3 from the break label after it.
    dbs = [-20.0] * 4 + [-14.0] * 10
    a = _analysis(sections=_secs((0, 64, "intro"), (64, 96, "inst"), (96, 128, "break"),
                                 (128, 192, "inst"), (192, 224, "outro")), dbs=dbs)
    assert _by_pad(a) == {1: 0.0, 2: 64.0, 3: 96.0, 4: 192.0, 5: 48.0, 8: 222.0}


def test_break_before_the_drop_is_not_used_for_pad_three():
    a = _analysis(sections=_secs((0, 32, "break"), (32, 64, "verse"), (64, 128, "chorus"),
                                 (128, 160, "bridge"), (160, 192, "verse"), (192, 224, "outro")))
    assert _by_pad(a)[3] == 128.0


def test_flat_track_gets_only_start_and_end():  # Review Focus 4
    assert [c.pad for c in pick_cues(flat_analysis(duration=240))] == [1, 8]


def test_flat_unlabelled_track_with_sections_gets_start_outro_end():
    # Review Focus 4: no chorus, break or outro label and no energy change. Nothing lands at an
    # arbitrary spot: pad 4 falls back to the start of the last section, the rest stay empty.
    a = flat_analysis(240, sections=_secs((0, 80, "inst"), (80, 160, "inst"), (160, 240, "inst")))
    assert _by_pad(a) == {1: 0.0, 4: 160.0, 8: 238.0}


def test_short_track_gets_only_start_and_end(labelled_analysis):
    a = replace(labelled_analysis, duration=20.0,
                beats=[b for b in labelled_analysis.beats if b < 20],
                downbeats=[d for d in labelled_analysis.downbeats if d < 20])
    assert _by_pad(a) == {1: 0.0, 8: 18.0}


def test_long_track_gets_only_start_and_end(labelled_analysis):
    a = replace(labelled_analysis, duration=16 * 60.0)
    assert _by_pad(a) == {1: 0.0, 8: 222.0}


def test_exactly_fifteen_minutes_is_not_too_long(labelled_analysis):
    assert len(pick_cues(replace(labelled_analysis, duration=15 * 60.0))) == 8


def test_pads_five_to_eight_never_change_pads_one_to_four(labelled_analysis):
    full = pick_cues(labelled_analysis)
    # Same drop, break and outro, but a gap before the chorus (no pad 5) and no second
    # chorus or bridge (no pads 6 and 7).
    sparse = replace(labelled_analysis, sections=_secs(
        (0, 32, "intro"), (32, 60, "verse"), (64, 96, "chorus"), (96, 128, "break"),
        (128, 160, "verse"), (160, 192, "verse"), (192, 224, "outro")))
    fewer = pick_cues(sparse)
    assert [c.pad for c in fewer] == [1, 2, 3, 4, 8]
    assert [c for c in fewer if c.pad <= 4] == [c for c in full if c.pad <= 4]


def test_pad_within_four_bars_of_a_kept_cue_is_dropped_with_its_dependants():
    # The chorus starts 4 s (2 bars) after pad 1, so pad 2 goes, and pads 3, 5, 6, 7 with it.
    a = _analysis(sections=_secs((0, 4, "intro"), (4, 64, "chorus"), (64, 96, "break"),
                                 (96, 128, "chorus"), (128, 160, "bridge"), (160, 224, "outro")))
    assert _by_pad(a) == {1: 0.0, 4: 160.0, 8: 222.0}


def test_build_too_close_to_the_drop_is_dropped_alone():
    a = _analysis(sections=_secs((0, 60, "intro"), (60, 64, "verse"), (64, 96, "chorus"),
                                 (96, 128, "break"), (128, 224, "outro")))
    assert _by_pad(a) == {1: 0.0, 2: 64.0, 3: 96.0, 4: 128.0, 8: 222.0}


def test_exactly_four_bars_apart_is_kept():
    a = _analysis(sections=_secs((0, 56, "intro"), (56, 64, "verse"), (64, 96, "chorus"),
                                 (96, 128, "break"), (128, 224, "outro")))
    assert _by_pad(a)[5] == 56.0


def test_outro_too_close_to_end_is_dropped():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 64, "verse"), (64, 96, "chorus"),
                                 (96, 218, "break"), (218, 224, "outro")))
    assert 4 not in _by_pad(a)


def test_no_downbeats_uses_beats_for_start_and_end(labelled_analysis):
    a = replace(labelled_analysis, downbeats=[])
    cues = _by_pad(a)
    assert cues[1] == 0.0 and cues[8] == 223.5


def test_empty_grid_gives_start_at_zero_and_no_end(labelled_analysis):
    a = replace(labelled_analysis, beats=[], downbeats=[])
    cues = pick_cues(a)
    assert cues[0] == Cue(1, 0.0, "Start", "#CCCCCC")
    assert 8 not in {c.pad for c in cues}


def test_result_is_sorted_by_pad_with_one_cue_per_pad(labelled_analysis):
    pads = [c.pad for c in pick_cues(labelled_analysis)]
    assert pads == sorted(set(pads))


def test_no_tempo_gets_only_start_and_end(labelled_analysis):
    # Analysis reports bpm 0.0 when it found no beat grid; nothing tempo-based can be placed.
    assert _by_pad(replace(labelled_analysis, bpm=0.0)) == {1: 0.0, 8: 222.0}
