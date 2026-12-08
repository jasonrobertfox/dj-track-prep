import os
import re
import shutil
from pathlib import Path

import mutagen.id3
import pytest
from fastapi.testclient import TestClient

from trackprep.artwork import embedded_art, generate_cover
from trackprep.models import TrackName
from trackprep.moods import MoodModel
from trackprep.web import corrections
from trackprep.web.app import create_app

LOCKED = "Could not update the file -- it may be open in your DJ software. Close it there and try again."
GONE = "This track's file is no longer where the tool left it."
STALE = "The file still has old words -- tap Looks right to write them again."


class SpyModel(MoodModel):
    """A real MoodModel that also records what each fit saw."""

    def __init__(self):
        super().__init__()
        self.fits = []

    def fit(self, examples, vocabulary):
        self.fits.append((len(examples), list(vocabulary)))
        super().fit(examples, vocabulary)


@pytest.fixture
def mood_model():
    return SpyModel()


@pytest.fixture
def client(settings, store, mood_model):
    with TestClient(create_app(settings, store, mood_model), base_url="http://localhost") as c:
        yield c


@pytest.fixture
def track(make_stored_track):
    return make_stored_track("Artist", "Title", words=["chill"], energy=5)


@pytest.fixture
def track_tagged_dirty(make_stored_track):
    return make_stored_track(words=["dirty", "fresh"], energy=6)


@pytest.fixture
def track_tagged_filthy(make_stored_track):
    return make_stored_track(words=["filthy"], energy=6)


@pytest.fixture
def track_tagged_fresh(make_stored_track):
    return make_stored_track(words=["fresh"], energy=6)


@pytest.fixture
def track_at_energy_10(make_stored_track):
    return make_stored_track(words=["chill"], energy=10)


@pytest.fixture
def track_with_generated_art(make_stored_track):
    return make_stored_track(words=["chill"], energy=5, art="generated")


@pytest.fixture
def track_with_file_art(make_stored_track):
    return make_stored_track(words=["chill"], energy=5, art="file")


def _id3(path):
    return mutagen.id3.ID3(path)


def _genre(path):
    tags = _id3(path)
    return tags["TCON"].text[0] if "TCON" in tags else None


def _comment(path):
    return _id3(path).getall("COMM::eng")[0].text[0]


def _apic(path):
    return _id3(path).getall("APIC")[0].data


def _row_html(html, track_id):
    match = re.search(rf'<li[^>]*id="track-{track_id}".*?</li>', html, re.S)
    assert match, f"no row for track {track_id}"
    return match.group(0)


def _chip_on(row_html, word):
    match = re.search(rf'<button[^>]*data-word="{re.escape(word)}"[^>]*>', row_html)
    assert match, f"no chip for {word!r}"
    return 'aria-pressed="true"' in match.group(0)


def _locked(monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(corrections, "write_moods", refuse)


# -- the page --------------------------------------------------------------------------

def test_page_lists_newest_first(client, make_stored_track):
    older = make_stored_track("Old Artist", "Old Song")
    newer = make_stored_track("New Artist", "New Song")
    html = client.get("/").text
    assert html.index(f'id="track-{newer["id"]}"') < html.index(f'id="track-{older["id"]}"')
    assert "New Artist - New Song" in html and "Old Artist - Old Song" in html


def test_row_shows_name_with_version_cover_play_chips_energy_and_looks_right(
        client, make_stored_track):
    t = make_stored_track("Artist", "Song", "Extended Mix", words=["chill"], energy=7)
    row = _row_html(client.get("/").text, t["id"])
    assert "Artist - Song (Extended Mix)" in row
    assert f'src="/art/{t["id"]}' in row
    assert 'class="play"' in row
    assert _chip_on(row, "chill") and not _chip_on(row, "fresh")
    for word in ["dirty", "filthy", "cool down", "exotic", "erotic"]:
        assert not _chip_on(row, word)
    assert "E7" in row
    assert "Looks right" in row


def test_confirmed_row_is_marked(client, make_stored_track):
    done = make_stored_track(confirmed=True)
    todo = make_stored_track(confirmed=False)
    html = client.get("/").text
    assert "confirmed" in _row_html(html, done["id"]).split(">")[0]
    assert "confirmed" not in _row_html(html, todo["id"]).split(">")[0]


def test_track_titles_containing_html_are_escaped(client, make_stored_track):
    make_stored_track("<b>Bold</b>", "<script>alert(1)</script>")
    html = client.get("/").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&lt;b&gt;Bold&lt;/b&gt;" in html


def test_vocabulary_words_are_escaped(client):
    assert client.post("/vocabulary", json={"word": "<i>x</i>"}).status_code == 200
    html = client.get("/settings").text
    assert "<i>x</i>" not in html
    assert "&lt;i&gt;x&lt;/i&gt;" in html


def test_page_needs_nothing_from_another_site_and_has_no_em_dash(client, track):
    html = client.get("/").text
    assert not re.search(r'(src|href)="(https?:)?//', html)
    assert "@import" not in html
    assert "\u2014" not in html


def test_the_mood_words_are_on_the_settings_page(client):
    """R109: the mood words moved from the bottom of the review page to the settings page."""
    assert 'href="/settings"' in client.get("/").text
    html = client.get("/settings").text
    section = html[html.index('id="vocabulary"'):]
    for word in ["dirty", "filthy", "chill", "cool down", "exotic", "erotic", "fresh"]:
        assert word in section


def test_every_track_is_on_the_one_page_newest_first(client, store, sample_analysis):
    ids = [store.add_track(f"h{i}", Path(f"/nowhere/{i}.mp3"), TrackName("A", f"T{i:02d}", None),
                           sample_analysis) for i in range(1, 62)]
    for tid in ids:
        store.set_tags(tid, set(), 5, False)

    page = client.get("/").text
    assert page.count('<li class="track') == 61
    assert page.index(f'id="track-{ids[-1]}"') < page.index(f'id="track-{ids[0]}"')
    assert "Older tracks" not in page and "Newer tracks" not in page and "page=" not in page


def test_the_mood_tags_sit_in_a_drop_down_that_names_what_is_set(client, track):
    row = client.get("/").text
    row = row[row.index(f'id="track-{track["id"]}"'):]
    row = row[:row.index("</li>")]
    assert '<details class="tags">' in row
    summary = row[row.index("<summary>"):row.index("</summary>")]
    assert "chill" in summary and "E5" in summary
    assert row.index("<summary>") < row.index('class="chip') < row.index("</details>")
    assert row.index("</details>") < row.index('class="confirm"')  # Looks right stays in view


def test_row_for_a_missing_file_says_so(client, track):
    track["path"].unlink()
    row = _row_html(client.get("/").text, track["id"])
    assert GONE.replace("'", "&#39;") in row


# -- word toggles -----------------------------------------------------------------------

def test_toggle_word_updates_file_and_store(client, store, track):
    r = client.post(f"/tracks/{track['id']}/words/fresh")
    assert r.status_code == 200
    assert "fresh" in mutagen.id3.ID3(track["path"])["TCON"].text[0]
    assert store.get_tags(track["id"])[2] is True  # confirmed
    assert store.get_tags(track["id"])[0] == {"chill", "fresh"}


def _edit_in_other_software(path):
    """Change the frames the review page does not own, as Serato or a tagger would."""
    tags = _id3(path)
    tags.setall("TPE1", [mutagen.id3.TPE1(encoding=3, text=["Fixed Artist"])])
    tags.setall("TIT2", [mutagen.id3.TIT2(encoding=3, text=["Fixed Title"])])
    tags.setall("TBPM", [mutagen.id3.TBPM(encoding=3, text=["126"])])
    tags.setall("TKEY", [mutagen.id3.TKEY(encoding=3, text=["11B"])])
    tags.save(path, v2_version=4)


def _not_owned(path):
    tags = _id3(path)
    return [tags[f].text for f in ("TPE1", "TIT2", "TBPM", "TKEY")]


EDITED = [["Fixed Artist"], ["Fixed Title"], ["126"], ["11B"]]


def test_toggle_keeps_name_bpm_and_key_edited_elsewhere(client, track):
    _edit_in_other_software(track["path"])
    assert client.post(f"/tracks/{track['id']}/words/fresh").status_code == 200
    assert _not_owned(track["path"]) == EDITED
    assert _genre(track["path"]) == "chill, fresh"


def test_energy_nudge_keeps_name_bpm_and_key_edited_elsewhere(client, track):
    _edit_in_other_software(track["path"])
    assert client.post(f"/tracks/{track['id']}/energy", json={"delta": 1}).status_code == 200
    assert _not_owned(track["path"]) == EDITED
    assert _comment(track["path"]) == "E6"


def test_rename_keeps_name_bpm_and_key_edited_elsewhere(client, track_tagged_fresh):
    t = track_tagged_fresh
    _edit_in_other_software(t["path"])
    assert client.post("/vocabulary/fresh/rename", json={"to": "crisp"}).status_code == 200
    assert _not_owned(t["path"]) == EDITED
    assert _genre(t["path"]) == "crisp"


def test_remove_keeps_name_bpm_and_key_edited_elsewhere(client, make_stored_track):
    t = make_stored_track(words=["chill", "fresh"])
    _edit_in_other_software(t["path"])
    assert client.delete("/vocabulary/fresh").status_code == 200
    assert _not_owned(t["path"]) == EDITED
    assert _genre(t["path"]) == "chill"


def test_toggle_returns_the_updated_row(client, track):
    row = client.post(f"/tracks/{track['id']}/words/fresh").text
    assert f'id="track-{track["id"]}"' in row
    assert _chip_on(row, "fresh") and _chip_on(row, "chill")
    assert "<html" not in row


def test_toggle_word_off(client, store, track):
    client.post(f"/tracks/{track['id']}/words/chill")
    assert store.get_tags(track["id"])[0] == set()
    assert _genre(track["path"]) is None


def test_words_are_written_in_vocabulary_order(client, track):
    client.post(f"/tracks/{track['id']}/words/fresh")
    client.post(f"/tracks/{track['id']}/words/dirty")
    assert _genre(track["path"]) == "dirty, chill, fresh"


def test_toggling_filthy_removes_dirty(client, store, track_tagged_dirty):
    t = track_tagged_dirty
    client.post(f"/tracks/{t['id']}/words/filthy")
    assert store.get_tags(t["id"])[0] == {"filthy", "fresh"}
    assert _genre(t["path"]) == "filthy, fresh"


def test_toggling_dirty_removes_filthy(client, store, track_tagged_filthy):
    t = track_tagged_filthy
    client.post(f"/tracks/{t['id']}/words/dirty")
    assert store.get_tags(t["id"])[0] == {"dirty"}
    assert _genre(t["path"]) == "dirty"


def test_two_word_tag_round_trips(client, store, track):
    r = client.post(f"/tracks/{track['id']}/words/cool down")
    assert r.status_code == 200
    assert "cool down" in _genre(track["path"])
    assert "cool down" in store.get_tags(track["id"])[0]
    assert _chip_on(r.text, "cool down")


def test_word_outside_the_vocabulary_is_404(client, store, track):
    before = track["path"].read_bytes()
    r = client.post(f"/tracks/{track['id']}/words/groovy")
    assert r.status_code == 404
    assert track["path"].read_bytes() == before
    assert store.get_tags(track["id"]) == ({"chill"}, 5, False)


def test_unknown_track_is_404(client):
    assert client.post("/tracks/999/words/fresh").status_code == 404
    assert client.post("/tracks/999/energy", json={"delta": 1}).status_code == 404
    assert client.post("/tracks/999/confirm").status_code == 404
    assert client.get("/audio/999").status_code == 404
    assert client.get("/art/999").status_code == 404


# -- energy -----------------------------------------------------------------------------

def test_energy_nudge_writes_comment_and_store(client, store, track):
    r = client.post(f"/tracks/{track['id']}/energy", json={"delta": 1})
    assert r.status_code == 200
    assert _comment(track["path"]) == "E6"
    assert store.get_tags(track["id"]) == ({"chill"}, 6, True)
    assert "E6" in r.text
    client.post(f"/tracks/{track['id']}/energy", json={"delta": -1})
    client.post(f"/tracks/{track['id']}/energy", json={"delta": -1})
    assert _comment(track["path"]) == "E4"


def test_energy_clamps_at_ten(client, store, track_at_energy_10):
    t = track_at_energy_10
    r = client.post(f"/tracks/{t['id']}/energy", json={"delta": 1})
    assert r.status_code == 200
    assert store.get_tags(t["id"])[1] == 10
    assert _comment(t["path"]) == "E10"


def test_energy_clamps_at_one(client, store, make_stored_track):
    t = make_stored_track(energy=1)
    client.post(f"/tracks/{t['id']}/energy", json={"delta": -1})
    assert store.get_tags(t["id"])[1] == 1
    assert _comment(t["path"]) == "E1"


@pytest.mark.parametrize("body", [{"delta": 2}, {"delta": 0}, {}, {"delta": "up"}])
def test_energy_delta_must_be_one_or_minus_one(client, store, track, body):
    assert client.post(f"/tracks/{track['id']}/energy", json=body).status_code == 422
    assert store.get_tags(track["id"]) == ({"chill"}, 5, False)


# -- looks right ------------------------------------------------------------------------

def test_confirm_marks_example_without_changing_tags(client, store, track):
    before = track["path"].read_bytes()
    r = client.post(f"/tracks/{track['id']}/confirm")
    assert r.status_code == 200
    assert store.get_tags(track["id"]) == ({"chill"}, 5, True)
    assert track["path"].read_bytes() == before
    assert "confirmed" in _row_html(r.text, track["id"]).split(">")[0]


# -- the file cannot be written, or is gone ---------------------------------------------

@pytest.mark.parametrize("call", [
    lambda c, tid: c.post(f"/tracks/{tid}/words/fresh"),
    lambda c, tid: c.post(f"/tracks/{tid}/energy", json={"delta": 1}),
])
def test_locked_file_is_409_and_changes_nothing(client, store, track, mood_model, monkeypatch,
                                                call):
    _locked(monkeypatch)
    before = track["path"].read_bytes()
    fits = len(mood_model.fits)
    r = call(client, track["id"])
    assert r.status_code == 409
    assert r.json()["detail"] == LOCKED
    assert store.get_tags(track["id"]) == ({"chill"}, 5, False)
    assert track["path"].read_bytes() == before
    assert len(mood_model.fits) == fits


@pytest.mark.parametrize("call", [
    lambda c, tid: c.post(f"/tracks/{tid}/words/fresh"),
    lambda c, tid: c.post(f"/tracks/{tid}/energy", json={"delta": 1}),
])
def test_file_held_open_at_the_swap_is_409_and_changes_nothing(client, store, track, mood_model,
                                                               monkeypatch, call):
    """Windows refuses the final rename while another program holds the file."""
    def held_open(src, dst):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(os, "replace", held_open)
    before = track["path"].read_bytes()
    listing = sorted(track["path"].parent.iterdir())
    stored = store.get_track(track["id"])
    fits = len(mood_model.fits)
    r = call(client, track["id"])
    assert r.status_code == 409
    assert r.json()["detail"] == LOCKED
    assert track["path"].read_bytes() == before
    assert sorted(track["path"].parent.iterdir()) == listing
    assert store.get_tags(track["id"]) == ({"chill"}, 5, False)
    assert store.get_track(track["id"]) == stored
    assert len(mood_model.fits) == fits


@pytest.mark.parametrize("call", [
    lambda c, tid: c.post(f"/tracks/{tid}/words/fresh"),
    lambda c, tid: c.post(f"/tracks/{tid}/energy", json={"delta": 1}),
    lambda c, tid: c.get(f"/audio/{tid}"),
])
def test_missing_file_is_410(client, store, track, call):
    track["path"].unlink()
    r = call(client, track["id"])
    assert r.status_code == 410
    assert r.json()["detail"] == GONE
    assert store.get_tags(track["id"]) == ({"chill"}, 5, False)


def test_page_script_shows_the_error_message_on_the_row(client, track):
    html = client.get("/").text
    assert "detail" in html  # the script reads the error's detail and puts it on the row
    assert f'id="msg-{track["id"]}"' in _row_html(html, track["id"])


# -- covers -----------------------------------------------------------------------------

def test_generated_cover_is_redrawn_on_correction(client, track_with_generated_art,
                                                  sample_analysis):
    t = track_with_generated_art
    before = _apic(t["path"])
    client.post(f"/tracks/{t['id']}/words/fresh")
    after = _apic(t["path"])
    assert after != before
    assert after == generate_cover(t["name"], sample_analysis.energy_curve, ["chill", "fresh"], 5)
    client.post(f"/tracks/{t['id']}/energy", json={"delta": 1})
    assert _apic(t["path"]) == generate_cover(t["name"], sample_analysis.energy_curve,
                                              ["chill", "fresh"], 6)
    assert len(_id3(t["path"]).getall("APIC")) == 1


@pytest.mark.parametrize("art", ["file", "lookup"])
def test_file_cover_is_not_redrawn_on_correction(client, make_stored_track, art):
    t = make_stored_track(words=["chill"], energy=5, art=art)
    before = _apic(t["path"])
    client.post(f"/tracks/{t['id']}/words/fresh")
    client.post(f"/tracks/{t['id']}/energy", json={"delta": 1})
    assert _apic(t["path"]) == before
    assert _genre(t["path"]) == "chill, fresh"


def _sha(data):
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _jpeg(color):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, "JPEG")
    return buf.getvalue()


def _put_own_cover(path, data):
    """The owner replaces the cover in Serato or a tagger."""
    tags = _id3(path)
    tags.delall("APIC")
    tags.add(mutagen.id3.APIC(encoding=3, mime="image/jpeg",
                              type=mutagen.id3.PictureType.COVER_FRONT, desc="", data=data))
    tags.save(path, v2_version=4)


def test_redrawn_cover_is_recorded_by_its_hash(client, store, track_with_generated_art):
    t = track_with_generated_art
    client.post(f"/tracks/{t['id']}/words/fresh")
    stored = store.get_track(t["id"])
    assert stored["art_source"] == "generated"
    assert stored["cover_hash"] == _sha(_apic(t["path"]))


def test_a_cover_the_owner_put_on_is_never_redrawn(client, store, track_with_generated_art):
    t = track_with_generated_art
    own = _jpeg((1, 2, 3))
    _put_own_cover(t["path"], own)
    assert client.post(f"/tracks/{t['id']}/words/fresh").status_code == 200
    assert _id3(t["path"]).getall("APIC")[0].data == own
    assert len(_id3(t["path"]).getall("APIC")) == 1
    assert _genre(t["path"]) == "chill, fresh"
    stored = store.get_track(t["id"])
    assert stored["art_source"] == "file" and stored["cover_hash"] is None
    # and from then on it is left alone
    assert client.post(f"/tracks/{t['id']}/energy", json={"delta": 1}).status_code == 200
    assert client.post(f"/tracks/{t['id']}/words/chill").status_code == 200
    assert _apic(t["path"]) == own
    assert store.get_track(t["id"])["art_source"] == "file"


def test_a_picture_the_owner_added_beside_the_cover_keeps_both(client, store,
                                                               track_with_generated_art):
    t = track_with_generated_art
    tags = _id3(t["path"])
    tags.add(mutagen.id3.APIC(encoding=3, mime="image/jpeg",
                              type=mutagen.id3.PictureType.COVER_BACK, desc="back",
                              data=_jpeg((9, 9, 9))))
    tags.save(t["path"], v2_version=4)
    before = [p.data for p in _id3(t["path"]).getall("APIC")]
    client.post(f"/tracks/{t['id']}/words/fresh")
    assert [p.data for p in _id3(t["path"]).getall("APIC")] == before
    assert store.get_track(t["id"])["art_source"] == "file"


def test_a_removed_cover_is_not_put_back(client, store, track_with_generated_art):
    t = track_with_generated_art
    tags = _id3(t["path"])
    tags.delall("APIC")
    tags.save(t["path"], v2_version=4)
    client.post(f"/tracks/{t['id']}/words/fresh")
    assert _id3(t["path"]).getall("APIC") == []
    assert store.get_track(t["id"])["art_source"] == "file"


def test_rename_leaves_a_cover_the_owner_put_on(client, store, track_tagged_fresh):
    t = track_tagged_fresh
    own = _jpeg((1, 2, 3))
    _put_own_cover(t["path"], own)
    client.post("/vocabulary/fresh/rename", json={"to": "crisp"})
    assert _apic(t["path"]) == own
    assert _genre(t["path"]) == "crisp"
    assert store.get_track(t["id"])["art_source"] == "file"


def test_a_track_from_before_the_hash_with_its_generated_cover_is_adopted(
        client, store, track_with_generated_art, sample_analysis):
    t = track_with_generated_art
    store.set_art_source(t["id"], "generated")  # as stored before covers were hashed
    assert store.get_track(t["id"])["cover_hash"] is None
    client.post(f"/tracks/{t['id']}/words/fresh")
    redrawn = generate_cover(t["name"], sample_analysis.energy_curve, ["chill", "fresh"], 5)
    assert _apic(t["path"]) == redrawn
    stored = store.get_track(t["id"])
    assert stored["art_source"] == "generated" and stored["cover_hash"] == _sha(redrawn)


def test_a_track_from_before_the_hash_with_the_owners_cover_is_left_alone(
        client, store, track_with_generated_art):
    t = track_with_generated_art
    store.set_art_source(t["id"], "generated")  # as stored before covers were hashed
    own = _jpeg((1, 2, 3))
    _put_own_cover(t["path"], own)
    client.post(f"/tracks/{t['id']}/words/fresh")
    assert _apic(t["path"]) == own
    assert store.get_track(t["id"])["art_source"] == "file"


def test_a_locked_file_leaves_the_cover_record_as_it_was(client, store,
                                                        track_with_generated_art, monkeypatch):
    t = track_with_generated_art
    before = store.get_track(t["id"])
    _locked(monkeypatch)
    assert client.post(f"/tracks/{t['id']}/words/fresh").status_code == 409
    assert store.get_track(t["id"]) == before


def test_art_route_serves_the_embedded_cover(client, track_with_file_art):
    t = track_with_file_art
    r = client.get(f"/art/{t['id']}")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content == embedded_art(t["path"])


def test_art_route_is_404_when_the_file_is_gone(client, track):
    track["path"].unlink()
    assert client.get(f"/art/{track['id']}").status_code == 404


# -- audio ------------------------------------------------------------------------------

def test_audio_streams_the_whole_file(client, track):
    r = client.get(f"/audio/{track['id']}")
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.content == track["path"].read_bytes()
    assert r.headers["accept-ranges"] == "bytes"


def test_audio_supports_range_requests(client, track):
    data = track["path"].read_bytes()
    r = client.get(f"/audio/{track['id']}", headers={"Range": "bytes=100-199"})
    assert r.status_code == 206
    assert r.content == data[100:200]
    assert r.headers["content-range"] == f"bytes 100-199/{len(data)}"


# -- cue page and preview ---------------------------------------------------------------

def test_preview_is_a_small_ogg_with_the_same_length_as_the_track(client, track, settings):
    import io
    import soundfile as sf
    from trackprep.analysis import ANALYSIS_SR, load_audio
    r = client.get(f"/preview/{track['id']}")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/ogg"
    assert r.headers["accept-ranges"] == "bytes"
    samples, sr = sf.read(io.BytesIO(r.content))
    assert sr == ANALYSIS_SR and len(samples) == len(load_audio(track["path"]))
    assert len(list((settings.db_path.parent / "previews").glob("*.ogg"))) == 1


def test_preview_as_wav_for_a_browser_that_cannot_decode_ogg(client, track, settings):
    import io
    import soundfile as sf
    from trackprep.analysis import ANALYSIS_SR, load_audio
    r = client.get(f"/preview/{track['id']}?format=wav")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    samples, sr = sf.read(io.BytesIO(r.content))
    assert sr == ANALYSIS_SR and len(samples) == len(load_audio(track["path"]))
    assert client.get(f"/preview/{track['id']}?format=mp3").status_code == 422


def test_both_pages_play_cues_through_the_exact_player(client, track):
    for url in ("/", f"/tracks/{track['id']}/cues"):
        page = client.get(url).text
        assert "const Exact" in page and "decodeAudioData" in page
    assert "audio.currentTime" not in client.get(f"/tracks/{track['id']}/cues").text


def test_preview_is_made_once_and_then_reused(client, track, monkeypatch):
    from trackprep import preview
    first = client.get(f"/preview/{track['id']}").content

    def boom(path, sr=0):
        raise AssertionError("decoded the track again")
    monkeypatch.setattr(preview, "load_audio", boom)
    assert client.get(f"/preview/{track['id']}").content == first


def test_only_the_newest_previews_are_kept(tmp_path, track, monkeypatch):
    import os
    from trackprep import preview
    monkeypatch.setattr(preview, "KEEP", 2)
    for n, name in enumerate(["a", "b", "c"]):
        made = preview.preview_for(track["path"], name, tmp_path)
        os.utime(made, (1000 + n, 1000 + n))
        preview._trim(tmp_path)
    assert sorted(p.stem for p in tmp_path.glob("*.ogg")) == ["b", "c"]
    assert not list(tmp_path.glob(".*"))


def test_preview_of_a_missing_file_or_track(client, track):
    track["path"].unlink()
    assert client.get(f"/preview/{track['id']}").status_code == 410
    assert client.get("/preview/999").status_code == 404


def test_cue_page_carries_the_cues_bars_and_sections(client, track, store):
    import json
    import re
    from trackprep.models import Cue
    store.save_cues(track["id"], [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 30.0, "Chorus?", "#CC0000")])
    r = client.get(f"/tracks/{track['id']}/cues")
    assert r.status_code == 200 and "Artist - Title" in r.text
    data = json.loads(re.search(r"const D = (\{.*\});", r.text).group(1))
    assert [(c["pad"], c["name"], c["unsure"]) for c in data["cues"]] == [
        (1, "Start", False), (2, "Chorus?", True)]
    analysis = store.get_track(track["id"])["analysis"]
    assert data["bars"] == [round(d, 3) for d in analysis.downbeats]
    assert len(data["beats"]) == len(analysis.beats)
    from trackprep.cues import groups
    assert [(s["start"], s["kind"]) for s in data["sections"]] == [
        (round(start, 3), name) for start, name, _ in groups(analysis)]
    assert data["preview"] == f"/preview/{track['id']}"


def test_cue_page_for_no_such_track(client):
    assert client.get("/tracks/999/cues").status_code == 404


def test_the_deck_can_switch_stems_on_and_off(client, track):
    page = client.get("/").text
    for name in ("drums", "bass", "vocals", "other"):
        assert f'data-stem="{name}"' in page
    assert "loadStems" in page and "setStem" in page  # the exact player mixes them


def test_the_deck_counts_down_to_the_next_cue_in_beats(client, track):
    """R118: beside the time, "D in 28", read off the row's pads."""
    page = client.get("/").text
    assert '<span class="clock"><span class="at">' in page and 'class="next"' in page
    assert "function countdown(" in page
    assert "button.cue:not(.empty)" in page  # what it reads: the pads


def test_the_list_can_be_searched_and_can_jump_to_the_current_song(client, track):
    page = client.get("/").text
    assert 'id="find"' in page and 'id="go-current"' in page
    assert "trackprep.current" in page  # the current song is remembered across a reload


def test_the_tools_sit_in_the_drop_down_with_the_tags(client, track):
    row = client.get("/").text
    row = row[row.index(f'id="track-{track["id"]}"'):]
    row = row[:row.index("</li>")]
    inside = row[row.index('<details class="tags">'):row.index("</details>")]
    for tool in ("edit-name", "edit-key", "remove-track"):
        assert tool in inside
    assert 'class="confirm"' not in inside  # Looks right stays in reach


def test_each_row_links_to_its_cue_page(client, track):
    assert f'href="/tracks/{track["id"]}/cues"' in client.get("/").text


def test_no_route_takes_a_file_path(client, track):
    assert client.get(f"/audio/{track['path']}").status_code in (404, 422)


# -- vocabulary -------------------------------------------------------------------------

def test_add_word(client, store):
    r = client.post("/vocabulary", json={"word": "  Groovy "})
    assert r.status_code == 200
    assert store.vocabulary()[-1] == "groovy"
    assert r.json()["vocabulary"] == store.vocabulary()


def test_added_word_can_be_toggled(client, store, track):
    client.post("/vocabulary", json={"word": "groovy"})
    client.post(f"/tracks/{track['id']}/words/groovy")
    assert _genre(track["path"]) == "chill, groovy"


def test_word_with_a_slash_can_be_added_toggled_renamed_and_removed(client, store, track):
    assert client.post("/vocabulary", json={"word": "drum/bass"}).status_code == 200
    assert client.post(f"/tracks/{track['id']}/words/drum%2Fbass").status_code == 200
    assert _genre(track["path"]) == "chill, drum/bass"
    assert client.post("/vocabulary/drum%2Fbass/rename", json={"to": "d/b"}).status_code == 200
    assert _genre(track["path"]) == "chill, d/b"
    assert client.delete("/vocabulary/d%2Fb").status_code == 200
    assert _genre(track["path"]) == "chill"


def test_adding_an_existing_word_is_409(client, store):
    r = client.post("/vocabulary", json={"word": "Fresh"})
    assert r.status_code == 409
    assert "fresh" in r.json()["detail"]
    assert store.vocabulary().count("fresh") == 1


@pytest.mark.parametrize("word", ["", "   ", "a" * 31, "one, two", "tab\there", "nul\x00",
                                  "new\nline"])
def test_invalid_word_is_422_with_a_plain_message(client, store, word):
    before = store.vocabulary()
    r = client.post("/vocabulary", json={"word": word})
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], str)
    assert "\u2014" not in r.json()["detail"]
    assert store.vocabulary() == before


def test_thirty_character_word_is_allowed(client, store):
    assert client.post("/vocabulary", json={"word": "a" * 30}).status_code == 200


def test_rename_word_rewrites_genre_in_files(client, store, track_tagged_fresh):
    t = track_tagged_fresh
    r = client.post("/vocabulary/fresh/rename", json={"to": "crisp"})
    assert r.status_code == 200
    assert _genre(t["path"]) == "crisp"
    assert "crisp" in store.vocabulary() and "fresh" not in store.vocabulary()
    assert store.get_tags(t["id"])[0] == {"crisp"}
    assert r.json()["skipped"] == []


def test_rename_keeps_the_word_in_its_place(client, store, make_stored_track):
    t = make_stored_track(words=["dirty", "fresh"])
    client.post("/vocabulary/dirty/rename", json={"to": "grimy"})
    assert store.vocabulary()[0] == "grimy"
    assert _genre(t["path"]) == "grimy, fresh"


def test_toggle_follows_the_scale_after_a_rename(client, store, track_tagged_dirty):
    t = track_tagged_dirty
    client.post("/vocabulary/filthy/rename", json={"to": "nasty"})
    r = client.post(f"/tracks/{t['id']}/words/nasty")
    assert r.status_code < 400
    assert store.get_tags(t["id"])[0] == {"nasty", "fresh"}
    assert _genre(t["path"]) == "nasty, fresh"


def test_toggle_after_one_end_of_the_scale_is_removed(client, store, track_tagged_dirty):
    t = track_tagged_dirty
    client.delete("/vocabulary/filthy")
    client.post("/vocabulary", json={"word": "filthy"})  # back, but as a new word: no scale
    assert client.post(f"/tracks/{t['id']}/words/filthy").status_code < 400
    assert store.get_tags(t["id"])[0] == {"dirty", "filthy", "fresh"}


def test_rename_on_the_page_then_a_new_track_uses_the_renamed_prompt(
        client, store, pipeline, settings, make_mp3):
    client.post("/vocabulary/chill/rename", json={"to": "mellow"})
    src = make_mp3(name="a - b.mp3")
    r = pipeline.process(Path(shutil.move(src, settings.inbox / src.name)))
    assert r.ok, r.reason
    assert store.get_tags(r.track_id)[0] == {"mellow"}
    assert _genre(r.final_path) == "mellow"


def test_rename_redraws_a_generated_cover(client, track_tagged_fresh, sample_analysis):
    t = track_tagged_fresh
    client.post("/vocabulary/fresh/rename", json={"to": "crisp"})
    assert _apic(t["path"]) == generate_cover(t["name"], sample_analysis.energy_curve,
                                              ["crisp"], 6)


def test_rename_onto_an_existing_word_is_409(client, store):
    r = client.post("/vocabulary/fresh/rename", json={"to": "chill"})
    assert r.status_code == 409
    assert isinstance(r.json()["detail"], str)
    assert "fresh" in store.vocabulary()


def test_rename_to_an_invalid_word_is_422(client, store):
    assert client.post("/vocabulary/fresh/rename", json={"to": "a,b"}).status_code == 422
    assert "fresh" in store.vocabulary()


def test_rename_or_remove_unknown_word_is_404(client):
    assert client.post("/vocabulary/groovy/rename", json={"to": "x"}).status_code == 404
    assert client.delete("/vocabulary/groovy").status_code == 404


def test_remove_word_strips_it_from_files(client, store, make_stored_track):
    t = make_stored_track(words=["chill", "fresh"])
    other = make_stored_track(words=["fresh"])
    r = client.delete("/vocabulary/fresh")
    assert r.status_code == 200
    assert _genre(t["path"]) == "chill"
    assert _genre(other["path"]) is None
    assert "fresh" not in store.vocabulary()
    assert store.get_tags(t["id"])[0] == {"chill"}


def test_vocabulary_change_does_not_confirm_tracks(client, store, track_tagged_fresh):
    client.post("/vocabulary/fresh/rename", json={"to": "crisp"})
    assert store.get_tags(track_tagged_fresh["id"])[2] is False


def test_rename_skips_files_it_cannot_write_and_lists_them(client, store, make_stored_track,
                                                           monkeypatch):
    ok = make_stored_track("Good", "One", words=["fresh"])
    stuck = make_stored_track("Stuck", "Two", "Club Mix", words=["fresh"])
    gone = make_stored_track("Gone", "Three", words=["fresh"])
    gone["path"].unlink()
    real_write = corrections.write_moods

    def write(path, *args, **kwargs):
        if Path(path) == stuck["path"]:
            raise PermissionError(13, "in use")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections, "write_moods", write)
    r = client.post("/vocabulary/fresh/rename", json={"to": "crisp"})
    assert r.status_code == 200
    skipped = {s["id"]: s for s in r.json()["skipped"]}
    assert set(skipped) == {stuck["id"], gone["id"]}
    assert skipped[stuck["id"]]["name"] == "Stuck - Two (Club Mix)"
    assert _genre(ok["path"]) == "crisp"
    assert _genre(stuck["path"]) == "fresh"  # the file keeps the old word
    assert store.vocabulary().count("crisp") == 1  # the word itself still changed
    assert store.get_tags(stuck["id"])[0] == {"crisp"}


def test_remove_skips_files_it_cannot_write_and_lists_them(client, store, make_stored_track,
                                                           monkeypatch):
    t = make_stored_track(words=["fresh"])
    _locked(monkeypatch)
    r = client.delete("/vocabulary/fresh")
    assert r.status_code == 200
    assert [s["id"] for s in r.json()["skipped"]] == [t["id"]]
    assert _genre(t["path"]) == "fresh"
    assert "fresh" not in store.vocabulary()


# -- learning ---------------------------------------------------------------------------

@pytest.mark.parametrize("call", [
    lambda c, tid: c.post(f"/tracks/{tid}/words/fresh"),
    lambda c, tid: c.post(f"/tracks/{tid}/energy", json={"delta": 1}),
    lambda c, tid: c.post(f"/tracks/{tid}/confirm"),
    lambda c, tid: c.post("/vocabulary", json={"word": "groovy"}),
    lambda c, tid: c.post("/vocabulary/fresh/rename", json={"to": "crisp"}),
    lambda c, tid: c.delete("/vocabulary/erotic"),
])
def test_every_change_refits_the_mood_model(client, track, mood_model, store, call):
    fits = len(mood_model.fits)
    assert call(client, track["id"]).status_code == 200
    assert len(mood_model.fits) == fits + 1
    examples, vocabulary = mood_model.fits[-1]
    assert vocabulary == store.vocabulary()
    assert examples == len(store.confirmed_examples())


def test_refit_learns_from_corrections(client, make_stored_track, mood_model, store):
    import numpy as np

    rng = np.random.default_rng(0)
    for i in range(20):
        t = make_stored_track(words=["chill"] if i % 2 else [])
        store.save_embedding(t["id"], rng.standard_normal(8).astype(np.float32))
        client.post(f"/tracks/{t['id']}/confirm")
    assert "chill" in mood_model.learned_words()


def test_failed_refit_is_logged_and_does_not_break_the_page(client, track, mood_model,
                                                            monkeypatch, caplog):
    def broken(examples, vocabulary):
        raise RuntimeError("boom")

    monkeypatch.setattr(mood_model, "fit", broken)
    r = client.post(f"/tracks/{track['id']}/confirm")
    assert r.status_code == 200
    assert "boom" in caplog.text


# -- cross-site protection --------------------------------------------------------------

@pytest.mark.parametrize("route", ["/words/fresh", "/confirm"])
def test_foreign_origin_is_refused_and_changes_nothing(client, store, track, mood_model, route):
    before = track["path"].read_bytes()
    fits = len(mood_model.fits)
    r = client.post(f"/tracks/{track['id']}{route}", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert "\n" not in r.text.strip() and r.text.strip()
    assert track["path"].read_bytes() == before
    assert store.get_tags(track["id"]) == ({"chill"}, 5, False)
    assert len(mood_model.fits) == fits


@pytest.mark.parametrize("origin", ["http://localhost:8765", "http://127.0.0.1", "null"])
def test_origin_with_another_host_or_port_is_refused(client, track, origin):
    r = client.post(f"/tracks/{track['id']}/confirm", headers={"Origin": origin})
    assert r.status_code == 403


def test_same_origin_is_allowed(client, store, track):
    r = client.post(f"/tracks/{track['id']}/words/fresh", headers={"Origin": "http://localhost"})
    assert r.status_code == 200
    assert store.get_tags(track["id"])[0] == {"chill", "fresh"}


def test_same_origin_with_a_port_is_allowed(client, track):
    r = client.post(f"/tracks/{track['id']}/confirm",
                    headers={"Host": "192.168.1.20:8765", "Origin": "http://192.168.1.20:8765"})
    assert r.status_code == 200


def test_no_origin_is_allowed(client, track):
    assert client.post(f"/tracks/{track['id']}/confirm").status_code == 200


def test_foreign_origin_on_a_get_is_allowed(client):
    assert client.get("/", headers={"Origin": "http://evil.example"}).status_code == 200


def test_a_host_name_other_than_localhost_is_refused(client):
    assert client.get("/", headers={"Host": "evil.example:8765"}).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 403


@pytest.mark.parametrize("host", ["192.168.1.20:8765", "localhost:8765", "127.0.0.1:8765",
                                  "[::1]:8765", "[fe80::1]", "LOCALHOST:8765"])
def test_localhost_and_ip_addresses_are_allowed(client, host):
    assert client.get("/", headers={"Host": host}).status_code == 200


def test_missing_host_header_is_400(settings, store, mood_model):
    import asyncio

    app = create_app(settings, store, mood_model)
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "GET", "scheme": "http", "path": "/", "raw_path": b"/",
             "root_path": "", "query_string": b"", "headers": [],
             "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8765)}
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 400


# -- files a vocabulary change could not write --------------------------------------------

def _rename_with_one_stuck(client, make_stored_track, monkeypatch):
    ok = make_stored_track("Good", "One", words=["fresh"])
    stuck = make_stored_track("Stuck", "Two", words=["fresh"], energy=6)
    real_write = corrections.write_moods

    def write(path, *args, **kwargs):
        if Path(path) == stuck["path"]:
            raise PermissionError(13, "in use")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections, "write_moods", write)
    assert client.post("/vocabulary/fresh/rename", json={"to": "crisp"}).status_code == 200
    monkeypatch.setattr(corrections, "write_moods", real_write)
    return ok, stuck


def test_partial_rename_flags_only_the_skipped_track(client, store, make_stored_track,
                                                     monkeypatch):
    ok, stuck = _rename_with_one_stuck(client, make_stored_track, monkeypatch)
    assert store.get_track(stuck["id"])["file_stale"] is True
    assert store.get_track(ok["id"])["file_stale"] is False


def test_partial_remove_flags_the_skipped_track(client, store, make_stored_track, monkeypatch):
    t = make_stored_track(words=["fresh"])
    _locked(monkeypatch)
    client.delete("/vocabulary/fresh")
    assert store.get_track(t["id"])["file_stale"] is True


def test_flag_shows_on_the_row_after_a_reload(client, make_stored_track, monkeypatch):
    ok, stuck = _rename_with_one_stuck(client, make_stored_track, monkeypatch)
    html = client.get("/").text
    assert STALE in _row_html(html, stuck["id"])
    assert STALE not in _row_html(html, ok["id"])


def test_looks_right_on_a_flagged_track_writes_the_file_and_clears_the_flag(
        client, store, make_stored_track, monkeypatch, sample_analysis):
    ok, stuck = _rename_with_one_stuck(client, make_stored_track, monkeypatch)
    assert _genre(stuck["path"]) == "fresh"
    r = client.post(f"/tracks/{stuck['id']}/confirm")
    assert r.status_code == 200
    assert _genre(stuck["path"]) == "crisp"
    assert _comment(stuck["path"]) == "E6"
    assert _apic(stuck["path"]) == generate_cover(stuck["name"], sample_analysis.energy_curve,
                                                  ["crisp"], 6)
    assert store.get_track(stuck["id"])["file_stale"] is False
    assert store.get_tags(stuck["id"]) == ({"crisp"}, 6, True)
    assert STALE not in r.text


def test_a_word_toggle_on_a_flagged_track_clears_the_flag(client, store, make_stored_track,
                                                          monkeypatch):
    ok, stuck = _rename_with_one_stuck(client, make_stored_track, monkeypatch)
    client.post(f"/tracks/{stuck['id']}/words/chill")
    assert _genre(stuck["path"]) == "chill, crisp"
    assert store.get_track(stuck["id"])["file_stale"] is False


def test_failed_looks_right_on_a_flagged_track_leaves_it_flagged_and_unconfirmed(
        client, store, make_stored_track, monkeypatch, mood_model):
    ok, stuck = _rename_with_one_stuck(client, make_stored_track, monkeypatch)
    _locked(monkeypatch)
    fits = len(mood_model.fits)
    r = client.post(f"/tracks/{stuck['id']}/confirm")
    assert r.status_code == 409
    assert r.json()["detail"] == LOCKED
    assert store.get_track(stuck["id"])["file_stale"] is True
    assert store.get_tags(stuck["id"])[2] is False  # not a training example yet
    assert len(store.confirmed_examples()) == 0
    assert len(mood_model.fits) == fits


def test_looks_right_on_a_flagged_track_whose_file_is_gone_is_410(client, store,
                                                                  make_stored_track, monkeypatch):
    ok, stuck = _rename_with_one_stuck(client, make_stored_track, monkeypatch)
    stuck["path"].unlink()
    assert client.post(f"/tracks/{stuck['id']}/confirm").status_code == 410
    assert store.get_track(stuck["id"])["file_stale"] is True
    assert store.get_tags(stuck["id"])[2] is False


def test_looks_right_without_the_flag_still_leaves_the_file_alone(client, track, monkeypatch):
    _locked(monkeypatch)  # any write attempt would fail
    assert client.post(f"/tracks/{track['id']}/confirm").status_code == 200
