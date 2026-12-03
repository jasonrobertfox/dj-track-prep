"""Real covers from the playlist: fetched as pictures only, and only over a cover the tool drew."""
import hashlib
import io

import pytest
from PIL import Image

from trackprep import cli, covers, playlist
from trackprep.artwork import embedded_art
from trackprep.covers import cover_for


def picture(width, height, color=(200, 30, 30), fmt="JPEG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), color).save(out, format=fmt)
    return out.getvalue()


def size_of(data: bytes) -> tuple[int, int]:
    return Image.open(io.BytesIO(data)).size


def test_an_album_picture_is_asked_for_at_full_size():
    asked = []

    def get(url):
        asked.append(url)
        return picture(600, 600)
    cover = cover_for("https://yt3.googleusercontent.com/abc=w60-h60-l90-rj", "vid12345678", get)
    assert asked == ["https://yt3.googleusercontent.com/abc=w600-h600-l90-rj"]
    assert size_of(cover) == (600, 600)


def test_a_video_uses_the_sharpest_still_that_exists_and_keeps_its_middle_square():
    asked = []

    def get(url):
        asked.append(url.rsplit("/", 1)[1])
        return picture(1280, 720) if url.endswith("hq720.jpg") else None
    cover = cover_for("https://i.ytimg.com/vi/vid12345678/hqdefault.jpg?sqp=x", "vid12345678", get)
    assert asked == ["maxresdefault.jpg", "hq720.jpg"]
    assert size_of(cover) == (600, 600)


def test_black_bars_on_a_four_by_three_still_are_cut_off():
    still = Image.new("RGB", (640, 480), (0, 0, 0))
    still.paste(Image.new("RGB", (640, 360), (0, 200, 0)), (0, 60))  # the 16:9 picture
    out = io.BytesIO()
    still.save(out, format="JPEG")
    cover = Image.open(io.BytesIO(covers._square(out.getvalue())))
    assert all(cover.getpixel(xy)[1] > 150 for xy in [(5, 5), (300, 5), (595, 595)])


def test_nothing_usable_gives_no_cover():
    assert cover_for(None, None, lambda url: picture(600, 600)) is None
    assert cover_for("https://i.ytimg.com/vi/x/hq.jpg", "vid12345678", lambda url: None) is None
    assert cover_for("https://i.ytimg.com/vi/x/hq.jpg", "vid12345678", lambda url: b"not a picture") is None
    assert cover_for("https://i.ytimg.com/vi/x/hq.jpg", "vid12345678", lambda url: picture(60, 60)) is None
    assert cover_for("https://i.ytimg.com/vi/x/hq.jpg", "../../etc", lambda url: picture(600, 600)) is None


def test_only_youtubes_image_servers_are_asked(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("made a request")
    monkeypatch.setattr(covers.requests, "get", boom)
    assert covers._get("https://example.com/x.jpg") is None
    assert covers._get("http://i.ytimg.com/vi/x/hq720.jpg") is None


def test_the_playlist_reader_keeps_each_entrys_picture():
    def item(title, thumbs):
        return {"musicResponsiveListItemRenderer": {
            "flexColumns": [{"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": title}]}}},
                            {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Artist"}]}}}],
            "playlistItemData": {"videoId": "vid" + title},
            **({"thumbnail": {"musicThumbnailRenderer": {"thumbnail": {"thumbnails": thumbs}}}}
               if thumbs is not None else {})}}
    data = {"contents": [item("A", [{"url": "https://x/small"}, {"url": "https://x/big"}]),
                         item("B", None), item("C", [{"url": "javascript:alert(1)"}])]}
    assert [e.thumbnail for e in playlist._entries(data)] == ["https://x/big", None, None]


def test_the_store_keeps_a_picture_once_seen(store):
    from trackprep.playlist import Entry
    store.save_playlist([Entry("v1", "A", "B", "3:00", "https://x/pic")], "2026-12-01T10:00:00")
    store.save_playlist([Entry("v1", "A", "B", "3:00", None)], "2026-12-01T11:00:00")
    assert store.playlist_items()[0]["thumbnail"] == "https://x/pic"


@pytest.fixture
def on_playlist(settings, store, make_stored_track, monkeypatch):
    """A stored track with a drawn cover that is clearly an entry on the playlist."""
    from trackprep.playlist import Entry
    track = make_stored_track("Artist", "Title")
    settings.playlist = "PLabc"
    entry = Entry("vid12345678", "Title", "Artist", "3:00", "https://i.ytimg.com/vi/vid12345678/hq.jpg")
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    store.save_playlist([entry], "2026-12-01T10:00:00")
    monkeypatch.setattr("trackprep.web.app.refresh_playlist", lambda settings, store: 1)
    return track


def test_covers_replaces_a_drawn_cover_with_the_playlists_picture(on_playlist, store, monkeypatch):
    new = picture(600, 600, (10, 10, 200))
    monkeypatch.setattr(cli, "cover_for", lambda thumbnail, video_id: new)
    assert store.get_track(on_playlist["id"])["art_source"] == "generated"
    assert cli.main(["covers"]) == 0
    assert embedded_art(on_playlist["path"]) == new
    assert store.get_track(on_playlist["id"])["art_source"] == "lookup"
    monkeypatch.setattr(cli, "cover_for", lambda *a: pytest.fail("fetched again"))
    assert cli.main(["covers"]) == 0  # nothing left to do: the cover is no longer a drawn one


def test_covers_leaves_a_cover_changed_outside_the_tool(on_playlist, store, monkeypatch):
    from trackprep.tags import write_cover
    mine = picture(500, 500, (1, 2, 3), fmt="PNG")
    write_cover(on_playlist["path"], mine)  # as if set in other software
    monkeypatch.setattr(cli, "cover_for", lambda *a: pytest.fail("should not fetch"))
    assert cli.main(["covers"]) == 0
    assert embedded_art(on_playlist["path"]) == mine


def test_covers_keeps_the_drawn_cover_when_nothing_is_fetched(on_playlist, store, monkeypatch):
    before = embedded_art(on_playlist["path"])
    monkeypatch.setattr(cli, "cover_for", lambda *a: None)
    assert cli.main(["covers"]) == 1
    assert embedded_art(on_playlist["path"]) == before
    assert store.get_track(on_playlist["id"])["art_source"] == "generated"
    assert hashlib.sha256(before).hexdigest() == store.get_track(on_playlist["id"])["cover_hash"]
