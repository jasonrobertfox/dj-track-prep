import pytest
import requests

from trackprep import playlist
from trackprep.playlist import Entry, PlaylistError, fetch, playlist_id, song_url

LINK = "https://music.youtube.com/playlist?list=PLabc123"


def _item(title, artist, duration, video_id="vid"):
    def column(text):
        return {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": text}]}}}
    item = {"flexColumns": [column(title), column(artist)],
            "fixedColumns": [{"musicResponsiveListItemFixedColumnRenderer":
                              {"text": {"runs": [{"text": duration}]}}}]}
    if video_id is not None:
        item["playlistItemData"] = {"videoId": video_id}
    return {"musicResponsiveListItemRenderer": item}


def _page(items, token=None):
    contents = list(items)
    if token:
        contents.append({"continuationItemRenderer": {"continuationEndpoint": {
            "continuationCommand": {"token": token}}}})
    return {"contents": {"deep": [{"musicPlaylistShelfRenderer": {"contents": contents}}]}}


class FakeYouTube:
    def __init__(self, pages):
        self.pages = pages  # first page under "start", the rest under their token
        self.bodies = []

    def __call__(self, body):
        self.bodies.append(body)
        return self.pages[body.get("continuation", "start")]


def test_playlist_id_from_links_and_ids():
    assert playlist_id(LINK) == "PLabc123"
    assert playlist_id("https://www.youtube.com/playlist?list=PLabc123&si=x") == "PLabc123"
    assert playlist_id("music.youtube.com/playlist?list=PLabc123") == "PLabc123"
    assert playlist_id("  PLabc123 ") == "PLabc123"


@pytest.mark.parametrize("bad", ["", "https://music.youtube.com/watch?v=abc", "two words"])
def test_playlist_id_refuses_what_is_not_a_playlist(bad):
    with pytest.raises(PlaylistError):
        playlist_id(bad)


def test_fetch_reads_every_page_in_order():
    yt = FakeYouTube({
        "start": _page([_item("One", "A", "3:00", "v1"), _item("Two", "B", "4:00", "v2")], "t2"),
        "t2": _page([_item("Three", "C", "5:00", "v3")]),
    })
    assert fetch(LINK, post=yt) == [Entry("v1", "One", "A", "3:00"), Entry("v2", "Two", "B", "4:00"),
                                    Entry("v3", "Three", "C", "5:00")]
    assert yt.bodies[0]["browseId"] == "VLPLabc123"
    assert yt.bodies[1]["continuation"] == "t2"


def test_an_unplayable_entry_has_no_video_id_and_keeps_its_place():
    yt = FakeYouTube({"start": _page([_item("Gone", "A", "3:29", None)])})
    (entry,) = fetch(LINK, post=yt)
    assert entry.video_id is None and entry.title == "Gone"
    assert entry.key == "title:Gone|A"


def test_the_same_entry_is_listed_once():
    yt = FakeYouTube({"start": _page([_item("One", "A", "3:00", "v1"), _item("One", "A", "3:00", "v1")])})
    assert len(fetch(LINK, post=yt)) == 1


def test_an_empty_answer_is_an_error_not_an_empty_playlist():
    with pytest.raises(PlaylistError):
        fetch(LINK, post=FakeYouTube({"start": {"contents": {}}}))


def test_a_network_failure_is_a_playlist_error():
    def down(body):
        raise requests.ConnectionError("no network")
    with pytest.raises(PlaylistError) as e:
        fetch(LINK, post=down)
    assert "Could not read the playlist" in str(e.value)


def test_a_continuation_that_never_ends_stops(monkeypatch):
    monkeypatch.setattr(playlist, "MAX_PAGES", 3)
    calls = []

    def endless(body):
        calls.append(body)
        return _page([_item(f"Song {len(calls)}", "A", "3:00", f"v{len(calls)}")], "again")
    assert len(fetch(LINK, post=endless)) == 3


def test_fetch_never_touches_the_network_with_a_fake(no_network):
    yt = FakeYouTube({"start": _page([_item("One", "A", "3:00", "v1")])})
    assert len(fetch(LINK, post=yt)) == 1


def test_song_url():
    assert song_url("abc", "Any") == "https://music.youtube.com/watch?v=abc"
    assert song_url(None, "Give Me & One") == "https://music.youtube.com/search?q=Give%20Me%20%26%20One"
