"""Progress reporting and the review page's adjustment tools: name, key, remove, filters."""
import shutil

import pytest
from fastapi.testclient import TestClient
from mutagen.id3 import ID3

from trackprep import flags, status
from trackprep.artwork import embedded_art
from trackprep.camelot import from_camelot
from trackprep.moods import MoodModel
from trackprep.playlist import Entry
from trackprep.progress import STEPS, Progress
from trackprep.web.app import create_app

WHEN = "2026-11-30T12:00:00"


@pytest.fixture
def progress():
    return Progress()


@pytest.fixture
def client(settings, store, progress):
    app = create_app(settings, store, MoodModel(), read_playlist=lambda link: [], progress=progress)
    with TestClient(app, base_url="http://localhost") as c:
        yield c


def _to_inbox(settings, path):
    settings.ensure_folders()
    return shutil.move(path, settings.inbox / path.name)


# --- progress --------------------------------------------------------------------

def test_progress_starts_empty():
    snap = Progress().snapshot()
    assert snap["current"] is None and snap["recent"] == [] and snap["done"] == 0


def test_progress_follows_one_track():
    p = Progress()
    p.begin("a.mp3")
    p.step(STEPS[4])
    now = p.snapshot()["current"]
    assert now["file"] == "a.mp3" and now["step"] == "audio analysis"
    assert now["number"] == 5 and now["of"] == len(STEPS)
    p.finish("a.mp3", True, "A - B.mp3")
    snap = p.snapshot()
    assert snap["current"] is None and snap["done"] == 1
    assert snap["recent"] == [{"file": "a.mp3", "ok": True, "result": "A - B.mp3"}]


def test_progress_counts_a_failure_and_keeps_the_newest_first():
    p = Progress()
    p.begin("a.mp3")
    p.finish("a.mp3", True, "A.mp3")
    p.begin("b.zip")
    p.finish("b.zip", False, "No music in this zip file")
    snap = p.snapshot()
    assert snap["failed"] == 1 and [r["file"] for r in snap["recent"]] == ["b.zip", "a.mp3"]


def test_the_pipeline_reports_every_step_in_order(pipeline, settings, make_mp3):
    seen = []

    class Watching(Progress):
        def step(self, name):
            seen.append(name)
            super().step(name)

    pipeline.progress = Watching()
    r = pipeline.process(_to_inbox(settings, make_mp3(seconds=120, name="a - b.mp3")))
    assert r.ok and seen == list(STEPS)
    snap = pipeline.progress.snapshot()
    assert snap["current"] is None and snap["recent"][0]["result"] == "A - B.mp3"


def test_the_pipeline_reports_a_parked_file(pipeline, settings):
    settings.ensure_folders()
    (settings.inbox / "notes.txt").write_text("x")
    pipeline.progress = Progress()
    pipeline.process(settings.inbox / "notes.txt")
    (last,) = pipeline.progress.snapshot()["recent"]
    assert last == {"file": "notes.txt", "ok": False, "result": "Not an mp3 file"}


def test_a_retry_does_not_keep_a_second_identical_original(pipeline, settings, make_mp3):
    src = make_mp3(seconds=120, name="a - b.mp3")
    settings.ensure_folders()
    shutil.copy(src, settings.originals / "a - b.mp3")  # left by a run that was stopped
    assert pipeline.process(_to_inbox(settings, src)).ok
    assert [p.name for p in settings.originals.iterdir()] == ["a - b.mp3"]


def test_the_progress_endpoint_lists_the_queue_oldest_first(client, settings, progress):
    import os
    settings.ensure_folders()
    for n, name in enumerate(["later.mp3", "first.mp3", "middle.mp3"]):
        (settings.inbox / name).write_bytes(b"x")
    for when, name in ((1000, "first.mp3"), (2000, "middle.mp3"), (3000, "later.mp3")):
        os.utime(settings.inbox / name, (when, when))
    progress.begin("first.mp3")
    progress.step("mood tagging")
    data = client.get("/progress").json()
    assert data["running"] is True
    assert data["current"]["file"] == "first.mp3" and data["current"]["number"] == 7
    assert data["waiting"] == ["middle.mp3", "later.mp3"]
    assert data["finished"] == 0


def test_the_progress_endpoint_says_when_only_the_pages_run(settings, store):
    app = create_app(settings, store, MoodModel(), read_playlist=lambda link: [])
    with TestClient(app, base_url="http://localhost") as c:
        data = c.get("/progress").json()
    assert data["running"] is False and data["current"] is None


def test_the_status_page_carries_the_processing_panel(client):
    html = client.get("/status").text
    assert 'id="processing"' in html and "/progress" in html


# --- a corrected name ------------------------------------------------------------

def test_a_new_name_goes_into_the_tags_the_file_name_and_the_store(client, store,
                                                                    make_stored_track):
    track = make_stored_track("Unknown Artist", "Somebody Special", "Instrumental")
    store.set_flags(track["id"], [flags.FLAG_NO_NAME, flags.FLAG_NO_MOODS])
    r = client.post(f"/tracks/{track['id']}/name",
                    json={"artist": "  Nina Nesbitt ", "title": "Somebody Special",
                          "version": "Leon Lour Remix - Instrumental"})
    assert r.status_code == 200 and "Nina Nesbitt - Somebody Special" in r.text
    now = store.get_track(track["id"])
    assert now["path"].name == "Nina Nesbitt - Somebody Special (Leon Lour Remix - Instrumental).mp3"
    assert now["path"].is_file() and not track["path"].exists()
    tags = ID3(now["path"])
    assert tags["TPE1"].text[0] == "Nina Nesbitt"
    from trackprep.camelot import to_camelot
    key = to_camelot(now["analysis"].key)
    title = "Somebody Special (Leon Lour Remix - Instrumental)"
    assert tags["TIT2"].text[0] == (f"{title} - {key}" if key else title)  # key at the end (R117)
    assert now["flags"] == [flags.FLAG_NO_MOODS]  # only the name flag is cleared


def test_a_new_name_redraws_the_tools_own_cover_only(client, store, make_stored_track):
    drawn = make_stored_track("Old", "Name", art="generated")
    own = make_stored_track("Old", "Other", art="file")
    drawn_before, own_before = embedded_art(drawn["path"]), embedded_art(own["path"])
    for track in (drawn, own):
        assert client.post(f"/tracks/{track['id']}/name",
                           json={"artist": "New", "title": track["name"].title}).status_code == 200
    assert embedded_art(store.get_track(drawn["id"])["path"]) != drawn_before
    assert embedded_art(store.get_track(own["id"])["path"]) == own_before


def test_a_name_already_taken_gets_a_number_and_overwrites_nothing(client, store, settings,
                                                                   make_stored_track):
    track = make_stored_track("A", "B")
    (settings.set_bucket / "X - Y.mp3").write_bytes(b"someone else's file")
    client.post(f"/tracks/{track['id']}/name", json={"artist": "X", "title": "Y"})
    assert store.get_track(track["id"])["path"].name == "X - Y (2).mp3"
    assert (settings.set_bucket / "X - Y.mp3").read_bytes() == b"someone else's file"


def test_an_empty_name_is_refused_and_nothing_changes(client, store, make_stored_track):
    track = make_stored_track("A", "B")
    r = client.post(f"/tracks/{track['id']}/name", json={"artist": " ", "title": "B"})
    assert r.status_code == 422 and "artist and a title" in r.json()["detail"]
    assert store.get_track(track["id"])["path"] == track["path"] and track["path"].is_file()


def test_renaming_a_missing_file_or_track(client, make_stored_track):
    track = make_stored_track("A", "B")
    track["path"].unlink()
    assert client.post(f"/tracks/{track['id']}/name",
                       json={"artist": "X", "title": "Y"}).status_code == 410
    assert client.post("/tracks/9999/name", json={"artist": "X", "title": "Y"}).status_code == 404


# --- a corrected key -------------------------------------------------------------

@pytest.mark.parametrize("typed, code, musical", [("8a", "8A", "Am"), ("F#", "2B", "F#"),
                                                  ("Bbm", "3A", "A#m")])
def test_a_key_goes_in_as_camelot_and_is_kept_as_a_key(client, store, make_stored_track,
                                                       typed, code, musical):
    track = make_stored_track("A", "B")
    store.set_flags(track["id"], [flags.FLAG_NO_KEY])
    r = client.post(f"/tracks/{track['id']}/key", json={"key": typed})
    assert r.status_code == 200 and code in r.text
    assert ID3(track["path"])["TKEY"].text[0] == code
    now = store.get_track(track["id"])
    assert now["analysis"].key == musical and now["flags"] == []
    assert from_camelot(code) == musical


def test_nonsense_is_not_a_key(client, store, make_stored_track):
    track = make_stored_track("A", "B")
    before = store.get_track(track["id"])["analysis"].key
    r = client.post(f"/tracks/{track['id']}/key", json={"key": "13C"})
    assert r.status_code == 422 and "not a key" in r.json()["detail"]
    assert store.get_track(track["id"])["analysis"].key == before


# --- removing a track ------------------------------------------------------------

def test_remove_moves_the_file_out_and_drops_the_record_but_deletes_nothing(
        client, store, settings, make_stored_track):
    track = make_stored_track("Silver Cymbal", "Never Solder Pipe Again")
    data = track["path"].read_bytes()
    assert client.delete(f"/tracks/{track['id']}").status_code == 200
    parked = settings.needs_attention / track["path"].name
    assert parked.read_bytes() == data and not track["path"].exists()
    assert "Removed from the set" in (settings.needs_attention /
                                      (track["path"].name + ".txt")).read_text(encoding="utf-8")
    with pytest.raises(KeyError):
        store.get_track(track["id"])
    assert client.delete(f"/tracks/{track['id']}").status_code == 404


# --- flags and filters -----------------------------------------------------------

def test_looks_right_clears_the_flags_and_a_tapped_word_clears_the_mood_flag(
        client, store, make_stored_track):
    a = make_stored_track("A", "One")
    b = make_stored_track("B", "Two")
    for track in (a, b):
        store.set_flags(track["id"], [flags.FLAG_NO_MOODS, flags.FLAG_NO_KEY])
    client.post(f"/tracks/{a['id']}/words/chill")
    assert store.get_track(a["id"])["flags"] == [flags.FLAG_NO_KEY]
    client.post(f"/tracks/{b['id']}/confirm")
    assert store.get_track(b["id"])["flags"] == []


def test_the_review_page_can_show_only_flagged_or_only_unchecked(client, store,
                                                                 make_stored_track):
    flagged = make_stored_track("Flagged", "One")
    make_stored_track("Checked", "Two", confirmed=True)
    make_stored_track("Plain", "Three")
    store.set_flags(flagged["id"], [flags.FLAG_NAME_GUESSED])
    everything = client.get("/").text
    assert "All 3" in everything and "Flagged 1" in everything and "Not checked 2" in everything
    only_flagged = client.get("/?show=flagged").text
    assert "Flagged - One" in only_flagged and "Plain - Three" not in only_flagged
    assert flags.FLAG_NAME_GUESSED in only_flagged
    unchecked = client.get("/?show=unchecked").text
    assert "Plain - Three" in unchecked and "Checked - Two" not in unchecked


def test_each_row_offers_the_tools(client, make_stored_track):
    make_stored_track("A", "B")
    html = client.get("/").text
    for label in ("Edit name", "Remove", "Save name"):
        assert label in html


# --- names that used to come out wrong -------------------------------------------

def test_a_dash_only_inside_the_brackets_keeps_the_entrys_artist(store):
    store.save_playlist([Entry("a", "Somebody Special (Leon Lour Remix - Instrumental)",
                               "Nina Nesbitt", "6:38")], WHEN)
    name = status.playlist_name(store, "Somebody Special (Leon Lour Remix - Instrumental).mp3", None)
    assert (name.artist, name.title, name.version) == (
        "Nina Nesbitt", "Somebody Special", "Leon Lour Remix - Instrumental")


def test_a_repeated_artist_is_named_once(store):
    store.save_playlist([Entry("a", "Turn Me On (Baile House)",
                               "The Fuego, Michele Dino Manganaro, Michele Dino Manganaro",
                               "3:09")], WHEN)
    name = status.playlist_name(store, "Turn Me On (Baile House).mp3", None)
    assert name.artist == "The Fuego & Michele Dino Manganaro"


def test_a_title_tag_that_reads_artist_dash_title_beats_an_uploader_artist_tag(
        pipeline, settings, store, make_mp3):
    from mutagen.id3 import TIT2, TPE1
    src = make_mp3(seconds=120, name="Tracy Chapman - Give Me One Reason (The Tailors Djs Remix).mp3")
    tags = ID3()
    tags.add(TPE1(encoding=3, text=["Délicieuse Musique"]))
    tags.add(TIT2(encoding=3, text=["Tracy Chapman - Give Me One Reason (The Tailors Djs Remix)"]))
    tags.save(src)
    r = pipeline.process(_to_inbox(settings, src))
    assert r.final_path.name == "Tracy Chapman - Give Me One Reason (The Tailors Djs Remix).mp3"
    assert flags.FLAG_NAME_GUESSED in store.get_track(r.track_id)["flags"]
