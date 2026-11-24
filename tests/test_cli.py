import importlib.util
import logging
import shutil
from pathlib import Path

import pytest

from trackprep import cli
from trackprep import watcher as watcher_module
from trackprep.models import TrackName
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

def test_rewrite_cues_restores_all_eight(settings, processed_track, capsys):
    track_id, path = processed_track
    cues = read_cues(path)
    assert len(cues) == 8
    write_cues(path, cues[:4], replace=True)  # strip cues 5-8
    assert len(read_cues(path)) == 4

    assert cli.main(["rewrite-cues", str(path), "--yes"]) == 0
    assert read_cues(path) == cues
    out = capsys.readouterr().out
    assert path.name in out and "8 cues" in out
    _no_em_dash(out)


def test_rewrite_cues_without_yes_only_says_what_it_would_do(settings, processed_track, capsys):
    track_id, path = processed_track
    cues = read_cues(path)
    write_cues(path, cues[:4], replace=True)
    before = path.read_bytes()

    assert cli.main(["rewrite-cues", str(path)]) != 0
    assert path.read_bytes() == before
    out = capsys.readouterr().out
    assert path.name in out and "8 cues" in out
    assert "--yes" in out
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
    assert "8 cues" in out and "5 cues" in out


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
    real_write = cli.serato.write_cues
    seen = []

    def failing_write(p, c, replace=False):
        seen.append((Path(p).name, replace))
        if Path(p) == bad:
            raise ValueError("Serato Markers2 holds entries that cannot be rewritten safely")
        return real_write(p, c, replace=replace)

    monkeypatch.setattr(cli.serato, "write_cues", failing_write)
    assert cli.main(["rewrite-cues", "--all", "--yes"]) != 0
    assert read_cues(path) == cues  # the good file was still done
    assert all(replace for _, replace in seen)
    out = capsys.readouterr().out
    assert "Bad - One.mp3" in out and "cannot be rewritten safely" in out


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
    assert "models" in text and "Traceback" not in text
    assert f.exists()  # nothing was touched
    _no_em_dash(text)


# --- run ---------------------------------------------------------------------------------

def test_run_watches_inbox_and_files_tracks(settings, make_mp3, fake_build, monkeypatch, capsys):
    settings.ensure_folders()
    src = make_mp3(seconds=60, name="a - b.mp3")
    shutil.move(src, settings.inbox / src.name)
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt  # Ctrl+C after the second poll

    monkeypatch.setattr(watcher_module.time, "sleep", fake_sleep)
    assert cli.main(["run"]) == 0
    assert (settings.set_bucket / "A - B.mp3").exists()
    assert len(fake_build) == 1
    out = capsys.readouterr().out
    assert "A - B.mp3" in out
    _no_em_dash(out)


def test_run_creates_the_folders(settings, fake_build, monkeypatch):
    def stop(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(watcher_module.time, "sleep", stop)
    assert cli.main(["run"]) == 0
    assert settings.inbox.is_dir() and settings.needs_attention.is_dir()


# --- logging -----------------------------------------------------------------------------

def test_main_configures_logging(settings, fake_build, monkeypatch):
    def stop(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(watcher_module.time, "sleep", stop)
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

    monkeypatch.setattr(cli, "_models_installed", lambda: True)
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
