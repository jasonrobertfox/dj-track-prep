"""Lyrics and where the voice is, from each track's vocals stem (R111). The speech model is
replaced by a fake here: these tests cannot tell whether the real one hears well."""
import threading
from dataclasses import replace

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from trackprep import lyrics
from trackprep.lyrics import CLEAN_UNDER_DB, Line, Lyricist, clean_lines, vocal_bars, voiced_pieces
from trackprep.moods import MoodModel
from trackprep.structure import stems_folder
from trackprep.web.app import create_app


def bars(levels, step=2.0):
    """bar_stems with the vocals at `levels` dB, one bar every `step` seconds."""
    return [(i * step, -20.0, -20.0, v, -20.0) for i, v in enumerate(levels)]


class A:  # just what vocal_bars reads
    def __init__(self, levels, step=2.0):
        self.bar_stems = bars(levels, step)
        self.duration = len(levels) * step


def test_each_bar_is_judged_against_the_tracks_own_usual_vocal_level():
    out = vocal_bars(A([-20.0] * 10 + [-50.0] * 4 + [-30.0] * 2))
    assert len(out) == 16 and out[0][:2] == (0.0, 2.0) and out[-1][1] == 32.0
    assert out[0][2] == 0.0                      # the usual level
    assert out[10][2] == -40.0                   # under the floor: no voice, clean
    assert out[14][2] == -10.0                   # quieter, still a voice
    assert vocal_bars(A([])) == [] and vocal_bars(type("N", (), {"bar_stems": None, "duration": 0})()) == []


def test_only_the_bars_with_a_voice_are_heard_in_pieces_of_thirty_seconds_at_most():
    levels = vocal_bars(A([-20.0] * 20 + [-60.0] * 5 + [-20.0] * 3))
    pieces = voiced_pieces(levels)
    assert pieces[0] == (0.0, 28.0) and pieces[1] == (28.0, 40.0)  # 40 s of voice, cut
    assert pieces[-1] == (50.0, 56.0)                              # after the clean bars
    assert all(b - a <= 28.0 for a, b in pieces)


def test_made_up_lines_are_dropped_and_runs_cut_short():
    levels = vocal_bars(A([-20.0] * 5 + [-60.0] * 5))
    got = clean_lines([Line(9.0, 9.5, "real words here"),
                       Line(1.0, 2.0, "Hey, hey, hey, hey, hey, hey, hey"),
                       Line(3.0, 4.0, " Thank you for watching!"),
                       Line(12.0, 13.0, "words in a clean bar"),
                       Line(5.0, 6.0, "again"), Line(6.0, 7.0, "again"), Line(7.0, 8.0, "again"),
                       Line(8.0, 8.5, "again"), Line(8.5, 8.9, "again"),
                       Line(1.0, 2.0, "Hey, hey, hey, hey, hey, hey, hey")], levels)
    # A line said a fourth time in a row is Whisper stuck, not the song: three are kept.
    assert [l.text for l in got] == ["Hey, hey, hey, hey...", "again", "again", "again",
                                     "real words here"]


class FakeTranscriber:
    def __init__(self):
        self.heard = []

    def lines(self, y, pieces):
        self.heard.append(pieces)
        return [Line(a + 0.5, a + 2.0, f"line at {a:.0f}") for a, _ in pieces]


@pytest.fixture
def with_stems(settings, store, processed_track):
    track_id, _ = processed_track
    t = store.get_track(track_id)
    folder = stems_folder(settings, t["file_hash"])
    folder.mkdir(parents=True, exist_ok=True)
    sf.write(folder / "vocals.ogg", np.zeros(22050 * 4, dtype="float32"), 22050)
    a = t["analysis"]
    levels = [-20.0 if (i // 8) % 2 == 0 else -60.0 for i in range(len(a.downbeats))]
    store.set_stems(track_id, [(d, -20.0, -20.0, v, -20.0) for d, v in zip(a.downbeats, levels)], [])
    return track_id


def test_the_worker_makes_and_keeps_each_tracks_lyrics(settings, store, with_stems):
    fake = FakeTranscriber()
    worker = Lyricist(store, settings, transcriber=fake)
    assert worker.step() is True
    saved = store.get_lyrics(with_stems)
    assert saved["lines"] and saved["vocals"] and fake.heard
    assert store.lyrics_version(with_stems) == lyrics.VERSION
    assert worker.snapshot()["ready"] == 1
    assert worker.step() is False  # nothing left


def test_a_track_without_its_stems_waits(settings, store, processed_track):
    worker = Lyricist(store, settings, transcriber=FakeTranscriber())
    assert worker.step() is False and store.get_lyrics(processed_track[0]) is None


def test_with_no_speech_model_the_worker_stops_once_and_says_why(settings, store, with_stems):

    class Missing:
        def lines(self, y, pieces):
            raise OSError("openai/whisper-small is not in the local cache")
    worker = Lyricist(store, settings, transcriber=Missing())
    assert worker.step() is False and worker.off and worker.snapshot()["off"]
    assert worker.step() is False


def test_the_deck_gets_the_voice_and_the_lines(settings, store, with_stems):
    store.save_lyrics(with_stems, lyrics.VERSION, [(0.0, 16.0)], [Line(1.0, 3.0, "hello there")])
    with TestClient(create_app(settings, store, MoodModel()), base_url="http://localhost") as c:
        g = c.get(f"/tracks/{with_stems}/grid").json()
    assert g["lyrics"] == {"vocals": [[0.0, 16.0]], "lines": [[1.0, 3.0, "hello there", []]], "checked": None}
    assert g["voice"] and all(len(v) == 3 for v in g["voice"])


def test_lyrics_are_kept_in_the_record_and_go_with_the_track(store, processed_track):
    track_id, path = processed_track
    before = path.read_bytes()
    store.save_lyrics(track_id, 1, [(0.0, 10.0)], [Line(1.0, 2.0, "x")])
    assert path.read_bytes() == before  # never in the music file
    store.delete_track(track_id)
    assert store.get_lyrics(track_id) is None


def test_a_phrase_whisper_gets_stuck_on_is_cut_after_three():
    got = clean_lines([Line(1.0, 4.0, "We have eyes, we have eyes, we have eyes, we have eyes, we have eyes")])
    assert [l.text for l in got] == ["We have eyes, we have eyes, we have eyes..."]
    assert clean_lines([Line(1.0, 2.0, "Thank you very much for watching.")]) == []


def test_a_long_line_is_split_where_it_pauses_and_timed_across_its_span():
    text = ("You may be invisible, Make a shape that breaks my day, Your smile is a residue, "
            "Throw a shadow that holds my hand, And I hide in the dark of you")
    got = clean_lines([Line(90.0, 110.0, text)])
    assert len(got) > 1 and all(len(l.text) <= 70 for l in got)
    assert got[0].start == 90.0 and got[-1].end == 110.0
    assert [l.start for l in got] == sorted(l.start for l in got)
    assert " ".join(l.text for l in got).replace(",", "") == text.replace(",", "")



def test_a_held_letter_and_a_run_of_a_clipped_word_are_cut():
    got = clean_lines([Line(1.0, 2.0, "R" + "r" * 300),
                       Line(3.0, 4.0, "Drippin', drippin', drippin', drippin', drippin', drippin'"),
                       Line(5.0, 6.0, "Sooooo good")])
    assert [l.text for l in got] == ["Drippin', drippin', drippin', drippin'...", "Sooo good"]


# --- found in review, and word timing -----------------------------------------------------

def test_a_track_with_no_singing_has_no_voice_anywhere():
    assert all(lv == -40.0 for _, _, lv in vocal_bars(A([-120.0] * 40)))   # a silent stem
    assert voiced_pieces(vocal_bars(A([-45.0, -42.0, -47.0, -44.0] * 10))) == []  # bleed only


def test_a_short_vocal_hook_does_not_make_the_rest_of_the_track_voice():
    levels = vocal_bars(A([-45.0] * 40 + [-18.0] * 8 + [-36.0] * 40))
    voiced = [(a, b) for a, b, lv in levels if lv > -CLEAN_UNDER_DB]
    assert voiced == [(a, b) for a, b, _ in levels[40:48]]  # only the hook


def test_words_are_put_into_lines_at_pauses_and_full_stops():
    from trackprep.lyrics import lines_from_words
    words = [(0.0, 0.3, " It's"), (0.3, 0.6, " true."), (0.7, 1.0, " I"), (1.0, 1.4, " crave"),
             (1.4, 1.8, " you"), (3.0, 3.4, " Dripping")]
    got = lines_from_words(words)
    assert [l.text for l in got] == ["It's true.", "I crave you", "Dripping"]
    assert got[1].words == ((0.7, 1.0, "I"), (1.0, 1.4, "crave"), (1.4, 1.8, "you"))
    assert (got[1].start, got[1].end) == (0.7, 1.8)


def test_a_cut_run_keeps_the_times_of_the_words_it_keeps():
    from trackprep.lyrics import lines_from_words
    words = [(i * 0.3, i * 0.3 + 0.3, " hey,") for i in range(8)]
    got = clean_lines(lines_from_words(words))
    assert got[0].text == "hey, hey, hey, hey..." and len(got[0].words) == 4
    assert got[0].end == got[0].words[-1][1] == 1.2


def test_a_held_letter_keeps_its_case_and_numbers_are_left_alone():
    got = clean_lines([Line(0.0, 2.0, "Ooooooh yeah, won 10000")])
    assert got[0].text == "Ooooh yeah, won 10000"  # three of the held letter, as written


def test_the_words_are_kept_in_the_record(store, processed_track):
    track_id, _ = processed_track
    store.save_lyrics(track_id, lyrics.VERSION, [(0.0, 5.0)],
                      [Line(1.0, 1.8, "I crave you", ((1.0, 1.2, "I"), (1.2, 1.5, "crave"), (1.5, 1.8, "you")))])
    assert store.get_lyrics(track_id)["lines"] == [[1.0, 1.8, "I crave you",
                                                    [[1.0, 1.2, "I"], [1.2, 1.5, "crave"], [1.5, 1.8, "you"]]]]


def test_a_long_line_said_again_and_again_is_kept_three_times():
    from trackprep.lyrics import lines_from_words
    sentence = "we keep on running through the night and never look back at what we left behind".split()
    words, t = [], 0.0
    for _ in range(6):
        for w in sentence:
            words.append((t, t + 0.2, w))
            t += 0.21
        t += 1.0
    got = clean_lines(lines_from_words(words))
    assert len(got) == 6  # three times, each split in two to fit under the waveform

