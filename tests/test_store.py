from pathlib import Path

import numpy as np
import pytest

from trackprep.models import Cue, Metadata, TrackName
from trackprep.store import Store


@pytest.fixture
def store(settings):
    return Store(settings.db_path)


@pytest.fixture
def tid(store, sample_analysis):
    return store.add_track("h1", Path("a.mp3"), TrackName("A", "B", None), sample_analysis)


def test_default_vocabulary_is_the_seven_words(settings):
    assert Store(settings.db_path).vocabulary() == [
        "dirty", "filthy", "chill", "cool down", "exotic", "erotic", "fresh"]


def test_cues_round_trip(settings, sample_analysis):
    s = Store(settings.db_path)
    tid = s.add_track("h1", Path("a.mp3"), TrackName("A", "B", None), sample_analysis)
    cues = [Cue(1, 0.5, "Start", "#CCCCCC"), Cue(8, 200.0, "End", "#8800CC")]
    s.save_cues(tid, cues)
    assert s.get_cues(tid) == cues


def test_save_cues_replaces_previous(store, tid):
    store.save_cues(tid, [Cue(1, 0.5, "Start", "#CCCCCC")])
    store.save_cues(tid, [Cue(2, 9.0, "Drop", "#CC0000")])
    assert store.get_cues(tid) == [Cue(2, 9.0, "Drop", "#CC0000")]


def test_rename_word_carries_existing_tags(store, tid):
    store.set_tags(tid, {"fresh"}, 6, True)
    store.rename_word("fresh", "crisp")
    assert store.get_tags(tid)[0] == {"crisp"}
    assert "crisp" in store.vocabulary() and "fresh" not in store.vocabulary()


def test_unconfirmed_tracks_are_not_examples(store, tid):
    store.save_embedding(tid, np.ones(4, dtype=np.float32))
    store.set_tags(tid, {"chill"}, 3, confirmed=False)
    assert store.confirmed_examples() == []


def test_confirmed_tracks_are_examples(store, tid):
    vec = np.arange(4, dtype=np.float32)
    store.save_embedding(tid, vec)
    store.set_tags(tid, {"chill", "fresh"}, 3, confirmed=True)
    [(got_vec, words)] = store.confirmed_examples()
    np.testing.assert_array_equal(got_vec, vec)
    assert words == {"chill", "fresh"}


def test_track_round_trip_and_hash_lookup(store, tid, sample_analysis):
    assert store.find_by_hash("h1") == tid
    assert store.find_by_hash("nope") is None
    t = store.get_track(tid)
    assert t["id"] == tid
    assert t["file_hash"] == "h1"
    assert t["path"] == Path("a.mp3")
    assert t["name"] == TrackName("A", "B", None)
    assert t["analysis"] == sample_analysis


def test_energy_curve_survives_round_trip(store, tid, sample_analysis):
    curve = store.get_track(tid)["analysis"].energy_curve
    assert curve == [(0.0, -18.5), (15.0, -9.25)]
    assert all(isinstance(point, tuple) for point in curve)


def test_cue_fields_are_pad_and_seconds(store, tid):
    store.save_cues(tid, [Cue(pad=3, seconds=12.5, name="Build", color="#00CC00")])
    [cue] = store.get_cues(tid)
    assert (cue.pad, cue.seconds) == (3, 12.5)


def test_metadata_holds_lookup_fields():
    m = Metadata(artist="A", title="B", year=None, artwork=b"\x89PNG")
    assert (m.artist, m.title, m.year, m.artwork) == ("A", "B", None, b"\x89PNG")


def test_recent_tracks_newest_first_and_limited(store, sample_analysis):
    ids = [store.add_track(f"h{i}", Path(f"{i}.mp3"), TrackName("A", str(i), None),
                           sample_analysis) for i in range(3)]
    assert [t["id"] for t in store.recent_tracks()] == ids[::-1]
    assert [t["id"] for t in store.recent_tracks(limit=2)] == ids[:0:-1]


def test_embedding_round_trip_is_float32(store, tid):
    store.save_embedding(tid, np.array([0.25, -1.5, 3.0], dtype=np.float64))
    got = store.get_embedding(tid)
    assert got.dtype == np.float32
    np.testing.assert_array_equal(got, np.array([0.25, -1.5, 3.0], dtype=np.float32))


def test_tags_round_trip(store, tid):
    store.set_tags(tid, {"dirty", "exotic"}, 9, True)
    assert store.get_tags(tid) == ({"dirty", "exotic"}, 9, True)
    store.set_tags(tid, {"chill"}, 2, False)
    assert store.get_tags(tid) == ({"chill"}, 2, False)


def test_two_words_on_one_scale_are_rejected(store, tid):
    store.set_tags(tid, {"chill"}, 2, True)
    with pytest.raises(ValueError, match="dirty.*filthy"):
        store.set_tags(tid, {"dirty", "filthy", "fresh"}, 9, True)
    assert store.get_tags(tid) == ({"chill"}, 2, True)


def test_unknown_tag_word_is_rejected(store, tid):
    with pytest.raises(ValueError):
        store.set_tags(tid, {"spicy"}, 5, True)


def test_vocabulary_edits_keep_insertion_order(store, tid):
    store.add_word("spicy")
    store.remove_word("erotic")
    assert store.vocabulary() == [
        "dirty", "filthy", "chill", "cool down", "exotic", "fresh", "spicy"]


def test_remove_word_drops_it_from_tags(store, tid):
    store.set_tags(tid, {"chill", "fresh"}, 4, True)
    store.remove_word("chill")
    assert store.get_tags(tid)[0] == {"fresh"}


def test_rename_to_existing_word_is_rejected(store):
    with pytest.raises(ValueError):
        store.rename_word("fresh", "chill")


def test_vocabulary_survives_reopen(settings):
    Store(settings.db_path).remove_word("dirty")
    assert "dirty" not in Store(settings.db_path).vocabulary()


def test_art_source_round_trip(store, tid):
    store.set_art_source(tid, "lookup")
    assert store.get_art_source(tid) == "lookup"
    with pytest.raises(ValueError):
        store.set_art_source(tid, "painted")


def test_new_track_has_no_art_source(store, tid):
    assert store.get_art_source(tid) is None


def test_cover_hash_is_stored_with_a_generated_cover_and_cleared_otherwise(store, tid):
    assert store.get_track(tid)["cover_hash"] is None
    store.set_art_source(tid, "generated", cover_hash="ab" * 32)
    assert store.get_track(tid)["cover_hash"] == "ab" * 32
    assert store.recent_tracks()[0]["cover_hash"] == "ab" * 32
    store.set_art_source(tid, "file")
    assert store.get_track(tid)["art_source"] == "file"
    assert store.get_track(tid)["cover_hash"] is None


def test_cover_hash_only_goes_with_a_generated_cover(store, tid):
    with pytest.raises(ValueError):
        store.set_art_source(tid, "file", cover_hash="ab" * 32)
    assert store.get_track(tid)["art_source"] is None


def test_make_mp3_builds_real_files(make_mp3):
    import mutagen.mp3
    for kind in ("sine", "clicks", "silence"):
        p = make_mp3(seconds=2, kind=kind, name=f"{kind}.mp3")
        assert abs(mutagen.mp3.MP3(p).info.length - 2) < 0.2


def test_delete_track_removes_row_and_dependents(store, tid, sample_analysis):
    other = store.add_track("h2", Path("b.mp3"), TrackName("C", "D", None), sample_analysis)
    for t in (tid, other):
        store.save_cues(t, [Cue(1, 0.5, "Start", "#CCCCCC")])
        store.save_embedding(t, np.ones(4))
        store.set_tags(t, {"fresh"}, 6, True)
        store.set_art_source(t, "generated")
    vocab = store.vocabulary()
    store.delete_track(tid)
    assert store.find_by_hash("h1") is None
    with pytest.raises(KeyError):
        store.get_track(tid)
    assert store.get_cues(tid) == []
    with pytest.raises(KeyError):
        store.get_embedding(tid)
    with pytest.raises(KeyError):
        store.get_tags(tid)
    assert store.vocabulary() == vocab
    assert store.get_tags(other) == ({"fresh"}, 6, True)
    assert store.get_cues(other) and store.get_art_source(other) == "generated"
    assert [ex[1] for ex in store.confirmed_examples()] == [{"fresh"}]


def test_delete_unknown_track_raises(store):
    with pytest.raises(KeyError):
        store.delete_track(999)


def test_store_closes_as_a_context_manager(settings):
    import sqlite3

    with Store(settings.db_path) as s:
        assert s.vocabulary()
    with pytest.raises(sqlite3.ProgrammingError):
        s.vocabulary()


def test_close_releases_the_connection(settings):
    import sqlite3

    s = Store(settings.db_path)
    s.close()
    with pytest.raises(sqlite3.ProgrammingError):
        s.vocabulary()
    with Store(settings.db_path) as again:  # the file still opens fine afterwards
        assert again.vocabulary()


def test_recent_tracks_offset_skips_the_newest(store, sample_analysis):
    ids = [store.add_track(f"h{i}", Path(f"{i}.mp3"), TrackName("A", str(i), None),
                           sample_analysis) for i in range(5)]
    assert [t["id"] for t in store.recent_tracks(limit=2, offset=2)] == [ids[2], ids[1]]
    assert store.recent_tracks(limit=2, offset=5) == []


def test_tracks_with_word(store, sample_analysis):
    a, b, c = (store.add_track(f"h{i}", Path(f"{i}.mp3"), TrackName("A", str(i), None),
                               sample_analysis) for i in range(3))
    store.set_tags(a, {"fresh", "chill"}, 5, False)
    store.set_tags(b, {"chill"}, 5, False)
    store.set_tags(c, {"fresh"}, 5, True)
    assert store.tracks_with_word("fresh") == [a, c]
    assert store.tracks_with_word("erotic") == []
    assert store.tracks_with_word("not a word") == []


def test_a_store_can_be_used_from_another_thread(settings):
    import threading

    s = Store(settings.db_path)
    seen, errors = [], []

    def use():
        try:
            seen.append(s.vocabulary())
        except Exception as e:  # pragma: no cover -- the failure being tested for
            errors.append(e)

    t = threading.Thread(target=use)
    t.start()
    t.join()
    assert errors == []
    assert seen == [s.vocabulary()]


def test_a_store_is_safe_to_use_from_several_threads_at_once(settings, sample_analysis):
    import threading

    s = Store(settings.db_path)
    errors = []

    def work(n):
        try:
            for i in range(50):
                tid = s.add_track(f"h{n}-{i}", Path(f"{n}-{i}.mp3"), TrackName("A", "B", None),
                                  sample_analysis)
                s.set_tags(tid, {"chill"}, 5, True)
                s.get_tags(tid)
                s.recent_tracks(limit=5)
        except Exception as e:  # pragma: no cover -- the failure being tested for
            errors.append(e)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(s.recent_tracks(limit=-1)) == 200


def test_file_stale_flag_defaults_off_and_round_trips(store, tid):
    assert store.get_track(tid)["file_stale"] is False
    store.set_file_stale(tid, True)
    assert store.get_track(tid)["file_stale"] is True
    assert store.recent_tracks()[0]["file_stale"] is True
    store.set_file_stale(tid, False)
    assert store.get_track(tid)["file_stale"] is False


def test_set_file_stale_on_unknown_track_raises(store):
    with pytest.raises(KeyError):
        store.set_file_stale(999, True)


def test_a_database_made_before_the_flag_existed_opens_and_gains_it(settings, sample_analysis):
    import sqlite3

    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(settings.db_path)
    old.executescript("""
        CREATE TABLE tracks (id INTEGER PRIMARY KEY AUTOINCREMENT, file_hash TEXT NOT NULL UNIQUE,
            path TEXT NOT NULL, artist TEXT NOT NULL, title TEXT NOT NULL, version TEXT,
            analysis TEXT NOT NULL, art_source TEXT);
    """)
    old.execute("INSERT INTO tracks (file_hash, path, artist, title, analysis)"
                " VALUES ('h', 'a.mp3', 'A', 'B', ?)",
                (__import__("json").dumps(__import__("dataclasses").asdict(sample_analysis)),))
    old.commit()
    old.close()
    with Store(settings.db_path) as s:
        [track] = s.recent_tracks()
        assert track["file_stale"] is False
        s.set_file_stale(track["id"], True)
        assert s.get_track(track["id"])["file_stale"] is True
    with Store(settings.db_path) as again:  # opening twice does not add the column twice
        assert again.get_track(track["id"])["file_stale"] is True


def test_a_database_made_before_the_cover_hash_existed_opens_and_gains_it(settings,
                                                                          sample_analysis):
    import sqlite3

    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(settings.db_path)
    old.executescript("""
        CREATE TABLE tracks (id INTEGER PRIMARY KEY AUTOINCREMENT, file_hash TEXT NOT NULL UNIQUE,
            path TEXT NOT NULL, artist TEXT NOT NULL, title TEXT NOT NULL, version TEXT,
            analysis TEXT NOT NULL, art_source TEXT, file_stale INTEGER NOT NULL DEFAULT 0);
    """)
    old.execute("INSERT INTO tracks (file_hash, path, artist, title, analysis, art_source)"
                " VALUES ('h', 'a.mp3', 'A', 'B', ?, 'generated')",
                (__import__("json").dumps(__import__("dataclasses").asdict(sample_analysis)),))
    old.commit()
    old.close()
    with Store(settings.db_path) as s:
        [track] = s.recent_tracks()
        assert track["art_source"] == "generated" and track["cover_hash"] is None
        s.set_art_source(track["id"], "generated", cover_hash="cd" * 32)
    with Store(settings.db_path) as again:  # opening twice does not add the column twice
        assert again.get_track(track["id"])["cover_hash"] == "cd" * 32


# -- word identity: prompt and scale travel with the word --------------------------


def test_new_database_seeds_prompts_and_the_grit_scale(settings):
    s = Store(settings.db_path)
    assert s.prompts() == settings.mood_prompts
    assert s.scale_groups() == [["dirty", "filthy"]]


def test_new_database_seeds_the_prompts_it_is_given(settings):
    s = Store(settings.db_path, mood_prompts={"chill": "very relaxed", "spicy": "hot"})
    assert s.prompts() == {"chill": "very relaxed"}  # only vocabulary words get a prompt
    assert s.scale_groups() == [["dirty", "filthy"]]


def test_rename_keeps_the_prompt(settings):
    s = Store(settings.db_path)
    s.rename_word("fresh", "crisp")
    assert s.prompts()["crisp"] == settings.mood_prompts["fresh"] and "fresh" not in s.prompts()


def test_rename_keeps_the_scale(settings, sample_analysis):
    s = Store(settings.db_path)
    s.rename_word("filthy", "nasty")
    assert s.scale_groups() == [["dirty", "nasty"]]
    tid = s.add_track("h1", Path("a.mp3"), TrackName("A", "B", None), sample_analysis)
    with pytest.raises(ValueError):
        s.set_tags(tid, {"dirty", "nasty"}, 5, False)


def test_removing_one_word_dissolves_the_scale(store, tid):
    store.remove_word("dirty")
    assert store.scale_groups() == []
    store.set_tags(tid, {"filthy", "chill"}, 5, True)
    assert store.get_tags(tid)[0] == {"filthy", "chill"}


def test_removing_a_word_removes_its_prompt(store):
    store.remove_word("chill")
    assert "chill" not in store.prompts()
    store.add_word("chill")
    assert "chill" not in store.prompts()


def test_added_word_has_no_prompt_and_no_scale(store, tid):
    store.add_word("hypnotic")
    assert "hypnotic" not in store.prompts()
    assert store.scale_groups() == [["dirty", "filthy"]]
    store.set_tags(tid, {"hypnotic", "dirty"}, 5, True)
    assert store.get_tags(tid)[0] == {"hypnotic", "dirty"}


def test_scale_groups_survive_reopen(settings):
    Store(settings.db_path).rename_word("dirty", "grimy")
    again = Store(settings.db_path)
    assert again.scale_groups() == [["grimy", "filthy"]]
    assert again.prompts()["grimy"] == settings.mood_prompts["dirty"]


def _old_vocabulary_database(settings):
    """A database from before words carried a prompt and a scale, holding the seven words."""
    import sqlite3

    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(settings.db_path)
    old.executescript("""
        CREATE TABLE words (id INTEGER PRIMARY KEY AUTOINCREMENT, word TEXT NOT NULL UNIQUE);
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO meta VALUES ('vocab_seeded', '1');
    """)
    old.executemany("INSERT INTO words (word) VALUES (?)",
                    [(w,) for w in settings.mood_prompts])
    old.commit()
    old.close()


def test_old_database_is_migrated_once(settings):
    _old_vocabulary_database(settings)
    with Store(settings.db_path) as s:
        assert s.prompts() == settings.mood_prompts
        assert s.scale_groups() == [["dirty", "filthy"]]
        s.rename_word("fresh", "crisp")
        s.add_word("fresh")
        s.remove_word("dirty")
        s.add_word("dirty")
    with Store(settings.db_path) as again:
        assert again.prompts()["crisp"] == settings.mood_prompts["fresh"]
        assert "fresh" not in again.prompts()
        assert "dirty" not in again.prompts()
        assert again.scale_groups() == []


def test_old_database_fills_only_words_still_spelled_as_seeded(settings):
    _old_vocabulary_database(settings)
    import sqlite3

    old = sqlite3.connect(settings.db_path)
    old.execute("UPDATE words SET word = 'nasty' WHERE word = 'filthy'")
    old.execute("INSERT INTO words (word) VALUES ('hypnotic')")
    old.commit()
    old.close()
    s = Store(settings.db_path)
    assert "nasty" not in s.prompts() and "hypnotic" not in s.prompts()
    assert s.prompts()["dirty"] == settings.mood_prompts["dirty"]
    assert s.scale_groups() == []  # dirty alone on its scale constrains nothing


def test_two_stores_seeding_a_new_database_at_once_do_not_clash(settings, monkeypatch):
    """Both see the run-once guards missing (as two processes opening a new database at the
    same moment can) and both record them; the second must not fail."""
    Store(settings.db_path).close()
    monkeypatch.setattr(Store, "_meta", lambda self, key: False)
    with Store(settings.db_path) as again:
        assert again.vocabulary()[0] == "dirty"


# --- volume leveling ---------------------------------------------------------------------

def test_a_new_track_has_no_leveling(store, tid):
    track = store.get_track(tid)
    assert track["gain_steps"] == 0 and track["measured_lufs"] is None


def test_leveling_round_trips(store, tid):
    from trackprep.models import Leveling

    store.set_leveling(tid, Leveling(-9.25, -3, True, None))
    track = store.get_track(tid)
    assert track["gain_steps"] == -3 and track["measured_lufs"] == -9.25
    store.set_leveling(tid, Leveling(-14.2, 0, False, None))
    track = store.get_track(tid)
    assert track["gain_steps"] == 0 and track["measured_lufs"] == -14.2
    store.set_leveling(tid, Leveling(None, 0, False, "Could not measure loudness"))
    track = store.get_track(tid)
    assert track["gain_steps"] == 0 and track["measured_lufs"] is None


def test_set_leveling_on_unknown_track_raises(store):
    from trackprep.models import Leveling

    with pytest.raises(KeyError):
        store.set_leveling(999, Leveling(-9.0, -3, True, None))


def test_old_database_gains_the_two_columns(settings, sample_analysis):
    import dataclasses
    import json
    import sqlite3

    from trackprep.models import Leveling

    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(settings.db_path)
    old.executescript("""
        CREATE TABLE tracks (id INTEGER PRIMARY KEY AUTOINCREMENT, file_hash TEXT NOT NULL UNIQUE,
            path TEXT NOT NULL, artist TEXT NOT NULL, title TEXT NOT NULL, version TEXT,
            analysis TEXT NOT NULL, art_source TEXT,
            file_stale INTEGER NOT NULL DEFAULT 0, cover_hash TEXT);
    """)
    old.execute("INSERT INTO tracks (file_hash, path, artist, title, analysis)"
                " VALUES ('h', 'a.mp3', 'A', 'B', ?)",
                (json.dumps(dataclasses.asdict(sample_analysis)),))
    old.commit()
    old.close()
    with Store(settings.db_path) as s:
        [track] = s.recent_tracks()
        assert track["gain_steps"] == 0 and track["measured_lufs"] is None
        s.set_leveling(track["id"], Leveling(-8.0, -4, True, None))
    with Store(settings.db_path) as again:  # opening twice does not add the columns twice
        track = again.get_track(track["id"])
        assert track["gain_steps"] == -4 and track["measured_lufs"] == -8.0
