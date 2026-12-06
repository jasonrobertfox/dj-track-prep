import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import mutagen.id3
import pytest
from mutagen.id3 import ID3

from trackprep import pipeline as pipeline_module
from trackprep.models import Cue, Metadata
from trackprep.serato import has_cues, read_cues, write_cues


def _to_inbox(settings, path):
    return Path(shutil.move(path, settings.inbox / path.name))


def _sidecar(settings, name):
    return (settings.needs_attention / f"{name}.txt").read_text(encoding="utf-8").strip()


@pytest.fixture
def log_file(settings):
    pipeline_module.configure_logging(settings)
    return settings.db_path.parent / "trackprep.log"


def _log_text(settings):
    return (settings.db_path.parent / "trackprep.log").read_text(encoding="utf-8")


@pytest.fixture
def work_root(tmp_path, monkeypatch):
    """Point the system temp directory at an empty folder, to see what the pipeline leaves."""
    root = tmp_path / "systemp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


# --- the happy path --------------------------------------------------------------

def test_happy_path(pipeline, settings, store, make_mp3):
    src = make_mp3(seconds=240, name="artist - song (official video).mp3")
    shutil.move(src, settings.inbox)
    r = pipeline.process(settings.inbox / src.name)
    assert r.ok and r.final_path == settings.set_bucket / "Artist - Song.mp3"
    assert r.reason is None and r.track_id is not None
    assert (settings.originals / "artist - song (official video).mp3").exists()
    assert not (settings.inbox / src.name).exists()
    assert has_cues(r.final_path)
    tags = mutagen.id3.ID3(r.final_path)
    assert tags["COMM::eng"].text[0].startswith("E")
    assert tags["TCON"].text[0] == "chill"
    assert tags["TPE1"].text[0] == "Artist" and tags["TIT2"].text[0] == "Song - 11B"  # key at the end (R117)


def test_store_gets_the_whole_record(pipeline, settings, store, make_mp3):
    src = make_mp3(seconds=60, name="a - b.mp3")
    r = pipeline.process(_to_inbox(settings, src))
    track = store.get_track(r.track_id)
    assert track["path"] == r.final_path
    assert (track["name"].artist, track["name"].title) == ("A", "B")
    assert track["analysis"].bpm == 120.0
    saved = store.get_cues(r.track_id)
    assert (saved[0].pad, saved[0].name) == (0, "Start")  # the start marker: on no pad
    from trackprep.tags import read_start
    assert read_start(r.final_path) == round(saved[0].seconds, 3)  # and kept in the file's own tag
    assert [c.pad for c in saved[1:]] == [c.pad for c in read_cues(r.final_path)]
    assert store.get_embedding(r.track_id).shape[0] > 0
    words, energy, confirmed = store.get_tags(r.track_id)
    assert words == {"chill"} and confirmed is False
    assert energy == track["analysis"].energy
    assert store.get_art_source(r.track_id) == "generated"


def test_mood_words_are_written_in_vocabulary_order(pipeline, settings, fake_embedder, make_mp3):
    fake_embedder.audio_vec = fake_embedder.mix({"fresh": 1.0, "chill": 1.0})
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert ID3(r.final_path)["TCON"].text[0] == "chill, fresh"


def test_renamed_word_is_still_first_guessed_in_the_pipeline(pipeline, settings, store,
                                                              fake_embedder, make_mp3):
    store.rename_word("chill", "mellow")  # audio sits on the old "chill" prompt
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert r.ok, r.reason
    assert ID3(r.final_path)["TCON"].text[0] == "mellow"
    assert store.get_tags(r.track_id)[0] == {"mellow"}


def test_prompts_come_from_the_store_not_the_settings(pipeline, settings, store,
                                                      fake_embedder, make_mp3):
    settings.mood_prompts = {}  # read only when the database is first made
    store.remove_word("fresh")
    fake_embedder.audio_vec = fake_embedder.mix({"fresh": 1.0, "chill": 1.0})
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert ID3(r.final_path)["TCON"].text[0] == "chill"


def test_the_scale_rule_follows_a_rename_in_the_pipeline(pipeline, settings, store,
                                                         fake_embedder, make_mp3):
    store.rename_word("filthy", "nasty")
    # Both ends of the scale clear the threshold on their own here.
    fake_embedder.audio_vec = fake_embedder.vec_between("dirty", "filthy", lean=0.52)
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert ID3(r.final_path)["TCON"].text[0] == "nasty"


def test_no_beat_found_still_writes_tags(pipeline, settings, fake_structure, make_mp3):
    fake_structure.bpm, fake_structure.beats, fake_structure.downbeats = 0.0, [], []
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert r.ok
    tags = ID3(r.final_path)
    assert "TBPM" not in tags  # no tempo found: no bpm written rather than "0"
    assert tags["COMM::eng"].text[0].startswith("E")


def test_temp_copy_is_removed_after_success(pipeline, settings, make_mp3, work_root):
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert r.ok and list(work_root.iterdir()) == []


# --- cover art ---------------------------------------------------------------------

def test_every_processed_track_has_a_cover(pipeline, settings, store, make_mp3):
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    pictures = ID3(r.final_path).getall("APIC")
    assert len(pictures) == 1 and pictures[0].data.startswith(b"\xff\xd8")
    assert store.get_art_source(r.track_id) == "generated"


def test_a_generated_cover_is_recorded_by_its_hash(pipeline, settings, store, make_mp3):
    import hashlib

    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    [picture] = ID3(r.final_path).getall("APIC")
    assert store.get_track(r.track_id)["cover_hash"] == hashlib.sha256(picture.data).hexdigest()


def test_art_already_in_the_file_is_untouched(pipeline, settings, store, make_mp3_with_art):
    src = make_mp3_with_art(name="a - b.mp3")
    before = [p.data for p in ID3(src).getall("APIC")]
    r = pipeline.process(_to_inbox(settings, src))
    assert [p.data for p in ID3(r.final_path).getall("APIC")] == before
    assert store.get_art_source(r.track_id) == "file"
    assert store.get_track(r.track_id)["cover_hash"] is None


# --- lookup --------------------------------------------------------------------------

def test_lookup_result_wins_and_brings_its_art(make_pipeline, settings, store, make_mp3):
    art = b"\xff\xd8\xff\xe0 lookup cover"
    seen = []

    def identify(path):
        seen.append(path)
        return Metadata(artist="Real Artist", title="Real Title", year="1999", artwork=art)

    r = make_pipeline(identify).process(_to_inbox(settings, make_mp3(name="wrong - name.mp3")))
    assert r.final_path.name == "Real Artist - Real Title.mp3"
    assert len(seen) == 1 and seen[0] != settings.inbox / "wrong - name.mp3"
    tags = ID3(r.final_path)
    assert tags.getall("APIC")[0].data == art and str(tags["TDRC"].text[0]) == "1999"
    assert store.get_art_source(r.track_id) == "lookup"
    assert store.get_track(r.track_id)["cover_hash"] is None


def test_tags_win_over_filename_when_lookup_finds_nothing(make_pipeline, settings, make_mp3):
    src = make_mp3(name="wrong - name.mp3")
    tags = ID3(src)
    tags.add(mutagen.id3.TPE1(encoding=3, text=["Tag Artist"]))
    tags.add(mutagen.id3.TIT2(encoding=3, text=["Tag Title"]))
    tags.save(src)
    r = make_pipeline(lambda path: None).process(_to_inbox(settings, src))
    assert r.ok and r.final_path.name == "Tag Artist - Tag Title.mp3"


def test_lookup_failure_does_not_fail_the_track(make_pipeline, settings, make_mp3):
    def identify(path):
        raise ConnectionError("no network")

    r = make_pipeline(identify).process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert r.ok and r.final_path.name == "A - B.mp3"


def test_lookup_is_not_called_when_disabled(make_pipeline, settings, make_mp3):
    settings.lookup_enabled = False
    calls = []
    r = make_pipeline(calls.append).process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert r.ok and calls == []


# --- cues ------------------------------------------------------------------------------

def test_hand_set_cues_survive(pipeline, settings, store, make_mp3):
    src = make_mp3(name="a - b.mp3")
    mine = [Cue(3, 12.5, "My cue", "#123456")]
    assert write_cues(src, mine)
    r = pipeline.process(_to_inbox(settings, src))
    assert r.ok
    assert read_cues(r.final_path) == mine
    assert len(store.get_cues(r.track_id)) > 1  # the picked cues are still kept for later


def test_cue_data_we_cannot_rewrite_skips_cues_only(pipeline, settings, store, make_mp3,
                                                    monkeypatch, log_file):
    def refuse(*args, **kwargs):
        raise ValueError("Serato Markers2 holds entries that cannot be rewritten safely")

    monkeypatch.setattr(pipeline_module, "write_cues", refuse)
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert r.ok and not has_cues(r.final_path)
    assert store.get_cues(r.track_id)
    assert "cannot be rewritten safely" in _log_text(settings)


# --- Originals ---------------------------------------------------------------------------

def test_originals_copy_is_byte_identical(pipeline, settings, make_mp3):
    src = make_mp3(name="a - b.mp3")
    data = src.read_bytes()
    pipeline.process(_to_inbox(settings, src))
    assert (settings.originals / "a - b.mp3").read_bytes() == data


def test_originals_never_overwrites_a_different_file(pipeline, settings, make_mp3):
    (settings.originals / "a - b.mp3").write_bytes(b"someone else's file")
    src = make_mp3(name="a - b.mp3")
    data = src.read_bytes()
    assert pipeline.process(_to_inbox(settings, src)).ok
    assert (settings.originals / "a - b.mp3").read_bytes() == b"someone else's file"
    assert (settings.originals / "a - b (2).mp3").read_bytes() == data


# --- Needs attention -----------------------------------------------------------------------

def test_corrupt_file_goes_to_needs_attention(pipeline, settings):
    bad = settings.inbox / "broken.mp3"
    bad.write_bytes(b"not audio")
    r = pipeline.process(bad)
    assert not r.ok
    assert (settings.needs_attention / "broken.mp3").exists()
    assert (settings.needs_attention / "broken.mp3.txt").read_text().strip() == "Could not read this file as audio"
    assert r.reason == "Could not read this file as audio"
    assert not bad.exists()
    assert (settings.originals / "broken.mp3").read_bytes() == b"not audio"


def test_non_mp3_goes_to_needs_attention(pipeline, settings):
    wav = settings.inbox / "track.wav"
    wav.write_bytes(b"RIFF....WAVE")
    r = pipeline.process(wav)
    assert not r.ok and r.reason == "Not an mp3 file"
    assert (settings.needs_attention / "track.wav").read_bytes() == b"RIFF....WAVE"
    assert _sidecar(settings, "track.wav") == "Not an mp3 file"
    assert not wav.exists()


def test_same_audio_twice_is_not_processed_twice(pipeline, settings, store, make_mp3):
    src = make_mp3(name="a - b.mp3")
    data = src.read_bytes()
    first = pipeline.process(_to_inbox(settings, src))
    again = settings.inbox / "copy of a - b.mp3"
    again.write_bytes(data)
    r = pipeline.process(again)
    assert first.ok and not r.ok
    assert r.reason == "Already processed as A - B.mp3"
    assert _sidecar(settings, "copy of a - b.mp3") == "Already processed as A - B.mp3"
    assert (settings.needs_attention / "copy of a - b.mp3").read_bytes() == data
    assert [p.name for p in settings.set_bucket.iterdir()] == ["A - B.mp3"]
    assert len(store.recent_tracks()) == 1


def test_needs_attention_never_overwrites(pipeline, settings):
    (settings.needs_attention / "broken.mp3").write_bytes(b"older")
    bad = settings.inbox / "broken.mp3"
    bad.write_bytes(b"not audio")
    pipeline.process(bad)
    assert (settings.needs_attention / "broken.mp3").read_bytes() == b"older"
    assert (settings.needs_attention / "broken (2).mp3").read_bytes() == b"not audio"
    assert _sidecar(settings, "broken (2).mp3") == "Could not read this file as audio"


def test_locked_file_is_retried_then_parked(pipeline, settings, store, make_mp3, monkeypatch):
    attempts, sleeps = [], []

    def locked(folder, src, name):
        attempts.append(folder)
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(pipeline_module, "place_in", locked)
    # Only the pipeline's own sleeps: subprocess (ffmpeg, while leveling) sleeps too.
    monkeypatch.setattr(pipeline_module, "time", SimpleNamespace(sleep=sleeps.append))
    src = make_mp3(name="a - b.mp3")
    r = pipeline.process(_to_inbox(settings, src))
    assert attempts == [settings.set_bucket] * 3
    assert sleeps == [2, 2]
    assert not r.ok and r.reason == "File is in use by another program"
    assert _sidecar(settings, "a - b.mp3") == "File is in use by another program"
    assert (settings.originals / "a - b.mp3").exists()
    assert list(settings.set_bucket.iterdir()) == [] and list(settings.inbox.iterdir()) == []
    assert store.recent_tracks() == []


def test_lock_that_clears_on_a_retry_is_fine(pipeline, settings, make_mp3, monkeypatch):
    real = pipeline_module.place_in
    calls = []

    def locked_once(folder, src, name):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError(13, "busy")
        return real(folder, src, name)

    monkeypatch.setattr(pipeline_module, "place_in", locked_once)
    monkeypatch.setattr(pipeline_module, "time", SimpleNamespace(sleep=lambda s: None))
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert r.ok and len(calls) == 2 and r.final_path.exists()


def test_no_inbox_file_is_ever_lost(pipeline, settings, make_mp3, monkeypatch, work_root,
                                    log_file):
    def boom(path, structure):
        raise RuntimeError(f"model crashed on {path}")

    monkeypatch.setattr(pipeline_module, "analyze", boom)
    src = make_mp3(name="a - b.mp3")
    data = src.read_bytes()
    r = pipeline.process(_to_inbox(settings, src))
    assert not r.ok
    assert (settings.needs_attention / "a - b.mp3").read_bytes() == data
    assert (settings.originals / "a - b.mp3").read_bytes() == data
    assert list(settings.inbox.iterdir()) == []
    reason = _sidecar(settings, "a - b.mp3")
    assert reason == r.reason and reason.startswith("Could not process this file: ")
    assert "/" not in reason and "Traceback" not in reason
    log = _log_text(settings)
    assert "Traceback" in log and "model crashed" in log
    assert list(work_root.iterdir()) == []


def test_failure_after_filing_takes_the_file_back_out(pipeline, settings, store, make_mp3,
                                                     monkeypatch):
    def broken_store(*args, **kwargs):
        raise OSError("database is locked")

    monkeypatch.setattr(store, "add_track", broken_store)
    r = pipeline.process(_to_inbox(settings, make_mp3(name="a - b.mp3")))
    assert not r.ok and r.reason.startswith("Could not process this file: ")
    assert list(settings.set_bucket.iterdir()) == []
    assert (settings.needs_attention / "a - b.mp3").exists()


def test_late_store_failure_leaves_no_record_and_a_retry_works(pipeline, settings, store,
                                                               make_mp3, monkeypatch):
    src = make_mp3(name="a - b.mp3")
    data = src.read_bytes()

    def broken(*args, **kwargs):
        raise OSError("disk I/O error")

    monkeypatch.setattr(store, "set_art_source", broken)  # the last write, after add_track
    first = pipeline.process(_to_inbox(settings, src))
    assert not first.ok
    assert store.recent_tracks() == []
    assert list(settings.set_bucket.iterdir()) == []

    monkeypatch.undo()
    retry = settings.needs_attention / "a - b.mp3"
    again = pipeline.process(Path(shutil.move(retry, settings.inbox / retry.name)))
    assert again.ok and again.final_path == settings.set_bucket / "A - B.mp3"
    assert again.final_path.exists() and len(store.recent_tracks()) == 1
    assert store.get_art_source(again.track_id) == "generated"
    assert (settings.originals / "a - b.mp3").read_bytes() == data


def test_crate_failure_does_not_undo_the_track(pipeline, settings, store, make_mp3,
                                               monkeypatch, log_file):
    def broken_crate(path, settings):
        raise OSError("crate file is corrupt")

    monkeypatch.setattr(pipeline_module, "add_to_set_bucket_crate", broken_crate)
    inbox_file = _to_inbox(settings, make_mp3(name="a - b.mp3"))
    r = pipeline.process(inbox_file)
    assert r.ok and r.reason is None
    assert r.final_path == settings.set_bucket / "A - B.mp3" and r.final_path.exists()
    assert store.get_track(r.track_id)["path"] == r.final_path
    assert not inbox_file.exists()
    assert list(settings.needs_attention.iterdir()) == []
    log = _log_text(settings)
    assert "crate file is corrupt" in log and "Traceback" in log


# --- logging ---------------------------------------------------------------------------------

def test_pipeline_does_not_touch_logging_config(make_pipeline):
    import logging

    logger = logging.getLogger("trackprep")
    before = (list(logger.handlers), logger.level)
    make_pipeline()
    assert (list(logger.handlers), logger.level) == before


def test_configure_logging_twice_adds_one_handler(settings):
    import logging

    logger = logging.getLogger("trackprep")
    pipeline_module.configure_logging(settings)
    pipeline_module.configure_logging(settings)
    files = [h for h in logger.handlers if isinstance(h, logging.FileHandler)]
    assert len(files) == 1
    assert files[0].baseFilename == str(settings.db_path.parent / "trackprep.log")
    assert logger.getEffectiveLevel() <= logging.INFO


def test_inbox_file_that_will_not_delete_still_counts_as_processed(pipeline, settings, make_mp3,
                                                                    monkeypatch):
    inbox_file = _to_inbox(settings, make_mp3(name="a - b.mp3"))
    real_unlink = type(inbox_file).unlink

    def unlink(self, *args, **kwargs):
        if self == inbox_file:
            raise PermissionError(13, "busy")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(type(inbox_file), "unlink", unlink)
    r = pipeline.process(inbox_file)
    assert r.ok and r.final_path.exists() and inbox_file.exists()


def test_park_of_an_undeletable_inbox_file_leaves_no_stray_copy(pipeline, settings, monkeypatch):
    import os

    bad = settings.inbox / "broken.mp3"
    bad.write_bytes(b"not audio")
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if str(path) == str(bad):
            raise PermissionError(13, "held open by another program")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    for _ in range(2):
        r = pipeline.process(bad)
        assert not r.ok and r.reason == "Could not read this file as audio"
        assert list(settings.needs_attention.iterdir()) == []
        assert bad.read_bytes() == b"not audio"


# --- volume leveling -------------------------------------------------------------------------

def _loud(make_tone, name="a - b.mp3"):
    """A 30 s 1 kHz tone peaking at -3 dBFS: about -6 LUFS, five steps above -14."""
    return make_tone(-3.0, name, seconds=30)


def test_pipeline_levels_the_track_and_records_it(pipeline, settings, store, make_tone,
                                                  log_file):
    from trackprep.loudness import measure

    src = _loud(make_tone)
    data = src.read_bytes()
    r = pipeline.process(_to_inbox(settings, src))
    assert r.ok, r.reason
    original = settings.originals / "a - b.mp3"
    assert original.read_bytes() == data
    track = store.get_track(r.track_id)
    steps = track["gain_steps"]
    assert steps == -5
    assert track["measured_lufs"] == pytest.approx(-6.0, abs=1.0)
    assert ID3(r.final_path)["TXXX:TRACKPREP_GAIN_STEPS"].text == [str(steps)]
    moved = measure(r.final_path).lufs - measure(original).lufs
    assert moved == pytest.approx(steps * 1.5, abs=0.6)
    assert "a - b.mp3: leveled by -5 steps (-7.5 dB)" in _log_text(settings)


def test_energy_and_cues_are_the_same_with_and_without_leveling(
        make_pipeline, settings, store, make_tone, fake_structure, fake_embedder, tmp_path):
    from trackprep.config import Settings
    from trackprep.moods import MoodModel
    from trackprep.pipeline import Pipeline
    from trackprep.store import Store

    src = _loud(make_tone)
    plain_settings = Settings(root=tmp_path / "plain", db_path=tmp_path / "plain.db",
                              level_audio=False)
    plain_settings.ensure_folders()
    shutil.copyfile(src, plain_settings.inbox / src.name)
    leveled = make_pipeline().process(_to_inbox(settings, src))
    with Store(plain_settings.db_path) as plain_store:
        plain = Pipeline(plain_settings, plain_store, fake_structure, fake_embedder,
                         MoodModel()).process(plain_settings.inbox / src.name)
        assert leveled.ok and plain.ok
        assert store.get_track(leveled.track_id)["gain_steps"] != 0
        assert plain_store.get_track(plain.track_id)["gain_steps"] == 0
        assert (store.get_track(leveled.track_id)["analysis"]
                == plain_store.get_track(plain.track_id)["analysis"])
        assert store.get_cues(leveled.track_id) == plain_store.get_cues(plain.track_id)
    assert read_cues(leveled.final_path) == read_cues(plain.final_path)
    assert ID3(leveled.final_path)["COMM::eng"].text == ID3(plain.final_path)["COMM::eng"].text


def test_leveling_off_in_settings_leaves_audio_untouched(pipeline, settings, store, make_tone,
                                                        monkeypatch):
    from trackprep.framegain import global_gains

    settings.level_audio = False

    def must_not_run(*args, **kwargs):
        raise AssertionError("level() ran with leveling switched off")

    monkeypatch.setattr(pipeline_module, "level", must_not_run)
    src = _loud(make_tone)
    gains = global_gains(src)
    r = pipeline.process(_to_inbox(settings, src))
    assert r.ok, r.reason
    assert global_gains(r.final_path) == gains
    assert "TXXX:TRACKPREP_GAIN_STEPS" not in ID3(r.final_path)
    track = store.get_track(r.track_id)
    assert track["gain_steps"] == 0 and track["measured_lufs"] is None


def test_leveling_failure_does_not_fail_the_track(pipeline, settings, store, make_tone,
                                                  monkeypatch, log_file):
    from trackprep.framegain import global_gains

    def broken(*args, **kwargs):
        raise RuntimeError("loudnorm went wrong")

    monkeypatch.setattr(pipeline_module, "level", broken)
    src = _loud(make_tone)
    gains = global_gains(src)
    r = pipeline.process(_to_inbox(settings, src))
    assert r.ok and r.reason is None
    assert r.final_path == settings.set_bucket / "A - B.mp3"
    assert global_gains(r.final_path) == gains
    assert "TXXX:TRACKPREP_GAIN_STEPS" not in ID3(r.final_path)
    assert store.get_track(r.track_id)["gain_steps"] == 0
    assert "loudnorm went wrong" in _log_text(settings)


def test_a_leveling_failure_that_changed_the_copy_is_undone(pipeline, settings, make_tone,
                                                            monkeypatch):
    from trackprep.framegain import apply_gain, global_gains

    def changes_then_fails(path, *args, **kwargs):
        apply_gain(path, -6)
        raise RuntimeError("could not put the backup back")

    monkeypatch.setattr(pipeline_module, "level", changes_then_fails)
    src = _loud(make_tone)
    gains = global_gains(src)
    r = pipeline.process(_to_inbox(settings, src))
    assert r.ok
    assert global_gains(r.final_path) == gains


def test_leveling_that_is_not_applied_writes_no_gain_frame(pipeline, settings, store,
                                                           make_tone, monkeypatch, log_file):
    from trackprep.models import Leveling

    monkeypatch.setattr(pipeline_module, "level", lambda *a, **k: Leveling(
        -6.0, 0, False, "The adjusted audio changed length, so the original was kept."))
    r = pipeline.process(_to_inbox(settings, _loud(make_tone)))
    assert r.ok
    assert "TXXX:TRACKPREP_GAIN_STEPS" not in ID3(r.final_path)
    track = store.get_track(r.track_id)
    assert track["gain_steps"] == 0 and track["measured_lufs"] == -6.0
    assert "not leveled: The adjusted audio changed length" in _log_text(settings)


def test_level_is_given_the_working_copy_and_the_music_folders(pipeline, settings, make_tone,
                                                               monkeypatch):
    from trackprep import loudness

    calls = []

    def spy(path, target_lufs, *, protected_folders):
        calls.append((Path(path), target_lufs, tuple(protected_folders)))
        return loudness.level(path, target_lufs, protected_folders=protected_folders)

    monkeypatch.setattr(pipeline_module, "level", spy)
    settings.target_lufs = -12.0
    assert pipeline.process(_to_inbox(settings, _loud(make_tone))).ok
    [(path, target, folders)] = calls
    assert target == -12.0 and folders == settings.folders
    assert not any(path.resolve().is_relative_to(f.resolve()) for f in settings.folders)


def test_leveled_file_keeps_its_cues_tags_and_cover(pipeline, settings, store, make_tone):
    r = pipeline.process(_to_inbox(settings, _loud(make_tone)))
    assert r.ok and store.get_track(r.track_id)["gain_steps"] != 0
    assert has_cues(r.final_path)
    assert read_cues(r.final_path) == store.get_cues(r.track_id)[1:]  # all but the start marker
    tags = ID3(r.final_path)
    assert tags["TCON"].text == ["chill"]
    assert tags["COMM::eng"].text[0].startswith("E")
    assert tags.getall("APIC")
    check = subprocess.run(["ffmpeg", "-hide_banner", "-v", "warning", "-i", str(r.final_path),
                            "-f", "null", "-"], capture_output=True, text=True)
    assert check.returncode == 0 and check.stderr == ""


def test_a_track_serato_has_analyzed_is_filed_with_its_audio_untouched(
        pipeline, settings, store, make_tone, log_file):
    from mutagen.id3 import GEOB

    from trackprep.framegain import _audio_start

    src = _loud(make_tone)
    tags = mutagen.id3.ID3()
    tags.add(GEOB(encoding=0, mime="application/octet-stream", desc="Serato Autotags",
                  data=b"\x01\x01120.00\x00-3.257\x000.000\x00"))
    tags.save(src, v2_version=4)
    data = src.read_bytes()
    r = pipeline.process(_to_inbox(settings, src))
    assert r.ok, r.reason
    final = r.final_path.read_bytes()
    assert final[_audio_start(final):] == data[_audio_start(data):]
    assert store.get_track(r.track_id)["gain_steps"] == 0
    assert "TXXX:TRACKPREP_GAIN_STEPS" not in ID3(r.final_path)
    assert "not leveled: Already analyzed by Serato" in _log_text(settings)


def test_a_working_copy_that_cannot_be_restored_parks_the_track(pipeline, settings, store,
                                                                make_tone, monkeypatch,
                                                                log_file):
    from trackprep.framegain import apply_gain

    def changes_then_fails(path, *args, **kwargs):
        apply_gain(path, -6)
        raise RuntimeError("could not put the backup back")

    real_copyfile = shutil.copyfile
    copies_into_work = []

    def copyfile(src, dst, *args, **kwargs):
        if Path(dst).parent.name.startswith("trackprep-") and Path(dst).name == "a - b.mp3":
            copies_into_work.append(dst)
            if len(copies_into_work) > 1:  # the restore after leveling: it comes out wrong
                Path(dst).write_bytes(b"not the track")
                return dst
        return real_copyfile(src, dst, *args, **kwargs)

    monkeypatch.setattr(pipeline_module, "level", changes_then_fails)
    monkeypatch.setattr(pipeline_module.shutil, "copyfile", copyfile)
    src = _loud(make_tone)
    data = src.read_bytes()
    r = pipeline.process(_to_inbox(settings, src))
    assert not r.ok
    assert r.reason == "Could not process this file: volume leveling failed"
    assert _sidecar(settings, "a - b.mp3") == r.reason
    assert (settings.needs_attention / "a - b.mp3").read_bytes() == data  # not lost
    assert (settings.originals / "a - b.mp3").read_bytes() == data
    assert list(settings.set_bucket.iterdir()) == []
    assert store.recent_tracks() == []
    assert len(copies_into_work) == 2
    assert "working copy could not be restored" in _log_text(settings)


# --- zips ------------------------------------------------------------------------

def _zip_in_inbox(settings, entries, name="songs.zip"):
    import zipfile
    settings.ensure_folders()
    path = settings.inbox / name
    with zipfile.ZipFile(path, "w") as z:
        for arc, data in entries.items():
            z.writestr(arc, data)
    return path


def test_a_zip_is_unpacked_into_the_intake_folder_not_parked(pipeline, settings, make_mp3):
    song = make_mp3(seconds=30, name="a - b.mp3")
    z = _zip_in_inbox(settings, {"folder/a - b.mp3": song.read_bytes(), "notes.txt": b"x"})
    r = pipeline.process(z)
    assert r.ok and r.track_id is None and r.final_path is None
    assert [p.name for p in r.unpacked] == ["a - b.mp3"]
    assert sorted(p.name for p in settings.inbox.iterdir()) == ["a - b.mp3"]
    assert list(settings.needs_attention.iterdir()) == []


def test_a_song_from_a_zip_then_processes_like_any_other(pipeline, settings, make_mp3):
    song = make_mp3(seconds=30, name="a - b.mp3")
    r = pipeline.process(_zip_in_inbox(settings, {"a - b.mp3": song.read_bytes()}))
    done = pipeline.process(r.unpacked[0])
    assert done.ok and done.final_path == settings.set_bucket / "A - B.mp3"
    assert list(settings.inbox.iterdir()) == []


def test_a_zip_with_no_music_is_parked_with_a_reason(pipeline, settings):
    z = _zip_in_inbox(settings, {"readme.txt": b"hello"})
    r = pipeline.process(z)
    assert not r.ok and r.reason == "No music in this zip file"
    assert (settings.needs_attention / "songs.zip").exists()
    assert _sidecar(settings, "songs.zip") == "No music in this zip file"
    assert list(settings.inbox.iterdir()) == []


def test_a_damaged_zip_is_parked_untouched(pipeline, settings):
    settings.ensure_folders()
    z = settings.inbox / "broken.zip"
    z.write_bytes(b"not a zip")
    r = pipeline.process(z)
    assert not r.ok and r.reason == "Could not open this zip file"
    assert (settings.needs_attention / "broken.zip").read_bytes() == b"not a zip"


# --- Camelot, playlist names and flags -------------------------------------------

def test_the_key_tag_is_a_camelot_code_and_the_store_keeps_the_musical_key(
        pipeline, settings, store, make_mp3):
    from trackprep.camelot import to_camelot
    r = pipeline.process(_to_inbox(settings, make_mp3(seconds=60, name="a - b.mp3")))
    key = store.get_track(r.track_id)["analysis"].key
    if key is None:
        assert "TKEY" not in ID3(r.final_path)
    else:
        assert ID3(r.final_path)["TKEY"].text[0] == to_camelot(key)
        assert ID3(r.final_path)["TKEY"].text[0][-1] in "AB"


def test_a_ripped_file_gets_its_name_from_the_playlist_not_read_backwards(
        pipeline, settings, store, make_mp3):
    from trackprep.playlist import Entry
    store.save_playlist([Entry("v1", "Hooked", "Notion", "3:27")], "2026-11-30T12:00:00")
    r = pipeline.process(_to_inbox(settings, make_mp3(seconds=120, name="Hooked - NOTION (192k).mp3")))
    assert r.final_path.name == "Notion - Hooked.mp3"
    assert store.get_track(r.track_id)["flags"] == []


def test_a_video_style_playlist_title_is_taken_apart_as_written(pipeline, settings, store, make_mp3):
    from trackprep.playlist import Entry
    store.save_playlist([Entry("v1", "AYER - Young (Synchronice Remix)", "ENM", "4:36")],
                        "2026-11-30T12:00:00")
    r = pipeline.process(_to_inbox(
        settings, make_mp3(seconds=60, name="AYER - Young (Synchronice Remix) - ENM (192k).mp3")))
    assert r.final_path.name == "AYER - Young (Synchronice Remix).mp3"


def test_a_file_the_playlist_does_not_know_is_named_from_itself_and_flagged(
        pipeline, settings, store, make_mp3):
    from trackprep.playlist import Entry
    store.save_playlist([Entry("v1", "Hooked", "Notion", "3:27")], "2026-11-30T12:00:00")
    r = pipeline.process(_to_inbox(settings, make_mp3(seconds=120, name="someone - something else.mp3")))
    assert r.final_path.name == "Someone - Something Else.mp3"
    assert store.get_track(r.track_id)["flags"] == [pipeline_module.FLAG_NAME_GUESSED]


def test_a_short_track_is_flagged(pipeline, settings, store, make_mp3):
    r = pipeline.process(_to_inbox(settings, make_mp3(seconds=30, name="a - b.mp3")))
    assert "Very short (30 seconds). Is it a whole song?" in store.get_track(r.track_id)["flags"]


def test_a_file_that_comes_back_keeps_the_start_it_carries(pipeline, settings, store, make_mp3):
    """Taken out and dropped in again, or brought from another computer: the start saved
    in the file's own tag is kept, as its hot cues are, and marked as placed by hand."""
    from trackprep.tags import read_start, write_start
    src = make_mp3(seconds=60, name="a - b.mp3")
    write_start(src, 2.5)
    r = pipeline.process(_to_inbox(settings, src))
    assert r.ok
    start = store.get_cues(r.track_id)[0]
    assert (start.pad, start.name, start.seconds, start.edited) == (0, "Start", 2.5, True)
    assert read_start(r.final_path) == 2.5


def test_a_start_tag_past_the_end_of_the_file_is_not_believed(pipeline, settings, store, make_mp3):
    from trackprep.tags import read_start, write_start
    src = make_mp3(seconds=60, name="a - b.mp3")
    write_start(src, 4000.0)
    r = pipeline.process(_to_inbox(settings, src))
    start = store.get_cues(r.track_id)[0]
    assert start.seconds < 60 and not start.edited and read_start(r.final_path) == round(start.seconds, 3)
