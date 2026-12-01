"""Reaching the review page from the phone over Tailscale (R110)."""
import json
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from trackprep import tailnet
from trackprep.moods import MoodModel
from trackprep.tailnet import TailnetName, read_names
from trackprep.web.app import create_app


def _status(dns):
    return lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps({"Self": {"DNSName": dns}}))


def test_the_names_come_from_the_tailscale_app(monkeypatch):
    monkeypatch.setattr(tailnet, "_cli", lambda: "tailscale")
    assert read_names(_status("Desktop.tail1234.ts.net.")) == {"desktop.tail1234.ts.net", "desktop"}
    assert read_names(_status("")) == set()  # not signed in
    assert read_names(lambda *a, **k: SimpleNamespace(returncode=1, stdout="")) == set()
    assert read_names(lambda *a, **k: SimpleNamespace(returncode=0, stdout="not json")) == set()

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("tailscale", 5)
    assert read_names(boom) == set()
    monkeypatch.setattr(tailnet, "_cli", lambda: None)
    assert read_names(_status("desktop.tail1234.ts.net.")) == set()  # not installed


def test_only_this_computers_own_name_is_accepted():
    name = TailnetName(read=lambda: {"desktop.tail1234.ts.net", "desktop"}, clock=lambda: 0.0)
    assert name.matches("desktop.tail1234.ts.net") and name.matches("DESKTOP") and name.matches("desktop.")
    for other in ("laptop.tail1234.ts.net", "evil.ts.net", "desktop.evil.example", "", "::1"):
        assert not name.matches(other)


def test_tailscale_signed_in_after_the_page_started_is_noticed_within_a_minute():
    now = [0.0]
    answers = iter([set(), {"desktop.tail1234.ts.net", "desktop"}])
    asked = []

    def read():
        asked.append(now[0])
        return next(answers)
    name = TailnetName(read=read, clock=lambda: now[0])
    assert not name.matches("desktop")
    now[0] = 30.0
    assert not name.matches("desktop") and asked == [0.0]  # not asked again so soon
    now[0] = 61.0
    assert name.matches("desktop") and asked == [0.0, 61.0]


@pytest.fixture
def client(settings, store):
    name = TailnetName(read=lambda: {"desktop.tail1234.ts.net", "desktop"})
    with TestClient(create_app(settings, store, MoodModel(), tailnet_name=name),
                    base_url="http://localhost") as c:
        yield c


def test_the_page_answers_at_its_tailscale_name_and_address(client):
    for host in ("desktop.tail1234.ts.net:8765", "desktop:8765", "100.101.102.103:8765"):
        assert client.get("/", headers={"Host": host}).status_code == 200
    for host in ("laptop.tail1234.ts.net:8765", "evil.ts.net:8765", "evil.example:8765"):
        assert client.get("/", headers={"Host": host}).status_code == 403


def test_a_change_from_another_site_is_still_refused_over_tailscale(client):
    host = {"Host": "desktop.tail1234.ts.net:8765"}
    r = client.post("/vocabulary", json={"word": "x"}, headers={**host, "Origin": "http://evil.example"})
    assert r.status_code == 403
    r = client.post("/vocabulary", json={"word": "fine"},
                    headers={**host, "Origin": "http://desktop.tail1234.ts.net:8765"})
    assert r.status_code == 200
