import zipfile

import pytest
from fastapi.testclient import TestClient

from trackprep import status
from trackprep.moods import MoodModel
from trackprep.playlist import Entry, PlaylistError
from trackprep.status import File, score, words_of
from trackprep.web.app import create_app

WHEN = "2026-11-30T12:00:00"


def _put(folder, name, data=b"x"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)


def _zip(folder, name, entries):
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / name, "w") as z:
        for arc in entries:
            z.writestr(arc, b"x")


def _titles(rows):
    return [r["title"] for r in rows]


# --- words and scores ------------------------------------------------------------

def test_words_drop_case_accents_punctuation_and_filler():
    assert words_of("Bakermat - Baianá (Official Video) (192k)") == {"bakermat", "baiana"}
    assert words_of("Somebody’s Watching Me") == words_of("Somebody's Watching Me")
    assert words_of("H.S.K.T.") == words_of("Sylvan Esso - H.S.K.T") - {"sylvan", "esso"} == {"hskt"}
    assert words_of("The") == {"the"}  # all filler: keep what there is


def test_the_exact_name_scores_full_marks():
    assert score("Tulum", "Vandelux", words_of("Tulum - Vandelux (192k)")) == pytest.approx(1.0)


def test_a_guest_credit_in_the_title_does_not_count_against_a_match():
    assert score("Hope (feat. Winona Oak)", "The Chainsmokers",
                 words_of("Hope - The Chainsmokers (192k)")) >= status.HAVE_SCORE


def test_different_version_words_are_never_a_clear_match():
    s = score("Never Say Never (Extended Mix)", "Basement Jaxx",
              words_of("Basement Jaxx - Never Say Never ft. ETML - Basement Jaxx"))
    assert status.MAYBE_SCORE <= s < status.HAVE_SCORE


def test_an_unrelated_file_scores_low():
    assert score("Tadow", "Masego", words_of("Came Here for Love - Sigala")) < status.MAYBE_SCORE


# --- the view --------------------------------------------------------------------

@pytest.fixture
def view(settings, store):
    def build(entries):
        settings.playlist = "PLx"
        store.save_playlist(entries, WHEN)
        return status.build(settings, store)
    return build


def test_a_song_with_no_file_is_needed_with_a_link(view):
    v = view([Entry("abc", "Tadow", "Masego", "8:06")])
    assert _titles(v["need"]) == ["Tadow"] and v["have"] == []
    assert v["need"][0]["url"] == "https://music.youtube.com/watch?v=abc"
    assert v["on_playlist"] == 1 and v["read_at"] == WHEN


def test_a_song_inside_a_zip_is_at_the_first_step(view, settings):
    _zip(settings.inbox, "pack.zip", ["Tulum - Vandelux (192k).mp3", "notes.txt"])
    v = view([Entry("a", "Tulum", "Vandelux", "3:46")])
    (row,) = v["have"]
    assert row["step"] == status.IN_ZIP and row["where"] == "Inside pack.zip"
    assert v["need"] == [] and v["extra"] == []


def test_a_loose_file_is_at_the_second_step(view, settings):
    _put(settings.inbox, "Clearest Blue.mp3")
    v = view([Entry("a", "Clearest Blue", "CHVRCHES", "3:54")])
    assert v["have"][0]["step"] == status.UNPACKED


def test_a_processed_track_is_at_the_third_step_and_the_fourth_once_checked(
        view, settings, store, make_stored_track):
    track_id = make_stored_track("Vandelux", "Tulum")["id"]
    v = view([Entry("a", "Tulum", "Vandelux", "3:46")])
    assert v["have"][0]["step"] == status.PROCESSED
    words, energy, _ = store.get_tags(track_id)
    store.set_tags(track_id, words, energy, confirmed=True)
    assert status.build(settings, store)["have"][0]["step"] == status.CHECKED


def test_a_parked_file_is_a_problem_with_its_reason(view, settings):
    _put(settings.needs_attention, "Tulum - Vandelux.mp3")
    _put(settings.needs_attention, "Tulum - Vandelux.mp3.txt", b"Could not read this file as audio\n")
    v = view([Entry("a", "Tulum", "Vandelux", "3:46")])
    assert v["have"] == [] and v["need"] == []
    assert v["problems"][0]["problem"] == "Could not read this file as audio"


def test_two_remixes_each_find_their_own_file(view, settings):
    _put(settings.inbox, "Somebody Special (Leon Lour Remix).mp3")
    _put(settings.inbox, "Somebody Special (Leon Lour Remix - Instrumental).mp3")
    v = view([Entry("a", "Somebody Special (Leon Lour Remix)", "Nina Nesbitt", "6:36"),
              Entry("b", "Somebody Special (Leon Lour Remix - Instrumental)", "Nina Nesbitt", "6:38")])
    files = {r["title"]: r["file"] for r in v["have"]}
    assert files == {
        "Somebody Special (Leon Lour Remix)": "Somebody Special (Leon Lour Remix).mp3",
        "Somebody Special (Leon Lour Remix - Instrumental)":
            "Somebody Special (Leon Lour Remix - Instrumental).mp3"}


def test_a_close_but_different_version_is_not_sure_not_have(view, settings):
    _put(settings.inbox, "California Dreamin (Extended Mix).mp3")
    v = view([Entry("a", "California Dreamin (Calvo Remix)", "Freischwimmer", "5:19")])
    assert _titles(v["unsure"]) == ["California Dreamin (Calvo Remix)"]
    assert v["unsure"][0]["file"] == "California Dreamin (Extended Mix).mp3"
    assert v["have"] == [] and v["need"] == []


def test_a_file_the_playlist_never_had_is_listed_and_left_alone(view, settings):
    _put(settings.inbox, "Turn Me On (Baile House).mp3")
    v = view([Entry("a", "Tulum", "Vandelux", "3:46")])
    assert [r["file"] for r in v["extra"]] == ["Turn Me On (Baile House).mp3"]
    assert (settings.inbox / "Turn Me On (Baile House).mp3").exists()


def test_a_missing_folder_is_not_an_error(view):
    v = view([Entry("a", "Tulum", "Vandelux", "3:46")])
    assert _titles(v["need"]) == ["Tulum"]


def test_file_words_ignore_the_extension():
    assert File("Lucky Luke - F.E.E.L.mp3", "x", 2).words == {"lucky", "luke", "feel"}


# --- the playlist record only grows ----------------------------------------------

def test_a_song_that_leaves_the_playlist_keeps_its_file_and_its_record(view, settings, store):
    _put(settings.inbox, "Tulum - Vandelux.mp3")
    view([Entry("a", "Tulum", "Vandelux", "3:46"), Entry("b", "Tadow", "Masego", "8:06")])
    store.save_playlist([Entry("c", "Kylie", "Kerala Dust", "6:19")], "2026-12-01T09:00:00")
    v = status.build(settings, store)
    assert (settings.inbox / "Tulum - Vandelux.mp3").exists()
    assert _titles(v["have"]) == ["Tulum"]  # still shown with its file
    assert _titles(v["need"]) == ["Kylie"]  # Tadow left the playlist with no file: not chased
    assert _titles(v["left"]) == ["Tadow"]
    assert v["on_playlist"] == 1
    kept = {i["title"]: i for i in store.playlist_items()}
    assert kept["Tulum"]["on_playlist"] is False and kept["Tulum"]["first_seen"] == WHEN
    assert kept["Kylie"]["on_playlist"] is True


def test_an_empty_reading_changes_nothing(store):
    store.save_playlist([Entry("a", "Tulum", "Vandelux", "3:46")], WHEN)
    store.save_playlist([], "2026-12-01T09:00:00")
    assert [i["on_playlist"] for i in store.playlist_items()] == [True]
    assert store.playlist_read_at() == WHEN


def test_a_song_seen_again_keeps_when_it_was_first_seen(store):
    store.save_playlist([Entry("a", "Tulum", "Vandelux", "3:46")], WHEN)
    store.save_playlist([Entry("a", "Tulum (Edit)", "Vandelux", "3:40")], "2026-12-01T09:00:00")
    (item,) = store.playlist_items()
    assert item["first_seen"] == WHEN and item["last_seen"] == "2026-12-01T09:00:00"
    assert item["title"] == "Tulum (Edit)"


# --- the page --------------------------------------------------------------------

def _client(settings, store, read):
    return TestClient(create_app(settings, store, MoodModel(), read_playlist=read),
                      base_url="http://localhost")


def test_the_page_puts_needed_songs_first_with_a_copy_link(settings, store):
    settings.playlist = "PLx"
    _put(settings.inbox, "Tulum - Vandelux.mp3")
    store.save_playlist([Entry("a", "Tulum", "Vandelux", "3:46"),
                         Entry("xyz", "Tadow <b>", "Masego", "8:06")], WHEN)
    with _client(settings, store, lambda link: []) as c:
        html = c.get("/status").text
    assert html.index("Still needed") < html.index("Tadow") < html.index("Have a file") < html.index("Tulum")
    assert 'data-link="https://music.youtube.com/watch?v=xyz"' in html
    assert "Copy YouTube Music link" in html
    assert "Tadow &lt;b&gt;" in html and "Tadow <b>" not in html


def test_the_page_says_so_when_no_playlist_is_set(settings, store):
    with _client(settings, store, lambda link: []) as c:
        assert "No playlist is set" in c.get("/status").text
        assert c.post("/status/refresh").status_code == 400


def test_refresh_reads_the_playlist_into_the_record(settings, store):
    settings.playlist = "PLx"
    asked = []

    def read(link):
        asked.append(link)
        return [Entry("a", "Tulum", "Vandelux", "3:46")]
    with _client(settings, store, read) as c:
        r = c.post("/status/refresh")
        assert r.status_code == 200 and r.json() == {"entries": 1}
        assert "Tulum" in c.get("/status").text
    assert asked == ["PLx"]


def test_a_failed_refresh_keeps_the_saved_list(settings, store):
    settings.playlist = "PLx"
    store.save_playlist([Entry("a", "Tulum", "Vandelux", "3:46")], WHEN)

    def down(link):
        raise PlaylistError("Could not read the playlist from YouTube Music: offline")
    with _client(settings, store, down) as c:
        r = c.post("/status/refresh")
        assert r.status_code == 502 and "offline" in r.json()["detail"]
    assert [i["title"] for i in store.playlist_items()] == ["Tulum"]
    assert store.playlist_read_at() == WHEN


def test_the_review_page_links_to_the_status_page(settings, store):
    with _client(settings, store, lambda link: []) as c:
        assert 'href="/status"' in c.get("/").text


# --- the owner settles a "not sure" pair ----------------------------------------

@pytest.fixture
def unsure_pair(view, settings):
    """A playlist entry and a loose file whose names are close but not the same."""
    _put(settings.inbox, "California Dreamin (Extended Mix).mp3", b"the audio bytes")
    v = view([Entry("cd", "California Dreamin (Calvo Remix)", "Freischwimmer", "5:19")])
    assert _titles(v["unsure"]) == ["California Dreamin (Calvo Remix)"]
    return v["unsure"][0]


def test_same_song_makes_it_a_have(unsure_pair, settings, store):
    status.settle(settings, store, unsure_pair["key"], unsure_pair["file"], same=True)
    v = status.build(settings, store)
    assert _titles(v["have"]) == ["California Dreamin (Calvo Remix)"]
    assert v["unsure"] == [] and v["need"] == [] and v["extra"] == []


def test_different_song_makes_it_needed_and_frees_the_file(unsure_pair, settings, store):
    status.settle(settings, store, unsure_pair["key"], unsure_pair["file"], same=False)
    v = status.build(settings, store)
    assert _titles(v["need"]) == ["California Dreamin (Calvo Remix)"]
    assert v["unsure"] == [] and v["have"] == []
    assert [r["file"] for r in v["extra"]] == ["California Dreamin (Extended Mix).mp3"]


def test_the_answer_follows_the_file_once_it_is_processed_under_a_new_name(
        unsure_pair, settings, store, sample_analysis):
    import hashlib

    from trackprep.models import TrackName
    status.settle(settings, store, unsure_pair["key"], unsure_pair["file"], same=True)
    loose = settings.inbox / "California Dreamin (Extended Mix).mp3"
    file_hash = hashlib.sha256(loose.read_bytes()).hexdigest()
    loose.unlink()  # the pipeline filed it under its cleaned name
    store.add_track(file_hash, settings.set_bucket / "Freischwimmer - Dreamin.mp3",
                    TrackName("Freischwimmer", "Dreamin", None), sample_analysis)
    v = status.build(settings, store)
    assert _titles(v["have"]) == ["California Dreamin (Calvo Remix)"]
    assert v["have"][0]["step"] == status.PROCESSED


def test_an_answer_about_a_song_inside_a_zip_uses_the_songs_own_bytes(view, settings, store):
    import hashlib
    settings.inbox.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(settings.inbox / "pack.zip", "w") as z:
        z.writestr("California Dreamin (Extended Mix).mp3", b"zipped audio")
    v = view([Entry("cd", "California Dreamin (Calvo Remix)", "Freischwimmer", "5:19")])
    row = v["unsure"][0]
    status.settle(settings, store, row["key"], row["file"], same=True)
    (pair,) = store.pairs()
    assert pair["file_hash"] == hashlib.sha256(b"zipped audio").hexdigest() and pair["same"]


def test_settling_something_that_is_not_there_is_an_error(unsure_pair, settings, store):
    with pytest.raises(KeyError):
        status.settle(settings, store, "nope", unsure_pair["file"], same=True)
    with pytest.raises(KeyError):
        status.settle(settings, store, unsure_pair["key"], "no such file.mp3", same=True)
    assert store.pairs() == []


def test_the_page_offers_both_answers_and_saves_one(unsure_pair, settings, store):
    with _client(settings, store, lambda link: []) as c:
        html = c.get("/status").text
        assert "Same song" in html and "Different song" in html
        r = c.post("/status/pair", json={"key": unsure_pair["key"], "file": unsure_pair["file"],
                                         "same": True})
        assert r.status_code == 200
        assert "Not sure these are the same song" not in c.get("/status").text
        gone = c.post("/status/pair", json={"key": "nope", "file": "x.mp3", "same": True})
        assert gone.status_code == 404
