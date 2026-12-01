from dataclasses import replace

from trackprep.cues import groups, pick_cues, short_name, spots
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


def _named(a: Analysis, votes=None, moved=None) -> list[tuple[str, float]]:
    """(name, seconds) in time order, whatever pad each is on."""
    return sorted(((c.name, c.seconds) for c in pick_cues(a, votes, moved)), key=lambda c: c[1])


def _pads(a: Analysis, votes=None) -> list[tuple[int, str]]:
    return [(c.pad, c.name) for c in pick_cues(a, votes)]


def _secs(*spans):
    """(start, end, label) tuples -> Sections."""
    return [Section(s, e, label) for s, e, label in spans]


def test_the_best_four_are_on_pads_one_to_four_and_the_rest_follow(labelled_analysis):
    # intro 0-32, verse 32-64, chorus 64-96, break 96-128, chorus 128-160, bridge 160-192, outro 192-224
    cues = pick_cues(labelled_analysis)
    assert [(c.pad, c.name, c.seconds) for c in cues] == [
        (1, "Start", 0.0), (2, "Verse", 32.0), (3, "Chorus", 64.0), (4, "Outro", 192.0),
        (5, "Break", 96.0), (6, "Chorus 2", 128.0), (7, "Bridge", 160.0)]


def test_each_set_of_pads_is_in_time_order(labelled_analysis):
    cues = pick_cues(labelled_analysis)
    for pads in (cues[:4], cues[4:]):
        assert [c.seconds for c in pads] == sorted(c.seconds for c in pads)


def test_fewer_than_four_cues_fill_the_pads_from_one():
    a = _analysis(sections=_secs((0, 96, "intro"), (96, 224, "chorus")))
    assert _pads(a) == [(1, "Start"), (2, "Chorus")]


def test_a_beat_in_cue_is_one_of_the_best_four(labelled_analysis):
    a = replace(labelled_analysis, beats=[b for b in labelled_analysis.beats if b >= 17.5],
                downbeats=[d for d in labelled_analysis.downbeats if d >= 18.0])
    assert _pads(a)[:4] == [(1, "Start"), (2, "Beat in"), (3, "Chorus"), (4, "Outro")]


# --- drops and breakdowns, from where the bass goes ----------------------------------------

def _bars(duration: float, thin=(), bass_under_level: float = 2.0) -> list[tuple[float, float, float]]:
    """A bar every 2 s with full bass, except 20 dB down inside each (start, end) of `thin`."""
    levels = []
    for i in range(int(duration / 2.0)):
        t = i * 2.0
        out = any(a <= t < b for a, b in thin)
        levels.append((t, -22.0 if out else -12.0, (-34.0 if out else -14.0) + 2.0 - bass_under_level))
    return levels


DANCE = [(0, 32, "intro"), (32, 64, "chorus"), (64, 96, "verse"), (96, 128, "inst"),
         (128, 160, "chorus"), (160, 192, "verse"), (192, 224, "outro")]


def test_a_stripped_section_is_a_breakdown_and_the_return_is_a_drop():
    a = _analysis(sections=_secs(*DANCE), bar_levels=_bars(224.0, thin=[(64, 96)]))
    # The drop runs on through the full "chorus" after it; the full verse is its own cue.
    assert _named(a) == [("Start", 0.0), ("Chorus", 32.0), ("Breakdown", 64.0), ("Drop", 96.0),
                         ("Verse", 160.0), ("Outro", 192.0)]
    assert _pads(a)[:4] == [(1, "Start"), (2, "Breakdown"), (3, "Drop"), (4, "Outro")]


def test_drops_and_breakdowns_are_numbered():
    a = _analysis(sections=_secs(*DANCE), bar_levels=_bars(224.0, thin=[(32, 64), (128, 160)]))
    assert [n for n, _ in _named(a)] == ["Start", "Breakdown", "Drop", "Breakdown 2", "Drop 2", "Outro"]


def test_the_beat_coming_in_after_a_stripped_intro_is_a_drop():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 128, "chorus"), (128, 224, "verse")),
                  bar_levels=_bars(224.0, thin=[(0, 32)]))
    assert _named(a)[1] == ("Drop", 32.0)


def test_the_beat_first_coming_in_on_a_verse_is_not_a_drop():
    # As on Man in the Mirror: a stripped opening, the beat in on the verse, and the real
    # drop later, after a breakdown. The later one is the Drop, and the first breakdown is
    # not numbered 2.
    sections = _secs((0, 32, "verse"), (32, 96, "verse"), (96, 128, "verse"),
                     (128, 192, "chorus"), (192, 224, "outro"))
    a = _analysis(sections=sections, bar_levels=_bars(224.0, thin=[(0, 32), (96, 128)]))
    assert _named(a) == [("Start", 0.0), ("Breakdown", 96.0), ("Drop", 128.0), ("Outro", 192.0)]


def test_a_stripped_opening_keeps_the_models_words():
    sections = _secs((0, 32, "intro"), (32, 64, "chorus"), (64, 160, "inst"), (160, 224, "outro"))
    a = _analysis(sections=sections, bar_levels=_bars(224.0, thin=[(0, 64)]))
    # The stripped "chorus" before anything full is not a breakdown; the first full section
    # is a drop here because the model calls it an instrumental.
    assert _named(a) == [("Start", 0.0), ("Chorus", 32.0), ("Drop", 64.0), ("Outro", 160.0)]


def test_a_stripped_run_that_lasts_to_the_end_is_the_outro():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 128, "chorus"), (128, 176, "verse"),
                                 (176, 224, "chorus")),
                  bar_levels=_bars(224.0, thin=[(176, 224)]))
    assert _named(a) == [("Start", 0.0), ("Chorus", 32.0), ("Verse", 128.0), ("Outro", 176.0)]


def test_a_drop_goes_to_the_beat_the_kick_comes_in_on_when_told():
    a = _analysis(sections=_secs(*DANCE), bar_levels=_bars(224.0, thin=[(64, 96)]))
    from trackprep.cues import drop_spots
    assert drop_spots(a) == [96.0]
    assert ("Drop", 97.0) in _named(a, moved={96.0: 97.0})
    assert ("Breakdown", 64.0) in _named(a, moved={64.0: 65.0})  # only drops are moved


def test_a_song_with_no_stripped_section_keeps_the_models_words(labelled_analysis):
    full = replace(labelled_analysis, bar_levels=_bars(224.0))
    assert pick_cues(full) == pick_cues(labelled_analysis)


def test_a_track_with_no_bass_to_go_by_keeps_the_models_words():
    quiet_bass = _bars(224.0, thin=[(64, 96)], bass_under_level=20.0)
    a = _analysis(sections=_secs(*DANCE), bar_levels=quiet_bass)
    assert "Breakdown" not in [n for n, _ in _named(a)]


def test_a_section_too_short_to_judge_keeps_the_models_word():
    sections = _secs((0, 32, "intro"), (32, 64, "chorus"), (64, 70, "verse"), (70, 224, "chorus"))
    a = _analysis(sections=sections, bar_levels=_bars(224.0, thin=[(64, 70)]))
    assert "Breakdown" not in [n for n, _ in _named(a)]


def test_the_models_intro_and_outro_keep_their_names_even_when_stripped():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 64, "intro"), (64, 160, "chorus"),
                                 (160, 192, "outro"), (192, 224, "outro")),
                  bar_levels=_bars(224.0, thin=[(32, 64), (160, 224)]))
    assert [n for n, _ in _named(a)] == ["Start", "Drop", "Outro"]


def test_bar_levels_tell_a_bar_with_bass_from_one_without():
    import numpy as np
    from trackprep.energy import bar_levels
    sr = 22050
    t = np.arange(8 * sr) / sr
    low, high = np.sin(2 * np.pi * 60 * t), np.sin(2 * np.pi * 1000 * t)
    samples = (0.5 * np.where(t < 4, low, high)).astype(np.float32)
    levels = bar_levels(samples, sr, [0.0, 2.0, 4.0, 6.0])
    assert [start for start, _, _ in levels] == [0.0, 2.0, 4.0, 6.0]
    assert all(abs(level - levels[0][1]) < 1.0 for _, level, _ in levels)  # same loudness
    assert levels[0][2] - levels[3][2] > 30.0  # the bass is gone from the last bars
    assert bar_levels(samples, sr, []) == []


# --- short codes ---------------------------------------------------------------------------

def test_short_codes_for_cue_names():
    assert [short_name(n) for n in ("Start", "Breakdown", "Drop", "Drop 2", "Outro", "Verse 3")] == [
        "S", "B", "D", "D2", "O", "V3"]
    assert [short_name(n) for n in ("Beat in", "Bridge", "Break", "Inst 2", "Solo", "Chorus?")] == [
        "BI", "BR", "BK", "I2", "SO", "C?"]
    assert short_name("Breakdown 2?") == "B2?" and short_name("Lows out") == "L-"
    assert short_name("Something new") == "SO"  # an unknown name still gets a code


# --- section starts and extra cues from where the bands change -----------------------------

def _bands(duration: float, low_out=(), high_in_from=None) -> list[tuple[float, float, float, float]]:
    """A bar every 2 s: lows 25 dB down inside each (start, end) of `low_out`, highs 25 dB
    down before `high_in_from`."""
    bands = []
    for i in range(int(duration / 2.0)):
        t = i * 2.0
        low = -40.0 if any(a <= t < b for a, b in low_out) else -15.0
        high = -45.0 if high_in_from is not None and t < high_in_from else -20.0
        bands.append((t, low, -18.0, high))
    return bands


def test_a_section_start_moves_to_the_bar_where_the_lows_actually_come_back():
    # The model says the breakdown runs 64 to 96; the bass really comes back at 100, two bars on.
    a = _analysis(sections=_secs(*DANCE), bar_levels=_bars(224.0, thin=[(64, 100)]),
                  bar_bands=_bands(224.0, low_out=[(64, 100)]))
    names = dict(_named(a))
    assert names["Breakdown"] == 64.0 and names["Drop"] == 100.0


def test_a_start_that_already_sits_on_a_band_change_stays():
    a = _analysis(sections=_secs(*DANCE), bar_levels=_bars(224.0, thin=[(64, 96)]),
                  bar_bands=_bands(224.0, low_out=[(64, 96)]))
    assert dict(_named(a))["Drop"] == 96.0


def test_a_band_change_too_far_away_does_not_move_a_start():
    a = _analysis(sections=_secs(*DANCE), bar_levels=_bars(224.0, thin=[(64, 96)]),
                  bar_bands=_bands(224.0, low_out=[(64, 106)]))  # five bars late
    assert ("Drop", 96.0) in _named(a)


def test_a_band_change_no_section_starts_at_gets_a_cue_of_its_own():
    sections = _secs((0, 32, "intro"), (32, 160, "chorus"), (160, 224, "outro"))
    a = _analysis(sections=sections, bar_bands=_bands(224.0, high_in_from=96.0))
    assert _named(a) == [("Start", 0.0), ("Chorus", 32.0), ("Highs in", 96.0), ("Outro", 160.0)]
    assert pick_cues(a)[2].color == "#4466CC"


def test_band_cues_are_the_last_to_be_chosen():
    # Seven section cues and a band change: the band change takes the pad that is left.
    extra = replace_bands(labelled_analysis_like(), high_in_from=112.0)
    names = [c.name for c in pick_cues(extra)]
    assert len(names) == 8 and names.count("Highs in") == 1
    assert [c.name for c in pick_cues(extra)[:4]] == ["Start", "Verse", "Chorus", "Outro"]


def labelled_analysis_like() -> Analysis:
    labels = ["intro", "verse", "chorus", "break", "chorus", "bridge", "outro"]
    return _analysis(sections=[Section(i * 32.0, (i + 1) * 32.0, label)
                               for i, label in enumerate(labels)])


def replace_bands(a: Analysis, **kwargs) -> Analysis:
    return replace(a, bar_bands=_bands(a.duration, **kwargs))


def test_groups_without_bar_bands_are_the_models_own_starts(labelled_analysis):
    assert [start for start, _, _ in groups(labelled_analysis)] == [i * 32.0 for i in range(7)]


# --- votes from the agreement check ------------------------------------------------------

def test_spots_are_where_the_sections_change(labelled_analysis):
    assert spots(labelled_analysis) == [32.0, 64.0, 96.0, 128.0, 160.0, 192.0]
    assert spots(replace(labelled_analysis, bpm=0.0)) == []


def test_a_change_nothing_else_heard_is_marked_and_chosen_last(labelled_analysis):
    votes = {32.0: 2, 64.0: 0, 96.0: 1, 128.0: 2, 160.0: 1, 192.0: 2}
    # The first chorus got no votes, so the second one takes its place among the best four.
    assert _pads(labelled_analysis, votes) == [
        (1, "Start"), (2, "Verse"), (3, "Chorus 2"), (4, "Outro"),
        (5, "Chorus?"), (6, "Break"), (7, "Bridge")]


def test_an_unsure_way_out_keeps_its_pad_but_is_marked(labelled_analysis):
    votes = dict.fromkeys(spots(labelled_analysis), 2) | {192.0: 0}
    assert (4, "Outro?") in _pads(labelled_analysis, votes)


def test_a_spot_that_could_not_be_checked_is_not_marked(labelled_analysis):
    votes = dict.fromkeys(spots(labelled_analysis), None)
    assert pick_cues(labelled_analysis, votes) == pick_cues(labelled_analysis)


def test_unsure_cues_are_the_first_to_go_when_pads_run_out():
    labels = ["intro", "verse", "chorus", "verse", "chorus", "break", "chorus", "verse",
              "chorus", "inst", "chorus", "outro"]
    a = _analysis(duration=384.0, sections=[Section(i * 32.0, (i + 1) * 32.0, label)
                                             for i, label in enumerate(labels)])
    votes = dict.fromkeys(spots(a), 2) | {64.0: 0, 160.0: 0}  # first chorus, the break
    names = [n for n, _ in _named(a, votes)]
    assert len(names) == 8 and not any(n.endswith("?") for n in names)


def test_each_kind_has_its_own_color(labelled_analysis):
    colors = {c.name: c.color for c in pick_cues(labelled_analysis)}
    assert colors["Chorus"] == colors["Chorus 2"]
    assert colors["Break"] == colors["Bridge"]
    assert len({colors[n] for n in ("Start", "Verse", "Chorus", "Break", "Outro")}) == 5


def test_a_run_of_the_same_label_is_one_cue():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 64, "chorus"), (64, 96, "chorus"),
                                 (96, 160, "verse"), (160, 192, "chorus"), (192, 224, "outro")))
    assert _named(a) == [("Start", 0.0), ("Chorus", 32.0), ("Verse", 96.0), ("Chorus 2", 160.0),
                         ("Outro", 192.0)]


def test_without_an_outro_the_last_section_keeps_its_own_name():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 96, "verse"), (96, 160, "chorus"),
                                 (160, 192, "verse"), (192, 224, "chorus")))
    assert _named(a)[-1] == ("Chorus 2", 192.0)


def test_cues_snap_to_downbeats():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 63.4, "verse"), (63.4, 96, "chorus"),
                                 (96, 192, "verse"), (192, 224, "outro")))
    assert ("Chorus", 64.0) in _named(a)


def test_cue_snaps_to_nearest_beat_when_no_downbeat_within_two_beats():
    # Downbeats only every 8 s near the chorus: nearest downbeats to 61.3 are 56 and 64,
    # both more than 2 beats (1.0 s) away, so the cue lands on the nearest beat, 61.5.
    base = _analysis(sections=_secs((0, 32, "intro"), (32, 61.3, "verse"), (61.3, 96, "chorus"),
                                    (96, 192, "verse"), (192, 224, "outro")))
    sparse = [d for d in base.downbeats if not (56.0 < d < 64.0)]
    assert ("Chorus", 61.5) in _named(replace(base, downbeats=sparse))


def test_more_sections_than_pads_keeps_the_first_of_each_kind_and_the_way_out():
    labels = ["intro", "verse", "chorus", "verse", "chorus", "break", "chorus", "verse",
              "chorus", "inst", "chorus", "outro"]
    a = _analysis(duration=384.0, sections=[Section(i * 32.0, (i + 1) * 32.0, label)
                                             for i, label in enumerate(labels)])
    cues = pick_cues(a)
    names = [c.name for c in cues]
    assert len(cues) == 8 and [c.pad for c in cues] == list(range(1, 9))
    assert {"Start", "Verse", "Chorus", "Break", "Inst", "Outro"} <= set(names)
    assert "Chorus 5" not in names  # later repeats are what gets left out


def test_no_sections_falls_back_to_the_biggest_energy_changes():
    dbs = [-20.0] * 4 + [-14.0] * 2 + [-20.0] * 8  # +6 dB at 64 s, -6 dB at 96 s
    assert _named(_analysis(dbs=dbs)) == [("Start", 0.0), ("Energy up", 64.0), ("Energy down", 96.0)]


def test_energy_change_under_3db_does_not_count():
    dbs = [-20.0] * 4 + [-17.1] * 2 + [-20.0] * 8  # +2.9 dB, -2.9 dB
    assert _named(_analysis(dbs=dbs)) == [("Start", 0.0)]


def test_energy_change_of_exactly_3db_counts():
    dbs = [-20.0] * 4 + [-17.0] * 2 + [-20.0] * 8
    assert [n for n, _ in _named(_analysis(dbs=dbs))] == ["Start", "Energy up", "Energy down"]


def test_flat_track_gets_only_the_start():
    assert _named(flat_analysis(duration=240)) == [("Start", 0.0)]


def test_short_track_gets_only_the_start(labelled_analysis):
    a = replace(labelled_analysis, duration=20.0,
                beats=[b for b in labelled_analysis.beats if b < 20],
                downbeats=[d for d in labelled_analysis.downbeats if d < 20])
    assert _named(a) == [("Start", 0.0)]


def test_long_track_gets_only_the_start(labelled_analysis):
    assert _named(replace(labelled_analysis, duration=16 * 60.0)) == [("Start", 0.0)]


def test_exactly_fifteen_minutes_is_not_too_long(labelled_analysis):
    assert len(pick_cues(replace(labelled_analysis, duration=15 * 60.0))) == 7


def test_a_cue_within_four_bars_of_a_kept_one_is_dropped_alone():
    # The verse starts 4 s (2 bars) before the chorus; the chorus is picked first and stays.
    a = _analysis(sections=_secs((0, 60, "intro"), (60, 64, "verse"), (64, 96, "chorus"),
                                 (96, 128, "break"), (128, 224, "outro")))
    assert _named(a) == [("Start", 0.0), ("Chorus", 64.0), ("Break", 96.0), ("Outro", 128.0)]


def test_exactly_four_bars_apart_is_kept():
    a = _analysis(sections=_secs((0, 56, "intro"), (56, 64, "verse"), (64, 96, "chorus"),
                                 (96, 128, "break"), (128, 224, "outro")))
    assert ("Verse", 56.0) in _named(a)


def test_no_cue_sits_in_the_last_four_bars():
    a = _analysis(sections=_secs((0, 32, "intro"), (32, 64, "verse"), (64, 96, "chorus"),
                                 (96, 218, "break"), (218, 224, "outro")))
    assert _named(a)[-1] == ("Break", 96.0)


def test_start_is_the_first_bar_when_the_beat_starts_right_away(labelled_analysis):
    a = replace(labelled_analysis, beats=[b + 0.5 for b in labelled_analysis.beats],
                downbeats=[d + 1.0 for d in labelled_analysis.downbeats])
    assert pick_cues(a)[0] == Cue(1, 1.0, "Start", "#CCCCCC")


def test_a_first_bar_far_from_the_first_beat_is_not_the_start(labelled_analysis):
    a = replace(labelled_analysis, beats=[b + 0.5 for b in labelled_analysis.beats],
                downbeats=[d for d in labelled_analysis.downbeats if d >= 3.5])
    assert pick_cues(a)[0].seconds == 0.5


def test_a_beatless_opening_gets_start_at_the_top_and_a_beat_in_cue(labelled_analysis):
    a = replace(labelled_analysis, beats=[b for b in labelled_analysis.beats if b >= 17.5],
                downbeats=[d for d in labelled_analysis.downbeats if d >= 18.0])
    assert _named(a)[:3] == [("Start", 0.0), ("Beat in", 18.0), ("Verse", 32.0)]
    assert pick_cues(a)[0] == Cue(1, 0.0, "Start", "#CCCCCC")


def test_no_downbeats_uses_beats(labelled_analysis):
    assert _named(replace(labelled_analysis, downbeats=[]))[:2] == [("Start", 0.0), ("Verse", 32.0)]


def test_empty_grid_gives_start_at_zero(labelled_analysis):
    assert pick_cues(replace(labelled_analysis, beats=[], downbeats=[]))[0] == Cue(1, 0.0, "Start", "#CCCCCC")


def test_no_tempo_gets_only_the_start(labelled_analysis):
    # Analysis reports bpm 0.0 when it found no beat grid; nothing tempo-based can be placed.
    assert _named(replace(labelled_analysis, bpm=0.0)) == [("Start", 0.0)]
