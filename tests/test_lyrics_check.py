"""Checking Whisper's words against published lyrics (R111). The site is faked here; the
words are made up, so no song's lyrics are kept in the repository."""
from types import SimpleNamespace

import requests

from trackprep.lyrics import Line, Lyricist
from trackprep.lyrics_check import MIN_AGREEMENT, check, published

PUBLISHED = """Paper boats on a silver river
Carry every wish we never said
Paper boats on a silver river
Sinking slowly, sinking in my head"""


def heard():
    words = [(1.0, 1.3, "Paper"), (1.3, 1.6, "boats"), (1.6, 1.8, "on"), (1.8, 1.9, "a"),
             (1.9, 2.3, "silver"), (2.3, 2.8, "liver,")]
    words2 = [(3.0, 3.4, "Carry"), (3.4, 3.8, "every"), (3.8, 4.1, "dish"), (4.1, 4.3, "we"),
              (4.3, 4.6, "never"), (4.6, 5.0, "said")]
    return [Line(1.0, 2.8, " ".join(w for _, _, w in words), tuple(words)),
            Line(3.0, 5.0, " ".join(w for _, _, w in words2), tuple(words2))]


def test_misheard_words_are_put_right_and_whispers_timing_is_kept():
    fixed, agreed = check(heard(), PUBLISHED)
    assert [l.text for l in fixed] == ["Paper boats on a silver river,", "Carry every wish we never said"]
    assert [w[:2] for w in fixed[0].words] == [w[:2] for w in heard()[0].words]
    assert agreed == 1.0  # both heard lines matched a published line


def test_another_songs_lyrics_change_nothing():
    fixed, agreed = check(heard(), "Completely different words about the ocean and the night sky")
    assert agreed < MIN_AGREEMENT and fixed == heard()


def test_the_site_is_asked_for_the_song_by_name_only():
    asked = {}

    def get(url, params, headers, timeout):
        asked.update(url=url, params=params, ua=headers["User-Agent"])
        return SimpleNamespace(status_code=200, json=lambda: [{"instrumental": True},
                                                              {"plainLyrics": PUBLISHED}])
    assert published("Some Artist", "Some Song (feat. Someone )", get=get) == [PUBLISHED]
    assert asked["params"] == {"track_name": "Some Song", "artist_name": "Some Artist"}
    assert asked["url"].startswith("https://lrclib.net/") and "@" not in asked["ua"]


def test_offline_or_not_found_gives_nothing():
    def offline(*a, **k):
        raise requests.ConnectionError("no network")
    # Not reached (offline, busy, an odd answer) is None, to be asked again; not found is [].
    assert published("A", "B", get=offline) is None
    assert published("A", "B", get=lambda *a, **k: SimpleNamespace(status_code=503, json=lambda: {})) is None
    assert published("A", "B", get=lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: "odd")) is None
    assert published("A", "B", get=lambda *a, **k: SimpleNamespace(status_code=404, json=lambda: {})) == []
    assert published("A", "B", get=lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: [])) == []


def test_the_worker_keeps_whispers_words_when_the_song_is_not_found(store, settings, processed_track):
    track = store.get_track(processed_track[0])
    worker = Lyricist(store, settings, transcriber=object(), published=lambda artist, title: [])
    lines, checked = worker._check(track, heard())
    assert lines == heard() and checked == {"source": "LRCLIB", "agreed": None}
    worker = Lyricist(store, settings, transcriber=object(), published=lambda artist, title: ["other words", PUBLISHED])
    lines, checked = worker._check(track, heard())
    assert lines[1].text == "Carry every wish we never said" and checked["agreed"] > 0.8
    settings.lyrics_check = False
    assert Lyricist(store, settings, transcriber=object()).published is None


def test_a_remix_that_reorders_and_repeats_the_lines_still_matches_them():
    lines = [Line(1.0, 2.0, "Carry every dish we never said"), Line(3.0, 4.0, "ah, ah, ah, ah..."),
             Line(5.0, 6.0, "Paper boats on a silver liver"), Line(7.0, 8.0, "Paper boats on a silver river")]
    fixed, agreed = check(lines, PUBLISHED)
    assert [l.text for l in fixed] == ["Carry every wish we never said", "ah, ah, ah, ah...",
                                       "Paper boats on a silver river", "Paper boats on a silver river"]
    assert agreed == 0.75


def test_a_line_that_shares_only_half_its_words_is_left_as_heard():
    fixed, agreed = check([Line(0.0, 1.0, "Paper planes"), Line(1.0, 2.0, "Carry every dish we never said")],
                          PUBLISHED)
    assert fixed[0].text == "Paper planes" and agreed == 0.5


def test_when_the_site_is_not_reached_the_lines_are_kept_unchecked_and_checked_later(store, settings,
                                                                                      processed_track):
    from trackprep import lyrics
    track_id, _ = processed_track
    answers = [None, ["other words", PUBLISHED]]
    worker = Lyricist(store, settings, transcriber=object(), published=lambda artist, title: answers.pop(0))
    assert worker._check(store.get_track(track_id), heard()) is None  # not reached
    store.save_lyrics(track_id, lyrics.VERSION, [(0.0, 10.0)], heard(), None)
    assert store.unchecked_lyrics() == [track_id]
    assert worker._check_again() is True
    saved = store.get_lyrics(track_id)
    assert saved["checked"]["agreed"] == 1.0 and saved["lines"][1][2] == "Carry every wish we never said"
    assert saved["lines"][1][3][2] == [3.8, 4.1, "wish"]  # Whisper's time for the word, the published word
    assert store.unchecked_lyrics() == [] and worker._check_again() is False

