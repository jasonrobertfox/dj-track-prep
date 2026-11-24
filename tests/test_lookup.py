import io
import json
import socket
import threading
import time

import acoustid
import pytest
import requests
from PIL import Image
from urllib3.response import HTTPResponse

from trackprep import lookup
from trackprep.config import Settings
from trackprep.lookup import MAX_ART_BYTES, MAX_JSON_BYTES, identify, make_identify
from trackprep.models import Metadata

KEY = "test-key"

pytestmark = pytest.mark.usefixtures("no_network")


def test_network_guard_catches_a_real_connection():
    with pytest.raises(pytest.fail.Exception):
        socket.create_connection(("musicbrainz.org", 443), timeout=1)
    with pytest.raises(pytest.fail.Exception):
        socket.getaddrinfo("musicbrainz.org", 443)
    s = socket.socket()
    try:
        with pytest.raises(pytest.fail.Exception):
            s.connect(("127.0.0.1", 9))
    finally:
        s.close()


# -- fakes -------------------------------------------------------------------------------------

def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, "JPEG")
    return buf.getvalue()


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, "PNG")
    return buf.getvalue()


def _acoustid(score=0.95, rid="rec-1"):
    return {"status": "ok", "results": [{"id": "x", "score": score, "recordings": [{"id": rid}]}]}


def _credit(name, join="", credited=None):
    return {"name": credited or name, "joinphrase": join, "artist": {"id": name, "name": name}}


def _recording(credit=None, title="Song", releases=None):
    return {
        "id": "rec-1", "title": title,
        "artist-credit": [_credit("Artist")] if credit is None else credit,
        "releases": ([{"id": "rel-1", "date": "2019-05-01", "release-group": {"id": "rg-1"}}]
                     if releases is None else releases),
    }


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FakeRaw:
    def __init__(self, body: bytes, piece: int, clock: FakeClock | None, per_read: float,
                 at_end: float):
        self._buf = io.BytesIO(body)
        self.piece = piece
        self.clock = clock
        self.per_read = per_read
        self.at_end = at_end
        self.bytes_read = 0
        self.reads = 0

    def read1(self, amt):
        self.reads += 1
        chunk = self._buf.read(min(amt, self.piece))
        self.bytes_read += len(chunk)
        if self.clock is not None:
            self.clock.now += self.per_read if chunk else self.at_end
        return chunk


class FakeResponse:
    def __init__(self, body=b"", status=200, piece=1 << 30, clock=None, per_read=0.0,
                 at_end=0.0):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.status_code = status
        self.raw = FakeRaw(body, piece, clock, per_read, at_end)
        self.closed = False

    def close(self):
        self.closed = True


class FakeNet:
    """Stands in for `lookup._send`: answers by service, records every request."""

    def __init__(self):
        self.answers = {"acoustid": _acoustid(), "musicbrainz": _recording(),
                        "coverartarchive": FakeResponse(status=404)}
        self.requests = []
        self.responses = []

    def send(self, method, url, *, timeout, allow_redirects, data=None):
        self.requests.append({"method": method, "url": url, "timeout": timeout,
                              "allow_redirects": allow_redirects, "data": data})
        service = next(s for s in self.answers if s in url)
        answer = self.answers[service]
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            answer = answer()
        response = answer if isinstance(answer, FakeResponse) else FakeResponse(answer)
        self.responses.append(response)
        return response

    def urls(self):
        return [r["url"] for r in self.requests]


class Fingerprints:
    def __init__(self):
        self.error = None
        self.calls = []

    def __call__(self, path, *args, **kwargs):
        self.calls.append(path)
        if self.error is not None:
            raise self.error
        return 30.4, b"AQAAfingerprint"


@pytest.fixture
def fingerprints(monkeypatch):
    fp = Fingerprints()
    monkeypatch.setattr(acoustid, "fingerprint_file", fp)
    return fp


@pytest.fixture
def net(monkeypatch, fingerprints):
    fake = FakeNet()
    monkeypatch.setattr(lookup, "_send", fake.send)
    return fake


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(lookup, "_clock", c)
    return c


@pytest.fixture
def track(make_mp3):
    return make_mp3(seconds=1, name="Some - Track.mp3")


# -- the brief's four --------------------------------------------------------------------------

def test_returns_none_when_offline(track, net):
    net.answers["acoustid"] = requests.ConnectionError("no network")
    assert identify(track, key=KEY) is None
    assert len(net.requests) == 1


def test_returns_none_below_confidence(track, net):
    net.answers["acoustid"] = _acoustid(score=0.6)
    assert identify(track, key=KEY) is None
    assert len(net.requests) == 1


def test_returns_metadata_at_high_confidence(track, net):
    net.answers["acoustid"] = _acoustid(score=0.95)
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)


@pytest.mark.parametrize("where", ["fingerprint", "acoustid", "musicbrainz"])
def test_never_raises(track, net, fingerprints, where):
    if where == "fingerprint":
        fingerprints.error = RuntimeError("boom")
    else:
        net.answers[where] = RuntimeError("boom")
    assert identify(track, key=KEY) is None


# -- every failure is None -----------------------------------------------------------------------

def test_exactly_the_minimum_score_passes(track, net):
    net.answers["acoustid"] = _acoustid(score=0.85)
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)


def test_just_below_the_minimum_score_fails(track, net):
    net.answers["acoustid"] = _acoustid(score=0.8499)
    assert identify(track, key=KEY) is None


@pytest.mark.parametrize("key", [None, "", "   "])
def test_no_key_means_no_fingerprint_and_no_network(track, net, fingerprints, key):
    assert identify(track, key=key) is None
    assert fingerprints.calls == [] and net.requests == []


def test_missing_fingerprint_tool_gives_none(track, net, fingerprints):
    fingerprints.error = acoustid.NoBackendError("fpcalc not found")
    assert identify(track, key=KEY) is None
    assert net.requests == []


def test_undecodable_file_gives_none(track, net, fingerprints):
    fingerprints.error = acoustid.FingerprintGenerationError("audio could not be decoded")
    assert identify(track, key=KEY) is None
    assert net.requests == []


@pytest.mark.parametrize("error", [requests.Timeout("slow"), requests.ConnectionError("dns")])
def test_network_errors_give_none(track, net, error):
    net.answers["musicbrainz"] = error
    assert identify(track, key=KEY) is None


@pytest.mark.parametrize("service", ["acoustid", "musicbrainz"])
@pytest.mark.parametrize("status", [301, 404, 500, 503])
def test_non_200_answers_give_none(track, net, service, status):
    net.answers[service] = FakeResponse(b"{}", status=status)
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
def test_malformed_acoustid_answer_gives_none(track, net, response):
    net.answers["acoustid"] = response
    assert identify(track, key=KEY) is None


@pytest.mark.parametrize("body", [b"<html>not json</html>", b"\xff\xfe", b""])
def test_acoustid_answer_that_is_not_json_gives_none(track, net, body):
    net.answers["acoustid"] = FakeResponse(body)
    assert identify(track, key=KEY) is None


@pytest.mark.parametrize("recording", [None, [], "junk", {}, {"title": "Song"}])
def test_malformed_musicbrainz_answer_gives_none(track, net, recording):
    net.answers["musicbrainz"] = recording
    assert identify(track, key=KEY) is None


def test_no_artist_gives_none(track, net):
    net.answers["musicbrainz"] = _recording(credit=[])
    assert identify(track, key=KEY) is None


def test_blank_title_gives_none(track, net):
    net.answers["musicbrainz"] = _recording(title="  ")
    assert identify(track, key=KEY) is None


@pytest.mark.parametrize("service", ["acoustid", "musicbrainz"])
def test_json_answer_over_1_mb_gives_none_and_is_not_read_to_the_end(track, net, service):
    response = FakeResponse(b" " * (3 * MAX_JSON_BYTES), piece=lookup.READ_CHUNK)
    net.answers[service] = response
    assert identify(track, key=KEY) is None
    assert response.raw.bytes_read <= MAX_JSON_BYTES + lookup.READ_CHUNK
    assert response.closed


def test_failure_logs_one_line_with_the_reason(track, net, caplog):
    net.answers["acoustid"] = _acoustid(score=0.6)
    with caplog.at_level("DEBUG", logger="trackprep.lookup"):
        identify(track, key=KEY)
    records = [r for r in caplog.records if r.name == "trackprep.lookup"]
    assert len(records) == 1
    assert records[0].levelname in ("DEBUG", "INFO")
    assert "0.6" in records[0].getMessage() and track.name in records[0].getMessage()


# -- what is asked -------------------------------------------------------------------------------

def test_acoustid_request(track, net):
    identify(track, key=KEY)
    first = net.requests[0]
    assert first["method"] == "POST"
    assert first["url"] == "https://api.acoustid.org/v2/lookup"
    assert first["data"] == {"client": KEY, "duration": "30", "fingerprint": "AQAAfingerprint",
                             "meta": "recordingids", "format": "json"}
    assert first["allow_redirects"] is False


def test_musicbrainz_request_is_for_the_best_scoring_recording(track, net):
    net.answers["acoustid"] = {"status": "ok", "results": [
        {"score": 0.90, "recordings": [{"id": "rec-a"}]},
        {"score": 0.97, "recordings": [{"id": "rec-b"}, {"id": "rec-c"}]},
        {"score": 0.88, "recordings": [{"id": "rec-d"}]},
    ]}
    assert identify(track, key=KEY) is not None
    second = net.requests[1]
    assert second["method"] == "GET"
    assert second["url"] == ("https://musicbrainz.org/ws/2/recording/rec-b"
                             "?inc=artists+releases+release-groups&fmt=json")
    assert second["allow_redirects"] is False


def test_one_request_per_service_and_only_the_cover_follows_redirects(track, net):
    net.answers["coverartarchive"] = FakeResponse(_jpeg())
    identify(track, key=KEY)
    assert net.urls() == [
        "https://api.acoustid.org/v2/lookup",
        "https://musicbrainz.org/ws/2/recording/rec-1?inc=artists+releases+release-groups&fmt=json",
        "https://coverartarchive.org/release-group/rg-1/front-500",
    ]
    assert [r["allow_redirects"] for r in net.requests] == [False, False, True]
    assert all(r.closed for r in net.responses)


def test_send_streams_with_the_user_agent_and_timeout(monkeypatch):
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return "response"

    monkeypatch.setattr(requests, "request", fake_request)
    assert lookup._send("GET", "https://example.org/x", timeout=2.5,
                        allow_redirects=False) == "response"
    [(method, url, kwargs)] = calls
    assert (method, url) == ("GET", "https://example.org/x")
    assert kwargs["timeout"] == (2.5, 2.5)
    assert kwargs["stream"] is True
    assert kwargs["allow_redirects"] is False
    agent = kwargs["headers"]["User-Agent"]
    assert agent.startswith(f"trackprep/{lookup.APP_VERSION} ")
    assert "https://github.com/jasonrobertfox/dj-track-prep" in agent


def test_read_some_returns_at_most_one_chunk_from_a_real_urllib3_response():
    raw = HTTPResponse(body=io.BytesIO(b"x" * (3 * lookup.READ_CHUNK)), preload_content=False)

    class Wrapped:
        pass

    response = Wrapped()
    response.raw = raw
    sizes = []
    while chunk := lookup._read_some(response):
        sizes.append(len(chunk))
    assert sum(sizes) == 3 * lookup.READ_CHUNK
    assert max(sizes) <= lookup.READ_CHUNK


# -- artist, title and year ----------------------------------------------------------------------

def test_artists_joined_by_their_join_phrases(track, net):
    net.answers["musicbrainz"] = _recording(credit=[
        _credit("Alpha", " feat. "), _credit("Beta", " & "), _credit("Gamma")])
    assert identify(track, key=KEY).artist == "Alpha feat. Beta & Gamma"


def test_artists_without_join_phrases_joined_with_comma(track, net):
    net.answers["musicbrainz"] = _recording(credit=[
        _credit("Alpha"), {"artist": {"name": "Beta"}}])
    assert identify(track, key=KEY).artist == "Alpha, Beta"


def test_credited_name_wins_over_artist_name(track, net):
    net.answers["musicbrainz"] = _recording(credit=[_credit("Real Name", credited="Stage Name")])
    assert identify(track, key=KEY).artist == "Stage Name"


def test_year_is_from_the_earliest_release(track, net):
    net.answers["musicbrainz"] = _recording(releases=[
        {"id": "rel-late", "date": "2021-02-03", "release-group": {"id": "rg-late"}},
        {"id": "rel-undated", "release-group": {"id": "rg-x"}},
        {"id": "rel-early", "date": "2017-11", "release-group": {"id": "rg-early"}},
        {"id": "rel-junk", "date": "soon", "release-group": {"id": "rg-y"}},
    ])
    assert identify(track, key=KEY).year == "2017"


def test_year_is_none_without_dated_releases(track, net):
    net.answers["musicbrainz"] = _recording(releases=[
        {"id": "rel-1", "release-group": {"id": "rg-1"}}, {"id": "rel-2", "date": ""}])
    assert identify(track, key=KEY) == Metadata("Artist", "Song", None, None)


# -- cover art -----------------------------------------------------------------------------------

def test_jpeg_cover_is_returned(track, net):
    net.answers["coverartarchive"] = FakeResponse(_jpeg())
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", _jpeg())


def test_png_cover_is_returned(track, net):
    net.answers["coverartarchive"] = FakeResponse(_png())
    assert identify(track, key=KEY).artwork == _png()


def test_cover_is_the_earliest_releases_group(track, net):
    net.answers["coverartarchive"] = FakeResponse(_jpeg())
    net.answers["musicbrainz"] = _recording(releases=[
        {"id": "rel-late", "date": "2021", "release-group": {"id": "rg-late"}},
        {"id": "rel-early", "date": "2017-11", "release-group": {"id": "rg-early"}},
    ])
    identify(track, key=KEY)
    assert net.urls()[-1] == "https://coverartarchive.org/release-group/rg-early/front-500"


def test_cover_that_is_not_jpeg_or_png_is_dropped(track, net):
    net.answers["coverartarchive"] = FakeResponse(b"GIF89a" + b"\x00" * 64)
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)


def test_cover_larger_than_5_mb_is_dropped_and_not_read_to_the_end(track, net):
    response = FakeResponse(_jpeg() + b"\x00" * (3 * MAX_ART_BYTES), piece=lookup.READ_CHUNK)
    net.answers["coverartarchive"] = response
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)
    assert response.raw.bytes_read <= MAX_ART_BYTES + lookup.READ_CHUNK


def test_cover_of_exactly_5_mb_is_kept(track, net):
    jpeg = _jpeg()
    body = jpeg + b"\x00" * (MAX_ART_BYTES - len(jpeg))
    net.answers["coverartarchive"] = FakeResponse(body, piece=lookup.READ_CHUNK)
    assert identify(track, key=KEY).artwork == body


@pytest.mark.parametrize("answer", [
    FakeResponse(status=404), FakeResponse(status=503), requests.Timeout("slow"),
    requests.ConnectionError("reset"), RuntimeError("boom"),
])
def test_cover_failure_keeps_the_rest(track, net, answer):
    net.answers["coverartarchive"] = answer
    assert identify(track, key=KEY) == Metadata("Artist", "Song", "2019", None)
    assert len(net.requests) == 3  # no retry


@pytest.mark.parametrize("releases", [[], [{"id": "rel-1", "date": "2019"}]])
def test_no_release_group_means_no_cover_request(track, net, releases):
    net.answers["musicbrainz"] = _recording(releases=releases)
    meta = identify(track, key=KEY)
    assert meta is not None and meta.artwork is None
    assert len(net.requests) == 2


# -- the timeout bounds the whole network part -------------------------------------------------

def test_each_request_gets_only_the_time_left(track, net, clock):
    # Every answer takes one (fake) second to arrive in full.
    net.answers["acoustid"] = lambda: FakeResponse(_acoustid(), clock=clock, at_end=1.0)
    net.answers["musicbrainz"] = lambda: FakeResponse(_recording(), clock=clock, at_end=1.0)
    net.answers["coverartarchive"] = lambda: FakeResponse(_jpeg(), clock=clock, at_end=1.0)
    assert identify(track, timeout=3.5, key=KEY).artwork == _jpeg()
    assert [r["timeout"] for r in net.requests] == [3.5, 2.5, 1.5]


def test_trickling_answer_is_cut_off_at_the_deadline(track, net, clock):
    # One byte per read, each read takes half a (fake) second.
    response = FakeResponse(_acoustid(), piece=1, clock=clock, per_read=0.5)
    net.answers["acoustid"] = response
    assert identify(track, timeout=1.0, key=KEY) is None
    assert clock.now <= 1.0 + 0.5  # stopped at the first read past the deadline
    assert response.raw.reads <= 3
    assert len(net.requests) == 1


def test_no_request_is_started_once_the_deadline_has_passed(track, net, clock):
    # AcoustID's answer finishes arriving just as the deadline passes.
    net.answers["acoustid"] = lambda: FakeResponse(_acoustid(), clock=clock, at_end=2.0)
    assert identify(track, timeout=2.0, key=KEY) is None
    assert net.urls() == ["https://api.acoustid.org/v2/lookup"]


def test_cover_not_asked_for_once_the_deadline_has_passed(track, net, clock):
    net.answers["musicbrainz"] = lambda: FakeResponse(_recording(), clock=clock, at_end=5.0)
    assert identify(track, timeout=5.0, key=KEY) == Metadata("Artist", "Song", "2019", None)
    assert len(net.requests) == 2


def test_network_part_that_never_returns_gives_none_within_the_timeout(track, net):
    release = threading.Event()

    def hang():
        release.wait(10)
        return FakeResponse(_acoustid())

    net.answers["acoustid"] = hang
    try:
        started = time.monotonic()
        assert identify(track, timeout=0.2, key=KEY) is None
        assert time.monotonic() - started < 1.0
    finally:
        release.set()
        for worker in threading.enumerate():
            if worker.name == lookup.WORKER_NAME:
                worker.join(5)
    assert not any(t.name == lookup.WORKER_NAME for t in threading.enumerate())


def test_worker_is_a_daemon(track, net):
    seen = []

    def watch():
        seen.append(threading.current_thread())
        return FakeResponse(_acoustid(score=0.1))

    net.answers["acoustid"] = watch
    identify(track, key=KEY)
    [worker] = seen
    assert worker.daemon and worker.name == lookup.WORKER_NAME


# -- the factory ---------------------------------------------------------------------------------

def test_factory_gives_nothing_when_lookup_is_disabled():
    assert make_identify(Settings(lookup_enabled=False, acoustid_key=KEY)) is None


@pytest.mark.parametrize("key", [None, "", "  "])
def test_factory_gives_nothing_without_a_key(key):
    assert make_identify(Settings(acoustid_key=key)) is None


def test_factory_binds_the_key(track, net):
    found = make_identify(Settings(acoustid_key=KEY))
    assert found(track) == Metadata("Artist", "Song", "2019", None)
    assert net.requests[0]["data"]["client"] == KEY
