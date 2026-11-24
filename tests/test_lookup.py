import io
import socket
import urllib.error
import urllib.request

import acoustid
import musicbrainzngs
import pytest
from musicbrainzngs import musicbrainz as mb_module
from PIL import Image

from trackprep import lookup
from trackprep.config import Settings
from trackprep.lookup import MAX_ART_BYTES, identify, make_identify
from trackprep.models import Metadata

KEY = "test-key"


# -- no network, ever ----------------------------------------------------------------------

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail the test if anything tries a real connection or a DNS lookup."""

    def _refuse(*args, **kwargs):
        pytest.fail(f"a test tried to use the network: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse)
    monkeypatch.setattr(socket, "getaddrinfo", _refuse)
    monkeypatch.setattr(socket, "create_connection", _refuse)
    # musicbrainzngs sleeps between requests to stay under one a second; not needed here.
    monkeypatch.setattr(mb_module, "do_rate_limit", False)


def test_network_guard_catches_a_real_connection():
    with pytest.raises(pytest.fail.Exception):
        socket.create_connection(("musicbrainz.org", 443), timeout=1)
    s = socket.socket()
    try:
        with pytest.raises(pytest.fail.Exception):
            s.connect(("127.0.0.1", 9))
    finally:
        s.close()


# -- fakes for the three services -------------------------------------------------------------

def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, "JPEG")
    return buf.getvalue()


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, "PNG")
    return buf.getvalue()


def _recording(artist_credit=None, title="Song", releases=None):
    rec = {"id": "rec-1", "title": title,
           "artist-credit": [{"artist": {"id": "a1", "name": "Artist"}}]
           if artist_credit is None else artist_credit}
    rec["release-list"] = ([{"id": "rel-1", "date": "2019-05-01"}]
                           if releases is None else releases)
    return {"recording": rec}


_DEFAULT = object()


class Services:
    """Stands in for fingerprinting, AcoustID, MusicBrainz and the Cover Art Archive."""

    def __init__(self):
        self.score = 0.95
        self.acoustid_response = _DEFAULT  # when set, returned as is
        self.recording = _recording()
        self.cover = musicbrainzngs.ResponseError("404: no cover")
        self.fingerprint_error = None
        self.lookup_error = None
        self.mb_error = None
        self.fingerprint_calls = []
        self.lookup_calls = []
        self.mb_calls = []
        self.cover_calls = []

    def fingerprint_file(self, path, *args, **kwargs):
        self.fingerprint_calls.append(path)
        if self.fingerprint_error is not None:
            raise self.fingerprint_error
        return 30.0, b"AQAAfingerprint"

    def lookup(self, apikey, fingerprint, duration, meta=None, timeout=None):
        self.lookup_calls.append({"apikey": apikey, "fingerprint": fingerprint,
                                  "duration": duration, "meta": meta, "timeout": timeout})
        if self.lookup_error is not None:
            raise self.lookup_error
        if self.acoustid_response is not _DEFAULT:
            return self.acoustid_response
        return {"status": "ok",
                "results": [{"id": "x", "score": self.score, "recordings": [{"id": "rec-1"}]}]}

    def get_recording_by_id(self, recording_id, includes=()):
        self.mb_calls.append((recording_id, list(includes)))
        if self.mb_error is not None:
            raise self.mb_error
        return self.recording

    def get_image_front(self, release_id, size=None):
        self.cover_calls.append((release_id, size))
        if isinstance(self.cover, BaseException):
            raise self.cover
        return self.cover


@pytest.fixture
def acoustid_fakes(monkeypatch):
    s = Services()
    monkeypatch.setattr(acoustid, "fingerprint_file", s.fingerprint_file)
    monkeypatch.setattr(acoustid, "lookup", s.lookup)
    return s


@pytest.fixture
def services(acoustid_fakes, monkeypatch):
    s = acoustid_fakes
    monkeypatch.setattr(musicbrainzngs, "get_recording_by_id", s.get_recording_by_id)
    monkeypatch.setattr(musicbrainzngs, "get_image_front", s.get_image_front)
    return s


@pytest.fixture
def track(make_mp3):
    return make_mp3(seconds=1, name="Some - Track.mp3")


# -- the brief's four ---------------------------------------------------------------------------

def test_returns_none_when_offline(track, services):
    services.lookup_error = acoustid.WebServiceError("HTTP request failed: no network")
    assert identify(track, key=KEY) is None
    assert services.mb_calls == []


def test_returns_none_below_confidence(track, services):
    services.score = 0.6
    assert identify(track, key=KEY) is None
    assert services.mb_calls == [] and services.cover_calls == []


def test_returns_metadata_at_high_confidence(track, services):
    services.score = 0.95
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)


@pytest.mark.parametrize("where", ["fingerprint", "lookup", "musicbrainz"])
def test_never_raises(track, services, where):
    error = RuntimeError("boom")
    if where == "fingerprint":
        services.fingerprint_error = error
    elif where == "lookup":
        services.lookup_error = error
    else:
        services.mb_error = error
    assert identify(track, key=KEY) is None


# -- every failure is None ------------------------------------------------------------------------

def test_exactly_the_minimum_score_passes(track, services):
    services.score = 0.85
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)


def test_just_below_the_minimum_score_fails(track, services):
    services.score = 0.8499
    assert identify(track, key=KEY) is None


@pytest.mark.parametrize("key", [None, "", "   "])
def test_no_key_means_no_fingerprint_and_no_network(track, services, key):
    assert identify(track, key=key) is None
    assert services.fingerprint_calls == [] and services.lookup_calls == []


def test_missing_fingerprint_tool_gives_none(track, services):
    services.fingerprint_error = acoustid.NoBackendError("fpcalc not found")
    assert identify(track, key=KEY) is None
    assert services.lookup_calls == []


def test_timeout_gives_none(track, services):
    services.lookup_error = acoustid.WebServiceError("HTTP request timed out (8.0s)")
    assert identify(track, key=KEY) is None


def test_musicbrainz_error_gives_none(track, services):
    services.mb_error = musicbrainzngs.NetworkError("down")
    assert identify(track, key=KEY) is None


@pytest.mark.parametrize("response", [
    None, "not json", [], {}, {"status": "error", "error": {"message": "invalid API key"}},
    {"status": "ok"}, {"status": "ok", "results": []},
    {"status": "ok", "results": [{"score": 0.99}]},
    {"status": "ok", "results": [{"score": 0.99, "recordings": []}]},
    {"status": "ok", "results": [{"score": "high", "recordings": [{"id": "rec-1"}]}]},
    {"status": "ok", "results": [{"score": 0.99, "recordings": [{"title": "no id"}]}]},
    {"status": "ok", "results": ["junk"]},
])
def test_malformed_acoustid_response_gives_none(track, services, response):
    services.acoustid_response = response
    assert identify(track, key=KEY) is None


@pytest.mark.parametrize("recording", [
    None, {}, {"recording": None}, {"recording": "junk"}, {"recording": {"title": "Song"}},
])
def test_malformed_musicbrainz_response_gives_none(track, services, recording):
    services.recording = recording
    assert identify(track, key=KEY) is None


def test_no_artist_gives_none(track, services):
    services.recording = _recording(artist_credit=[])
    assert identify(track, key=KEY) is None


def test_blank_title_gives_none(track, services):
    services.recording = _recording(title="  ")
    assert identify(track, key=KEY) is None


def test_undecodable_file_gives_none(track, services):
    services.fingerprint_error = acoustid.FingerprintGenerationError("audio could not be decoded")
    assert identify(track, key=KEY) is None
    assert services.lookup_calls == []


def test_failure_logs_one_line_with_the_reason(track, services, caplog):
    services.score = 0.6
    with caplog.at_level("DEBUG", logger="trackprep.lookup"):
        identify(track, key=KEY)
    records = [r for r in caplog.records if r.name == "trackprep.lookup"]
    assert len(records) == 1
    assert records[0].levelname in ("DEBUG", "INFO")
    assert "0.6" in records[0].getMessage() and track.name in records[0].getMessage()


# -- which recording, artist, title and year ---------------------------------------------------

def test_takes_the_best_scoring_recording(track, services):
    services.acoustid_response = {"status": "ok", "results": [
        {"score": 0.90, "recordings": [{"id": "rec-a"}]},
        {"score": 0.97, "recordings": [{"id": "rec-b"}, {"id": "rec-c"}]},
        {"score": 0.88, "recordings": [{"id": "rec-d"}]},
    ]}
    assert identify(track, key=KEY) is not None
    assert [call[0] for call in services.mb_calls] == ["rec-b"]


def test_asks_musicbrainz_for_artists_and_releases(track, services):
    identify(track, key=KEY)
    assert services.mb_calls == [("rec-1", ["artists", "releases"])]


def test_passes_the_key_fingerprint_and_timeout_to_acoustid(track, services):
    identify(track, timeout=3.5, key=KEY)
    [call] = services.lookup_calls
    assert call["apikey"] == KEY
    assert call["fingerprint"] == b"AQAAfingerprint"
    assert call["duration"] == 30.0
    assert call["timeout"] == 3.5


def test_artists_joined_by_their_join_phrases(track, services):
    services.recording = _recording(artist_credit=[
        {"artist": {"name": "Alpha"}}, " feat. ",
        {"artist": {"name": "Beta"}}, " & ",
        {"artist": {"name": "Gamma"}},
    ])
    assert identify(track, key=KEY).artist == "Alpha feat. Beta & Gamma"


def test_artists_without_join_phrases_joined_with_comma(track, services):
    services.recording = _recording(artist_credit=[
        {"artist": {"name": "Alpha"}}, {"artist": {"name": "Beta"}},
    ])
    assert identify(track, key=KEY).artist == "Alpha, Beta"


def test_credited_name_wins_over_artist_name(track, services):
    services.recording = _recording(artist_credit=[
        {"artist": {"name": "Real Name"}, "name": "Stage Name"},
    ])
    assert identify(track, key=KEY).artist == "Stage Name"


def test_year_is_from_the_earliest_release(track, services):
    services.recording = _recording(releases=[
        {"id": "rel-late", "date": "2021-02-03"},
        {"id": "rel-undated"},
        {"id": "rel-early", "date": "2017-11"},
        {"id": "rel-junk", "date": "soon"},
    ])
    assert identify(track, key=KEY).year == "2017"


def test_year_is_none_without_dated_releases(track, services):
    services.recording = _recording(releases=[{"id": "rel-1"}, {"id": "rel-2", "date": ""}])
    meta = identify(track, key=KEY)
    assert meta == Metadata("Artist", "Song", None, None)


# -- cover art -------------------------------------------------------------------------------

def test_jpeg_cover_is_returned(track, services):
    services.cover = _jpeg()
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", services.cover)


def test_png_cover_is_returned(track, services):
    services.cover = _png()
    assert identify(track, key=KEY).artwork == services.cover


def test_cover_comes_from_the_earliest_release(track, services):
    services.cover = _jpeg()
    services.recording = _recording(releases=[
        {"id": "rel-late", "date": "2021"}, {"id": "rel-early", "date": "2017-11"},
    ])
    identify(track, key=KEY)
    assert [call[0] for call in services.cover_calls] == ["rel-early"]


def test_cover_that_is_not_jpeg_or_png_is_dropped(track, services):
    services.cover = b"GIF89a" + b"\x00" * 64
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)


def test_cover_larger_than_5_mb_is_dropped(track, services):
    services.cover = _jpeg() + b"\x00" * MAX_ART_BYTES
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)


def test_cover_of_exactly_5_mb_is_kept(track, services):
    jpeg = _jpeg()
    services.cover = jpeg + b"\x00" * (MAX_ART_BYTES - len(jpeg))
    assert identify(track, key=KEY).artwork == services.cover


@pytest.mark.parametrize("error", [
    musicbrainzngs.ResponseError("404"), musicbrainzngs.NetworkError("timed out"),
    TimeoutError("slow"), RuntimeError("boom"),
])
def test_cover_failure_keeps_the_rest(track, services, error):
    services.cover = error
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)


def test_no_release_means_no_cover_request(track, services):
    services.recording = _recording(releases=[])
    assert identify(track, key=KEY) == Metadata("Artist", "Song", None, None)
    assert services.cover_calls == []


def test_one_request_per_service(track, services):
    services.cover = _jpeg()
    identify(track, key=KEY)
    assert len(services.lookup_calls) == 1
    assert len(services.mb_calls) == 1
    assert len(services.cover_calls) == 1


# -- what actually goes over the wire (musicbrainzngs with a fake HTTP layer) ------------------

class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.bytes_read = 0

    def read(self, size=-1):
        chunk = super().read(size)
        self.bytes_read += len(chunk)
        return chunk


class FakeHttp:
    """Replaces urllib's OpenerDirector.open; answers by URL, records each request."""

    def __init__(self):
        self.requests = []  # (url, user agent, timeout)
        self.answers = {}  # url fragment -> bytes or exception
        self.responses = []

    def open(self, opener, req, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT):
        url = req.full_url if hasattr(req, "full_url") else req
        self.requests.append((url, req.get_header("User-agent"), timeout))
        for fragment, answer in self.answers.items():
            if fragment in url:
                if isinstance(answer, BaseException):
                    raise answer
                response = FakeResponse(answer)
                self.responses.append(response)
                return response
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))


RECORDING_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<metadata xmlns="http://musicbrainz.org/ns/mmd-2.0#"><recording id="rec-1"><title>Song</title>
<artist-credit><name-credit joinphrase=" feat. "><artist id="a1"><name>Artist</name></artist>
</name-credit><name-credit><artist id="a2"><name>Guest</name></artist></name-credit>
</artist-credit><release-list count="1"><release id="rel-1"><title>Album</title>
<date>2019-05-01</date></release></release-list></recording></metadata>"""


@pytest.fixture
def http(monkeypatch, acoustid_fakes):
    """Real musicbrainzngs calls over a fake HTTP layer; fingerprint and AcoustID stay faked."""
    fake = FakeHttp()
    monkeypatch.setattr(urllib.request.OpenerDirector, "open",
                        lambda self, req, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT:
                        fake.open(self, req, data, timeout))
    fake.answers["/ws/2/recording/rec-1"] = RECORDING_XML
    return fake


def test_real_client_end_to_end(track, http):
    http.answers["coverartarchive.org/release/rel-1/front"] = _jpeg()
    meta = identify(track, timeout=2.5, key=KEY)
    assert meta == Metadata("Artist feat. Guest", "Song", "2019", _jpeg())
    urls = [url for url, _, _ in http.requests]
    assert len(urls) == 2
    assert "musicbrainz.org/ws/2/recording/rec-1" in urls[0]
    assert "coverartarchive.org/release/rel-1/front" in urls[1]


def test_every_musicbrainz_request_carries_the_timeout(track, http):
    http.answers["coverartarchive.org/release/rel-1/front"] = _jpeg()
    identify(track, timeout=2.5, key=KEY)
    assert [timeout for _, _, timeout in http.requests] == [2.5, 2.5]


def test_user_agent_names_the_tool_and_its_home(track, http):
    identify(track, key=KEY)
    agents = {agent for _, agent, _ in http.requests}
    assert len(agents) == 1
    [agent] = agents
    assert agent.startswith(f"trackprep/{lookup.APP_VERSION} ")
    assert "https://github.com/jasonrobertfox/dj-track-prep" in agent


@pytest.mark.parametrize("error", [
    urllib.error.HTTPError("u", 503, "Service Unavailable", {}, io.BytesIO(b"")),
    socket.timeout("timed out"),
    ConnectionResetError(104, "Connection reset by peer"),
])
def test_no_retries_on_musicbrainz_errors(track, http, error):
    # Left alone, musicbrainzngs retries these up to eight times with growing pauses.
    http.answers["/ws/2/recording/rec-1"] = error
    assert identify(track, key=KEY) is None
    assert len(http.requests) == 1


def test_no_retries_on_cover_errors(track, http):
    http.answers["coverartarchive.org"] = urllib.error.HTTPError(
        "u", 503, "Service Unavailable", {}, io.BytesIO(b""))
    assert identify(track, key=KEY) == Metadata("Artist feat. Guest", "Song", "2019", None)
    assert len(http.requests) == 2


def test_oversized_cover_is_not_read_to_the_end(track, http):
    big = _jpeg() + b"\x00" * (3 * MAX_ART_BYTES)
    http.answers["coverartarchive.org/release/rel-1/front"] = big
    meta = identify(track, key=KEY)
    assert meta == Metadata("Artist feat. Guest", "Song", "2019", None)
    cover_response = http.responses[-1]
    assert cover_response.bytes_read <= MAX_ART_BYTES + lookup.READ_CHUNK


def test_slow_body_is_cut_off_at_the_deadline(track, http, monkeypatch):
    clock = iter(range(0, 1000, 10))  # every look at the clock moves it 10 s on
    monkeypatch.setattr(lookup, "_clock", lambda: float(next(clock)))
    assert identify(track, timeout=8.0, key=KEY) is None
    assert len(http.requests) == 1


def test_library_settings_are_restored_afterwards(track, http):
    before = mb_module._safe_read
    identify(track, key=KEY)
    assert mb_module._safe_read is before


# -- the factory ---------------------------------------------------------------------------------

def test_factory_gives_nothing_when_lookup_is_disabled():
    assert make_identify(Settings(lookup_enabled=False, acoustid_key=KEY)) is None


@pytest.mark.parametrize("key", [None, "", "  "])
def test_factory_gives_nothing_without_a_key(key):
    assert make_identify(Settings(acoustid_key=key)) is None


def test_factory_binds_the_key(track, services):
    found = make_identify(Settings(acoustid_key=KEY))
    assert callable(found)
    assert found(track) == Metadata("Artist", "Song", "2019", None)
    assert services.lookup_calls[0]["apikey"] == KEY
    assert services.lookup_calls[0]["timeout"] == lookup.DEFAULT_TIMEOUT
