import logging
import os

import pytest

from trackprep import watcher as watcher_module
from trackprep.watcher import Watcher


def _touch(path, size=10, mtime=None):
    path.write_bytes(b"x" * size)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


# --- readiness (Review Focus: a file still being copied is not processed half-written) ---

def test_file_is_ready_only_after_two_polls_at_the_same_size(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x" * 10)
    w.poll_once()
    assert seen == []
    f.write_bytes(b"x" * 20)
    w.poll_once()
    assert seen == []
    w.poll_once()
    assert seen == [f]


def test_file_that_keeps_growing_is_never_ready(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = tmp_path / "a.mp3"
    for size in range(1, 6):
        f.write_bytes(b"x" * size)
        w.poll_once()
    assert seen == []


def test_same_size_but_rewritten_is_not_ready_yet(tmp_path):
    """A copier that sets the final size first and then fills it in changes the mtime."""
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = _touch(tmp_path / "a.mp3", 10, mtime=1_000_000)
    w.poll_once()
    _touch(f, 10, mtime=1_000_050)
    w.poll_once()
    assert seen == []
    w.poll_once()
    assert seen == [f]


def test_zero_byte_file_is_never_ready(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    (tmp_path / "a.mp3").write_bytes(b"")
    for _ in range(4):
        w.poll_once()
    assert seen == []


def test_poll_once_returns_what_it_handed_over(tmp_path):
    w = Watcher(tmp_path, lambda p: None)
    f = _touch(tmp_path / "a.mp3")
    assert w.poll_once() == []
    assert w.poll_once() == [f]
    assert w.poll_once() == []


def test_file_that_changes_between_poll_and_hand_over_waits(tmp_path):
    """Files are handed over one at a time; one that changed while an earlier one was
    being processed goes back to waiting for two stable polls."""
    a = _touch(tmp_path / "a.mp3", mtime=1_000_000)
    b = _touch(tmp_path / "b.mp3", mtime=1_000_100)
    seen = []

    def on_ready(path):
        seen.append(path)
        if path == a:
            _touch(b, 30, mtime=1_000_200)  # b is still being written while a is processed

    w = Watcher(tmp_path, on_ready)
    w.poll_once()
    assert w.poll_once() == [a]
    assert w.poll_once() == []
    assert w.poll_once() == [b]
    assert seen == [a, b]


# --- hand over once ------------------------------------------------------------------

def test_ready_file_is_reported_once(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = _touch(tmp_path / "a.mp3")
    for _ in range(5):
        w.poll_once()
    assert seen == [f]


def test_file_left_in_inbox_unchanged_is_not_handed_over_again(tmp_path):
    """The pipeline could not move it (another program holds it): no busy re-attempts."""
    seen = []
    w = Watcher(tmp_path, seen.append)  # on_ready leaves the file where it is
    f = _touch(tmp_path / "a.mp3", 10, mtime=1_000_000)
    for _ in range(6):
        w.poll_once()
    assert seen == [f]


def test_file_left_in_inbox_is_handed_over_again_once_it_changes(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = _touch(tmp_path / "a.mp3", 10, mtime=1_000_000)
    w.poll_once()
    w.poll_once()
    assert seen == [f]
    _touch(f, 10, mtime=1_000_500)  # same size, new modification time
    w.poll_once()
    assert seen == [f]  # changed, so it must be stable again first
    w.poll_once()
    assert seen == [f, f]
    _touch(f, 25, mtime=1_000_500)  # new size
    w.poll_once()
    w.poll_once()
    w.poll_once()
    assert seen == [f, f, f]


def test_file_removed_and_dropped_again_is_handed_over_again(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = _touch(tmp_path / "a.mp3", 10, mtime=1_000_000)
    w.poll_once()
    w.poll_once()
    f.unlink()
    w.poll_once()
    _touch(f, 10, mtime=1_000_000)
    w.poll_once()
    w.poll_once()
    assert seen == [f, f]


# --- which files ---------------------------------------------------------------------

def test_hidden_and_temp_files_are_ignored(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    for name in (".a.mp3", "a.mp3.part", "a.crdownload", "a.mp3.tmp", "a.mp3.download",
                 "desktop.ini", "Thumbs.db", "THUMBS.DB", "b.mp3.PART"):
        _touch(tmp_path / name)
    for _ in range(3):
        w.poll_once()
    assert seen == []


def test_subfolders_are_ignored(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    sub = tmp_path / "album"
    sub.mkdir()
    _touch(sub / "a.mp3")
    for _ in range(3):
        w.poll_once()
    assert seen == []


def test_mp3_extension_is_case_insensitive(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = _touch(tmp_path / "LOUD.MP3")
    w.poll_once()
    w.poll_once()
    assert seen == [f]


def test_other_files_are_handed_over_so_they_reach_needs_attention(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    wav = _touch(tmp_path / "a.wav")
    w.poll_once()
    w.poll_once()
    assert seen == [wav]


def test_files_are_handed_over_oldest_first(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    new = _touch(tmp_path / "a.mp3", mtime=1_000_300)
    old = _touch(tmp_path / "b.mp3", mtime=1_000_100)
    mid = _touch(tmp_path / "c.mp3", mtime=1_000_200)
    w.poll_once()
    w.poll_once()
    assert seen == [old, mid, new]


# --- survives anything ----------------------------------------------------------------

def test_exception_from_on_ready_is_logged_and_the_watcher_carries_on(tmp_path, caplog):
    a = _touch(tmp_path / "a.mp3", mtime=1_000_000)
    b = _touch(tmp_path / "b.mp3", mtime=1_000_100)
    seen = []

    def on_ready(path):
        seen.append(path)
        if path == a:
            raise OSError("cannot create folders")

    w = Watcher(tmp_path, on_ready)
    w.poll_once()
    with caplog.at_level(logging.ERROR, logger="trackprep"):
        handed = w.poll_once()
    assert seen == [a, b] and handed == [a, b]
    assert "a.mp3" in caplog.text and "cannot create folders" in caplog.text
    assert any(r.exc_info for r in caplog.records)  # the traceback is in the log
    c = _touch(tmp_path / "c.mp3", mtime=1_000_200)
    w.poll_once()
    w.poll_once()
    assert seen == [a, b, c]  # and later polls still work
    assert a.exists()  # the failed file is not re-attempted while unchanged
    assert seen.count(a) == 1


def test_missing_inbox_is_logged_not_raised(tmp_path, caplog):
    w = Watcher(tmp_path / "nope", lambda p: None)
    with caplog.at_level(logging.WARNING, logger="trackprep"):
        assert w.poll_once() == []
        assert w.poll_once() == []
    assert caplog.text.count("Inbox") == 1  # logged once, not every poll


def test_file_that_vanishes_during_a_poll_is_skipped(tmp_path, monkeypatch):
    f = _touch(tmp_path / "a.mp3")
    w = Watcher(tmp_path, lambda p: None)
    real_stat = os.stat

    def flaky_stat(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(f):
            raise FileNotFoundError(path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(watcher_module.os, "stat", flaky_stat)
    assert w.poll_once() == []
    assert w.poll_once() == []


# --- run_forever ---------------------------------------------------------------------

def test_run_forever_polls_sleeps_and_stops_on_ctrl_c(tmp_path, monkeypatch):
    seen = []
    f = _touch(tmp_path / "a.mp3")
    w = Watcher(tmp_path, seen.append, interval=7.5)
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(watcher_module.time, "sleep", fake_sleep)
    w.run_forever()  # returns instead of raising
    assert sleeps == [7.5, 7.5, 7.5]
    assert seen == [f]


def test_run_forever_keeps_going_when_a_poll_fails(tmp_path, monkeypatch):
    w = Watcher(tmp_path, lambda p: None)
    calls = []

    def bad_poll():
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(w, "poll_once", bad_poll)
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(watcher_module.time, "sleep", fake_sleep)
    w.run_forever()
    assert len(calls) == 2


def test_run_forever_stops_when_the_stop_event_is_set(tmp_path):
    import threading

    seen = []
    f = _touch(tmp_path / "a.mp3")
    stop = threading.Event()
    polls = []
    w = Watcher(tmp_path, seen.append, interval=0.01)
    real_poll = w.poll_once

    def counting_poll():
        polls.append(1)
        handed = real_poll()
        if len(polls) == 3:
            stop.set()
        return handed

    w.poll_once = counting_poll
    t = threading.Thread(target=w.run_forever, args=(stop,))
    t.start()
    t.join(timeout=5)
    assert not t.is_alive()
    assert len(polls) == 3
    assert seen == [f]


def test_run_forever_with_a_stop_event_wakes_at_once_when_it_is_set(tmp_path):
    import threading
    import time

    stop = threading.Event()
    w = Watcher(tmp_path, lambda p: None, interval=60)
    polled = threading.Event()
    real_poll = w.poll_once

    def poll():
        polled.set()
        return real_poll()

    w.poll_once = poll
    t = threading.Thread(target=w.run_forever, args=(stop,))
    t.start()
    assert polled.wait(timeout=5)  # now waiting out its 60 s interval
    started = time.monotonic()
    stop.set()
    t.join(timeout=5)
    assert not t.is_alive()
    assert time.monotonic() - started < 2


# --- outages do not erase the hand-over record -------------------------------------------

def test_failed_listing_does_not_forget_a_handed_over_file(tmp_path, monkeypatch):
    seen = []
    w = Watcher(tmp_path, seen.append)  # on_ready leaves the file in Inbox
    f = _touch(tmp_path / "a.mp3", 10, mtime=1_000_000)
    w.poll_once()
    w.poll_once()
    assert seen == [f]
    real_listdir = os.listdir

    def drive_gone(path):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(watcher_module.os, "listdir", drive_gone)
    assert w.poll_once() == []
    monkeypatch.setattr(watcher_module.os, "listdir", real_listdir)
    w.poll_once()
    w.poll_once()
    assert seen == [f]


def test_locked_file_stat_does_not_forget_a_handed_over_file(tmp_path, monkeypatch):
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = _touch(tmp_path / "a.mp3", 10, mtime=1_000_000)
    w.poll_once()
    w.poll_once()
    assert seen == [f]
    real_stat = os.stat

    def locked(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(f):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(watcher_module.os, "stat", locked)
    assert w.poll_once() == []
    monkeypatch.setattr(watcher_module.os, "stat", real_stat)
    w.poll_once()
    w.poll_once()
    assert seen == [f]


def test_deleted_file_that_reappears_with_a_new_size_is_handed_over_again(tmp_path):
    seen = []
    w = Watcher(tmp_path, seen.append)
    f = _touch(tmp_path / "a.mp3", 10, mtime=1_000_000)
    w.poll_once()
    w.poll_once()
    f.unlink()
    w.poll_once()
    _touch(f, 40, mtime=1_000_000)
    w.poll_once()
    assert seen == [f]
    w.poll_once()
    assert seen == [f, f]
