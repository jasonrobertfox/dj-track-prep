import importlib.util
import logging
import shutil
import threading
import time
from pathlib import Path

import pytest

from trackprep import cli
from trackprep.models import Cue, TrackName
from trackprep.serato import read_cues, write_cues
from trackprep.store import Store


@pytest.fixture(autouse=True)
def use_test_settings(settings, monkeypatch):
    """Point the command line at the test folders, and drop its log handler afterwards."""
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    yield
    logger = logging.getLogger("trackprep")
    for handler in list(logger.handlers):
        if getattr(handler, "_trackprep_log_file", False):
            logger.removeHandler(handler)
            handler.close()


@pytest.fixture
def fake_build(monkeypatch, make_pipeline):
    """Replace the real model loading with the pipeline on fakes; records each call."""
    calls = []

    def _build(settings, store):
        calls.append((settings, store))
        return make_pipeline()

    monkeypatch.setattr(cli, "build_pipeline", _build)
    return calls


def _no_em_dash(text):
    assert "\u2014" not in text


# --- rewrite-cues ----------------------------------------------------------------------

def test_rewrite_cues_restores_every_hot_cue(settings, processed_track, capsys):
    track_id, path = processed_track
    cues = read_cues(path)
    assert [c.pad for c in cues] == [1, 2, 3, 4, 5, 6, 7, 8]  # the start marker is not in the file
    write_cues(path, cues[:4], replace=True)  # strip the cues after pad 4
    assert len(read_cues(path)) == 4

    assert cli.main(["rewrite-cues", str(path), "--yes"]) == 0
    assert read_cues(path) == cues
    out = capsys.readouterr().out
    assert path.name in out and "filled pads 5, 6, 7 and 8" in out
    _no_em_dash(out)


def test_rewrite_cues_repick_chooses_again_and_replaces(settings, processed_track, store,
                                                        monkeypatch, capsys):
    from trackprep.models import Cue
    track_id, path = processed_track
    before, record = read_cues(path), store.get_cues(track_id)
    fresh = [Cue(0, 0.0, "Start", "#CCCCCC"), Cue(1, 64.0, "Chorus", "#CC00CC")]  # in its name's color
    monkeypatch.setattr(cli, "pick_cues", lambda analysis: fresh)
    monkeypatch.setattr(cli, "checked_cues", lambda path, analysis, embedder: fresh)
    monkeypatch.setattr(cli, "_mood_parts", lambda store: (object(), None))

    assert cli.main(["rewrite-cues", str(path), "--repick", "--replace"]) == 1  # no --yes
    assert read_cues(path) == before and store.get_cues(track_id) == record

    assert cli.main(["rewrite-cues", str(path), "--repick", "--replace", "--yes"]) == 0
    # The file gets the hot cue; the start marker is kept in the record only (R106).
    assert read_cues(path) == fresh[1:] and store.get_cues(track_id) == fresh


def test_rewrite_cues_repick_flags_the_unsure_cues_and_clears_the_flag_later(
        settings, processed_track, store, monkeypatch):
    from trackprep.flags import UNSURE_CUES_START
    from trackprep.models import Cue
    track_id, path = processed_track
    picks = [[Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 64.0, "Chorus?", "#CC0000")],
             [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 64.0, "Chorus", "#CC0000")]]
    monkeypatch.setattr(cli, "checked_cues", lambda path, analysis, embedder: picks.pop(0))
    monkeypatch.setattr(cli, "_mood_parts", lambda store: (object(), None))

    assert cli.main(["rewrite-cues", str(path), "--repick", "--replace", "--yes"]) == 0
    flagged = [f for f in store.get_track(track_id)["flags"] if f.startswith(UNSURE_CUES_START)]
    assert len(flagged) == 1 and flagged[0].endswith(": Chorus.")

    assert cli.main(["rewrite-cues", str(path), "--repick", "--replace", "--yes"]) == 0
    assert not any(f.startswith(UNSURE_CUES_START) for f in store.get_track(track_id)["flags"])


def test_rewrite_cues_repick_measures_bar_levels_for_a_track_that_has_none(
        settings, processed_track, store, monkeypatch):
    import json
    track_id, path = processed_track
    before = store.get_track(track_id)["analysis"]
    assert before.bar_levels and len(before.bar_levels) == len(before.downbeats)
    with store._db:  # as a track analysed before bar levels were kept
        data = json.loads(store._db.execute(
            "SELECT analysis FROM tracks WHERE id = ?", (track_id,)).fetchone()["analysis"])
        del data["bar_levels"]
        store._db.execute("UPDATE tracks SET analysis = ? WHERE id = ?",
                          (json.dumps(data), track_id))
    assert store.get_track(track_id)["analysis"].bar_levels is None
    monkeypatch.setattr(cli, "_mood_parts", lambda store: (object(), None))

    assert cli.main(["rewrite-cues", str(path), "--repick", "--replace", "--yes"]) == 0
    after = store.get_track(track_id)["analysis"].bar_levels
    assert after is not None and len(after) == len(before.downbeats)


def test_rewrite_cues_repick_writes_nothing_without_replace(settings, processed_track, store,
                                                            monkeypatch, capsys):
    """Filling empty pads with newly chosen cues would leave the file and the record apart."""
    track_id, path = processed_track
    before, record = path.read_bytes(), store.get_cues(track_id)
    assert cli.main(["rewrite-cues", str(path), "--repick", "--yes"]) == 1
    assert path.read_bytes() == before and store.get_cues(track_id) == record
    assert "--replace" in capsys.readouterr().out


def test_rewrite_cues_puts_the_start_marker_back_too(settings, processed_track, store, capsys):
    """The file lost the tool's start tag but still has every hot cue."""
    from mutagen.id3 import ID3
    from trackprep.tags import read_start
    track_id, path = processed_track
    tags = ID3(path)
    tags.delall("TXXX:TRACKPREP_START")
    tags.save(path)
    hot = read_cues(path)
    assert cli.main(["rewrite-cues", str(path)]) == 1  # the dry run names it
    assert "would save the start marker" in capsys.readouterr().out and read_start(path) is None
    assert cli.main(["rewrite-cues", str(path), "--yes"]) == 0
    assert "saved the start marker" in capsys.readouterr().out
    assert read_start(path) == store.get_cues(track_id)[0].seconds and read_cues(path) == hot
    assert cli.main(["rewrite-cues", str(path), "--yes"]) == 0
    assert "already complete" in capsys.readouterr().out


def test_rewrite_cues_without_yes_only_says_what_it_would_do(settings, processed_track, capsys):
    track_id, path = processed_track
    cues = read_cues(path)
    write_cues(path, cues[:4], replace=True)
    before = path.read_bytes()

    assert cli.main(["rewrite-cues", str(path)]) != 0
    assert path.read_bytes() == before
    out = capsys.readouterr().out
    assert path.name in out and "would fill pads 5, 6, 7 and 8" in out
    assert "--yes" in out and "--replace" not in out
    _no_em_dash(out)


def test_rewrite_cues_all_covers_every_track(settings, store, processed_track, sample_analysis,
                                            capsys):
    track_id, path = processed_track
    cues = read_cues(path)
    other = path.with_name("C - D.mp3")
    shutil.copyfile(path, other)
    write_cues(other, [], replace=True)
    write_cues(path, cues[:2], replace=True)
    other_id = store.add_track("other-hash", other, TrackName("C", "D", None), sample_analysis)
    store.save_cues(other_id, cues[:5])

    assert cli.main(["rewrite-cues", "--all", "--yes"]) == 0
    assert read_cues(path) == cues
    assert read_cues(other) == cues[:5]
    out = capsys.readouterr().out
    assert "filled pads 3, 4, 5, 6, 7 and 8" in out and "filled pads 1, 2, 3, 4 and 5" in out


def test_rewrite_cues_for_one_file_leaves_the_others_alone(settings, store, processed_track,
                                                           sample_analysis):
    track_id, path = processed_track
    cues = read_cues(path)
    other = path.with_name("C - D.mp3")
    shutil.copyfile(path, other)
    write_cues(other, cues[:1], replace=True)
    other_id = store.add_track("other-hash", other, TrackName("C", "D", None), sample_analysis)
    store.save_cues(other_id, cues)

    write_cues(path, cues[:3], replace=True)
    assert cli.main(["rewrite-cues", str(path), "--yes"]) == 0
    assert read_cues(path) == cues
    assert read_cues(other) == cues[:1]


def test_rewrite_cues_skips_a_track_with_no_saved_cues(settings, store, processed_track, capsys):
    track_id, path = processed_track
    store.save_cues(track_id, [])
    before = path.read_bytes()
    assert cli.main(["rewrite-cues", str(path), "--yes"]) == 0
    assert path.read_bytes() == before
    out = capsys.readouterr().out
    assert path.name in out and "no saved cues" in out


def test_rewrite_cues_reports_a_missing_file_and_carries_on(settings, store, processed_track,
                                                            sample_analysis, capsys):
    track_id, path = processed_track
    cues = read_cues(path)
    write_cues(path, cues[:4], replace=True)
    gone = path.with_name("Gone - Away.mp3")
    gone_id = store.add_track("gone-hash", gone, TrackName("Gone", "Away", None), sample_analysis)
    store.save_cues(gone_id, cues)

    assert cli.main(["rewrite-cues", "--all", "--yes"]) == 0
    assert read_cues(path) == cues
    out = capsys.readouterr().out
    assert "Gone - Away.mp3" in out and "no longer exists" in out


def test_rewrite_cues_reports_a_write_failure_and_carries_on(settings, store, processed_track,
                                                             sample_analysis, monkeypatch, capsys):
    track_id, path = processed_track
    cues = read_cues(path)
    bad = path.with_name("Bad - One.mp3")
    shutil.copyfile(path, bad)
    bad_id = store.add_track("bad-hash", bad, TrackName("Bad", "One", None), sample_analysis)
    store.save_cues(bad_id, cues)
    write_cues(path, cues[:4], replace=True)
    write_cues(bad, cues[:4], replace=True)
    real_fill = cli.serato.fill_empty_pads

    def failing_fill(p, c):
        if Path(p) == bad:
            raise ValueError("Serato Markers2 holds entries that cannot be rewritten safely")
        return real_fill(p, c)

    monkeypatch.setattr(cli.serato, "fill_empty_pads", failing_fill)
    monkeypatch.setattr(cli.serato, "write_cues", lambda *a, **k: pytest.fail("replaced cues"))
    assert cli.main(["rewrite-cues", "--all", "--yes"]) != 0
    assert read_cues(path) == cues  # the good file was still done
    out = capsys.readouterr().out
    assert "Bad - One.mp3" in out and "cannot be rewritten safely" in out


def test_rewrite_cues_replace_reports_a_write_failure_and_carries_on(
        settings, store, processed_track, sample_analysis, monkeypatch, capsys):
    track_id, path = processed_track
    cues = read_cues(path)
    bad = path.with_name("Bad - One.mp3")
    shutil.copyfile(path, bad)
    bad_id = store.add_track("bad-hash", bad, TrackName("Bad", "One", None), sample_analysis)
    store.save_cues(bad_id, cues)
    write_cues(path, cues[:4], replace=True)
    real_write = cli.serato.write_cues
    seen = []

    def failing_write(p, c, replace=False):
        seen.append(replace)
        if Path(p) == bad:
            raise ValueError("Serato Markers2 holds entries that cannot be rewritten safely")
        return real_write(p, c, replace=replace)

    monkeypatch.setattr(cli.serato, "write_cues", failing_write)
    assert cli.main(["rewrite-cues", "--all", "--replace", "--yes"]) != 0
    assert read_cues(path) == cues
    assert seen and all(seen)
    out = capsys.readouterr().out
    assert "Bad - One.mp3" in out and "cannot be rewritten safely" in out


# --- rewrite-cues: only empty pads unless --replace ---------------------------------------

def _hand_set_cue_on_pad_2(path):
    """The owner moved pad 2 by hand in Serato; the pads after 4 were lost."""
    saved = read_cues(path)
    mine = Cue(2, 42.0, "My drop", "#0000CC")
    write_cues(path, [saved[0], mine, saved[2], saved[3]], replace=True)
    return saved, mine


def test_rewrite_cues_keeps_a_hand_set_cue_and_fills_the_rest(settings, processed_track,
                                                               capsys):
    track_id, path = processed_track
    saved, mine = _hand_set_cue_on_pad_2(path)
    write_cues(path, [mine], replace=True)  # only the hand-set cue is left
    assert cli.main(["rewrite-cues", "--all", "--yes"]) == 0
    assert read_cues(path) == [saved[0], mine, *saved[2:]]
    out = capsys.readouterr().out
    assert "filled pads 1, 3, 4, 5, 6, 7 and 8" in out
    _no_em_dash(out)


def test_rewrite_cues_replace_puts_back_every_saved_hot_cue(settings, processed_track, capsys):
    track_id, path = processed_track
    saved, mine = _hand_set_cue_on_pad_2(path)
    assert cli.main(["rewrite-cues", "--all", "--replace", "--yes"]) == 0
    assert read_cues(path) == saved
    out = capsys.readouterr().out
    assert "wrote 8 cues" in out


def test_rewrite_cues_dry_run_names_the_pads_it_would_fill(settings, processed_track, capsys):
    track_id, path = processed_track
    _hand_set_cue_on_pad_2(path)
    before = path.read_bytes()
    assert cli.main(["rewrite-cues", "--all"]) != 0
    assert path.read_bytes() == before
    out = capsys.readouterr().out
    assert f"{path.name}: would fill pads 5, 6, 7 and 8" in out
    assert "Nothing changed" in out and "--yes" in out


def test_rewrite_cues_replace_dry_run_names_the_cues_that_would_be_lost(settings,
                                                                       processed_track, capsys):
    track_id, path = processed_track
    _hand_set_cue_on_pad_2(path)
    before = path.read_bytes()
    assert cli.main(["rewrite-cues", "--all", "--replace"]) != 0
    assert path.read_bytes() == before
    out = capsys.readouterr().out
    assert "would replace its cues with the 8 cues trackprep saved" in out
    assert "cues now on pads 1, 2, 3 and 4 would be lost" in out
    assert "--replace --yes" in out
    _no_em_dash(out)


def test_rewrite_cues_on_a_complete_file_says_so_and_does_not_write(settings, processed_track,
                                                                   monkeypatch, capsys):
    track_id, path = processed_track
    before = path.read_bytes()
    monkeypatch.setattr(cli.serato, "write_cues", lambda *a, **k: pytest.fail("wrote cues"))
    assert cli.main(["rewrite-cues", "--all", "--yes"]) == 0
    assert path.read_bytes() == before
    out = capsys.readouterr().out
    assert f"{path.name}: already complete" in out


def test_rewrite_cues_skips_cues_only_in_the_older_marker_frame(settings, processed_track,
                                                                monkeypatch, capsys):
    track_id, path = processed_track
    monkeypatch.setattr(cli.serato, "empty_pads", _old_markers_only)
    monkeypatch.setattr(cli.serato, "fill_empty_pads", _old_markers_only)
    before = path.read_bytes()
    assert cli.main(["rewrite-cues", "--all", "--yes"]) == 0
    assert path.read_bytes() == before
    out = capsys.readouterr().out
    assert path.name in out and "older" in out and "skipped" in out
    _no_em_dash(out)


def _old_markers_only(path, saved):
    raise cli.serato.OldMarkersOnly(f"{Path(path).name}: its cues are only in Serato's older cue block")


def test_rewrite_cues_for_a_file_not_in_the_store(settings, processed_track, tmp_path, capsys):
    stranger = tmp_path / "stranger.mp3"
    stranger.write_bytes(b"x")
    assert cli.main(["rewrite-cues", str(stranger), "--yes"]) != 0
    assert "stranger.mp3" in capsys.readouterr().out


def test_rewrite_cues_needs_a_file_or_all(capsys):
    assert cli.main(["rewrite-cues"]) != 0  # returns, does not raise SystemExit
    assert cli.main(["rewrite-cues", "--all", "x.mp3"]) != 0


def test_rewrite_cues_closes_the_store(settings, processed_track, monkeypatch):
    closed = []
    real_close = Store.close

    def spy(self):
        closed.append(self)
        real_close(self)

    monkeypatch.setattr(Store, "close", spy)
    track_id, path = processed_track
    cli.main(["rewrite-cues", str(path), "--yes"])
    assert len(closed) == 1


# --- process -----------------------------------------------------------------------------

def test_process_runs_the_pipeline_on_an_inbox_file(settings, make_mp3, fake_build, capsys):
    settings.ensure_folders()
    src = make_mp3(seconds=60, name="a - b.mp3")
    f = Path(shutil.move(src, settings.inbox / src.name))
    assert cli.main(["process", str(f)]) == 0
    assert (settings.set_bucket / "A - B.mp3").exists()
    assert not f.exists()
    out = capsys.readouterr().out
    assert "A - B.mp3" in out
    _no_em_dash(out)


def test_process_reports_a_parked_file(settings, fake_build, capsys):
    settings.ensure_folders()
    f = settings.inbox / "notes.wav"
    f.write_bytes(b"RIFF")
    assert cli.main(["process", str(f)]) != 0
    assert (settings.needs_attention / "notes.wav").exists()
    out = capsys.readouterr().out
    assert "Needs attention" in out and "Not an mp3 file" in out


def test_process_refuses_a_file_outside_inbox(settings, make_mp3, fake_build, capsys):
    settings.ensure_folders()
    elsewhere = make_mp3(seconds=5, name="a - b.mp3")
    before = elsewhere.read_bytes()
    assert cli.main(["process", str(elsewhere)]) != 0
    assert elsewhere.read_bytes() == before
    assert fake_build == []
    out = capsys.readouterr().out
    assert "Inbox" in out and len(out.strip().splitlines()) == 1
    _no_em_dash(out)


def test_process_a_file_that_does_not_exist(settings, fake_build, capsys):
    settings.ensure_folders()
    assert cli.main(["process", str(settings.inbox / "nope.mp3")]) != 0
    assert fake_build == []
    assert "nope.mp3" in capsys.readouterr().out


needs_no_models = pytest.mark.skipif(
    importlib.util.find_spec("torch") is not None
    and importlib.util.find_spec("transformers") is not None,
    reason="the models extra is installed here",
)


@needs_no_models
@pytest.mark.parametrize("command", ["process", "run"])
def test_missing_models_extra_is_one_plain_sentence(settings, command, capsys):
    settings.ensure_folders()
    f = settings.inbox / "a.mp3"
    f.write_bytes(b"x" * 10)
    argv = ["process", str(f)] if command == "process" else ["run"]
    assert cli.main(argv) != 0
    captured = capsys.readouterr()
    text = (captured.out + captured.err).strip()
    assert len(text.splitlines()) == 1
    assert "scripts/install_wsl.sh again" in text and "Traceback" not in text
    assert "pip install" not in text
    assert f.exists()  # nothing was touched
    _no_em_dash(text)


@pytest.mark.parametrize("command", ["process", "run"])
def test_a_mood_model_that_breaks_on_import_is_one_plain_sentence(settings, command, capsys,
                                                                  monkeypatch):
    import builtins

    real_import = builtins.__import__

    def broken(name, *args, **kwargs):
        if name in ("torch", "transformers"):
            raise ValueError("numpy.dtype size changed, may indicate binary incompatibility")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", broken)
    settings.ensure_folders()
    f = settings.inbox / "a.mp3"
    f.write_bytes(b"x" * 10)
    argv = ["process", str(f)] if command == "process" else ["run"]
    assert cli.main(argv) != 0
    captured = capsys.readouterr()
    text = (captured.out + captured.err).strip()
    assert len(text.splitlines()) == 1
    assert "binary incompatibility" in text  # the real cause
    assert "scripts/install_wsl.sh again" in text and "Traceback" not in text
    assert f.exists()
    _no_em_dash(text)


# --- run ---------------------------------------------------------------------------------

class FakeServer:
    """Stands in for the web server: records the app, then returns as Ctrl+C would.

    `until` is a condition to wait for (in the main thread, as the real server runs) before
    returning; `raises` is an exception to raise instead of returning.
    """

    def __init__(self):
        self.apps = []
        self.until = None
        self.raises = None

    def __call__(self, app):
        self.apps.append(app)
        if self.until is not None:
            deadline = time.monotonic() + 30
            while not self.until() and time.monotonic() < deadline:
                time.sleep(0.01)
        if self.raises is not None:
            raise self.raises


@pytest.fixture
def fake_server(monkeypatch):
    server = FakeServer()
    monkeypatch.setattr(cli, "_run_web_server", server)
    monkeypatch.setattr(cli, "WATCH_INTERVAL", 0.01)
    return server


@pytest.fixture
def built(monkeypatch, make_pipeline):
    """Like fake_build, but keeps the pipelines it built."""
    pipelines = []

    def _build(settings, store):
        pipelines.append(make_pipeline())
        pipelines[-1].store = store
        return pipelines[-1]

    monkeypatch.setattr(cli, "build_pipeline", _build)
    return pipelines


def _watcher_threads():
    return [t for t in threading.enumerate() if t.name == cli.WATCHER_THREAD]


def test_run_watches_inbox_and_files_tracks(settings, make_mp3, fake_build, fake_server, capsys):
    settings.ensure_folders()
    src = make_mp3(seconds=60, name="a - b.mp3")
    shutil.move(src, settings.inbox / src.name)
    fake_server.until = lambda: not (settings.inbox / src.name).exists()
    assert cli.main(["run"]) == 0
    assert (settings.set_bucket / "A - B.mp3").exists()
    assert len(fake_build) == 1
    assert _watcher_threads() == []
    out = capsys.readouterr().out
    assert "A - B.mp3" in out  # the watcher finished its report before run returned
    _no_em_dash(out)


def test_run_prints_where_the_review_page_is(settings, fake_build, fake_server, capsys):
    assert cli.main(["run"]) == 0
    out = capsys.readouterr().out
    assert "8765" in out
    assert "Stopped." in out
    _no_em_dash(out)


def test_run_wires_the_same_mood_model_into_the_pipeline_and_the_web_app(settings, built,
                                                                           fake_server):
    assert cli.main(["run"]) == 0
    [pipeline] = built
    [app] = fake_server.apps
    assert app.state.mood_model is pipeline.mood_model


def test_the_web_app_has_its_own_store(settings, built, fake_server):
    assert cli.main(["run"]) == 0
    [pipeline] = built
    [app] = fake_server.apps
    assert isinstance(app.state.store, Store)
    assert app.state.store is not pipeline.store


def test_ctrl_c_stops_the_watcher_and_the_server(settings, fake_build, fake_server, capsys):
    fake_server.until = lambda: bool(_watcher_threads())
    fake_server.raises = KeyboardInterrupt()
    assert cli.main(["run"]) == 0
    assert _watcher_threads() == []
    assert "Stopped." in capsys.readouterr().out


def test_run_creates_the_folders(settings, fake_build, fake_server):
    assert cli.main(["run"]) == 0
    assert settings.inbox.is_dir() and settings.needs_attention.is_dir()


def test_port_in_use_is_one_plain_sentence(settings, fake_build, monkeypatch, capsys):
    import socket

    taken = socket.socket()
    taken.bind(("0.0.0.0", 0))
    taken.listen()
    port = taken.getsockname()[1]
    try:
        monkeypatch.setattr(cli, "WEB_PORT", port)
        monkeypatch.setattr(cli, "WATCH_INTERVAL", 0.01)
        assert cli.main(["run"]) == 1
    finally:
        taken.close()
    out = capsys.readouterr().out
    assert f"Could not start the review page on port {port}" in out
    assert "Traceback" not in out
    assert _watcher_threads() == []
    _no_em_dash(out)


def test_web_server_listens_on_port_8765_on_every_interface(monkeypatch):
    configs = []

    class Server:
        def __init__(self, config):
            configs.append(config)

        def run(self):
            pass

    monkeypatch.setattr(cli.uvicorn, "Server", Server)
    app = object()
    cli._run_web_server(app)
    [config] = configs
    assert (config.app, config.host, config.port) == (app, "0.0.0.0", 8765)


# --- logging -----------------------------------------------------------------------------

def test_main_configures_logging(settings, fake_build, fake_server):
    cli.main(["run"])
    handlers = [h for h in logging.getLogger("trackprep").handlers
                if getattr(h, "_trackprep_log_file", False)]
    assert [h.baseFilename for h in handlers] == [str(settings.db_path.parent / "trackprep.log")]


def test_no_command_prints_help_and_fails(capsys):
    assert cli.main([]) != 0


# --- building the pipeline ----------------------------------------------------------------

@pytest.fixture
def fake_models(monkeypatch, fake_structure, fake_embedder):
    """Let build_pipeline run without torch, transformers or a cached model."""
    from trackprep import moods

    monkeypatch.setattr(cli, "_models_problem", lambda: None)
    monkeypatch.setattr(moods, "ClapEmbedder", lambda: fake_embedder, raising=False)
    monkeypatch.setattr(cli, "get_structure_model", lambda settings: fake_structure)


def test_build_pipeline_wires_in_the_lookup_when_there_is_a_key(settings, store, fake_models):
    settings.acoustid_key = "abc123"
    pipeline = cli.build_pipeline(settings, store)
    from trackprep import lookup

    assert pipeline.identify.func is lookup.identify
    assert pipeline.identify.keywords == {"key": "abc123"}


@pytest.mark.parametrize("enabled, key", [(True, None), (False, "abc123")])
def test_build_pipeline_has_no_lookup_without_key_or_when_disabled(settings, store, fake_models,
                                                                    enabled, key):
    settings.lookup_enabled = enabled
    settings.acoustid_key = key
    assert cli.build_pipeline(settings, store).identify is None


def test_build_pipeline_fits_the_mood_model_from_confirmed_tracks(settings, store, fake_models,
                                                                   sample_analysis):
    import numpy as np

    rng = np.random.default_rng(1)
    for i in range(20):
        tid = store.add_track(f"h{i}", settings.root / f"{i}.mp3", TrackName("A", str(i), None),
                              sample_analysis)
        store.save_embedding(tid, rng.standard_normal(8).astype(np.float32))
        store.set_tags(tid, {"chill"} if i % 2 else set(), 5, True)
    assert cli.build_pipeline(settings, store).mood_model.learned_words() == {"chill"}


def test_ctrl_c_while_a_track_is_processing_finishes_it_first(settings, make_mp3, built,
                                                             fake_server, capsys):
    settings.ensure_folders()
    src = make_mp3(seconds=60, name="a - b.mp3")
    started = threading.Event()

    def slow_process(path, real=None):
        started.set()
        time.sleep(0.3)
        return real(path)

    def until():
        if built and not hasattr(built[0], "_slowed"):
            real = built[0].process
            built[0].process = lambda path: slow_process(path, real)
            built[0]._slowed = True
            shutil.move(src, settings.inbox / src.name)
        return started.is_set()

    fake_server.until = until
    assert cli.main(["run"]) == 0
    out = capsys.readouterr().out
    assert "Finishing the track being processed..." in out
    assert (settings.set_bucket / "A - B.mp3").exists()
    assert out.index("Finishing") < out.index("Stopped.")


def test_a_plain_stop_does_not_say_it_is_finishing_a_track(settings, fake_build, fake_server,
                                                           capsys):
    assert cli.main(["run"]) == 0
    assert "Finishing" not in capsys.readouterr().out


def test_a_new_database_takes_its_prompts_from_the_config(settings):
    settings.mood_prompts = {"chill": "very relaxed"}
    assert cli.main(["rewrite-cues", "--all", "--yes"]) == 0  # opens (and makes) the database
    with Store(settings.db_path) as store:
        assert store.prompts() == {"chill": "very relaxed"}


# --- offline at prep time ----------------------------------------------------------------

def _offline_vars_after_import(**preset):
    import json
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items()
           if k not in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")}
    env.update(preset)
    out = subprocess.run(
        [sys.executable, "-c",
         "import json, os, trackprep.cli; "
         "print(json.dumps([os.environ.get('HF_HUB_OFFLINE'), "
         "os.environ.get('TRANSFORMERS_OFFLINE')]))"],
        env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_importing_the_command_turns_hugging_face_offline():
    assert _offline_vars_after_import() == ["1", "1"]


def test_an_offline_setting_already_made_is_kept():
    assert _offline_vars_after_import(HF_HUB_OFFLINE="0") == ["0", "1"]
    assert _offline_vars_after_import(TRANSFORMERS_OFFLINE="0") == ["1", "0"]


# --- unzip -------------------------------------------------------------------------

def test_unzip_opens_every_zip_in_the_intake_folder(settings, capsys):
    import zipfile
    settings.ensure_folders()
    for name, song in (("one.zip", "a.mp3"), ("two.zip", "b.mp3")):
        with zipfile.ZipFile(settings.inbox / name, "w") as z:
            z.writestr(song, b"audio")
    assert cli.main(["unzip"]) == 0
    assert sorted(p.name for p in settings.inbox.iterdir()) == ["a.mp3", "b.mp3"]
    out = capsys.readouterr().out
    assert "one.zip: unpacked 1 files" in out and "two.zip: unpacked 1 files" in out


def test_unzip_leaves_a_bad_zip_alone_and_says_why(settings, capsys):
    settings.ensure_folders()
    (settings.inbox / "broken.zip").write_bytes(b"not a zip")
    assert cli.main(["unzip"]) == 1
    assert (settings.inbox / "broken.zip").read_bytes() == b"not a zip"
    assert "broken.zip: left alone -- Could not open this zip file." in capsys.readouterr().out


def test_unzip_with_nothing_to_do(settings, capsys):
    settings.ensure_folders()
    assert cli.main(["unzip"]) == 0
    assert "No zip files" in capsys.readouterr().out


def test_a_name_the_console_cannot_show_does_not_stop_the_tool(monkeypatch):
    import io
    import sys
    narrow = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", narrow)
    cli._print_anything()
    print("THEN・❥・ Sweet Dreams", flush=True)  # would raise UnicodeEncodeError
    assert narrow.buffer.getvalue().startswith(b"THEN???")
