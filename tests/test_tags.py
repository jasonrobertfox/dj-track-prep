import io
from pathlib import Path
from unittest import mock

import mutagen.id3
import pytest
from mutagen.id3 import APIC, GEOB, ID3, TDRC, TIT2, TPE1, TXXX, PictureType
from PIL import Image

from trackprep import tags as tags_module
from trackprep.models import TrackName
from trackprep.tags import (
    copy_into, move_into, place_in, read_basic_tags, write_moods, write_tags,
)

NAME = TrackName("A", "B", "C Remix")


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 200, 10)).save(buf, "PNG")
    return buf.getvalue()


def _jpeg(color=(10, 10, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, "JPEG")
    return buf.getvalue()


def _add(path, *frames):
    t = ID3(path)
    for f in frames:
        t.add(f)
    t.save(path, v2_version=4)


# --- write_tags ----------------------------------------------------------------

def test_write_tags_sets_genre_and_comment(make_mp3):
    p = make_mp3()
    write_tags(p, TrackName("A", "B", "C Remix"), ["filthy", "cool down"], 7, 128.0, "Am")
    t = mutagen.id3.ID3(p)
    assert t["TCON"].text == ["filthy, cool down"]
    assert t["COMM::eng"].text == ["E7"]
    assert t["TPE1"].text == ["A"] and t["TIT2"].text == ["B (C Remix)"]
    assert t["TBPM"].text == ["128"] and t["TKEY"].text == ["Am"]


def test_write_tags_saves_id3_v24(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 100.0, None)
    assert ID3(p).version == (2, 4, 0)


def test_write_tags_title_without_version(make_mp3):
    p = make_mp3()
    write_tags(p, TrackName("A", "B", None), ["chill"], 3, 100.0, None)
    assert ID3(p)["TIT2"].text == ["B"]


def test_write_tags_rounds_bpm_to_whole_number(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 127.6, None)
    assert ID3(p)["TBPM"].text == ["128"]


def test_write_tags_keeps_serato_frames(make_mp3):
    p = make_mp3()
    payload = b"\x01\x01" + bytes(range(256)) * 4
    _add(p, GEOB(encoding=0, mime="application/octet-stream", filename="",
                 desc="Serato Markers2", data=payload))
    write_tags(p, NAME, ["filthy"], 7, 128.0, "Am")
    frames = ID3(p).getall("GEOB:Serato Markers2")
    assert len(frames) == 1
    assert frames[0].data == payload


def test_write_tags_leaves_unrelated_frames_alone(make_mp3):
    p = make_mp3()
    _add(p, TXXX(encoding=3, desc="SOMETHING", text=["kept"]))
    write_tags(p, NAME, ["fresh"], 5, 120.0, "Am")
    assert ID3(p)["TXXX:SOMETHING"].text == ["kept"]


def test_write_tags_overwrites_previous_values(make_mp3):
    p = make_mp3()
    _add(p, TPE1(encoding=3, text=["Old Artist"]), TIT2(encoding=3, text=["Old Title"]))
    write_tags(p, NAME, ["dirty"], 2, 90.0, "Cm")
    write_tags(p, NAME, ["fresh", "exotic"], 9, 124.0, "Dm")
    t = ID3(p)
    assert t["TPE1"].text == ["A"] and t["TIT2"].text == ["B (C Remix)"]
    assert t["TCON"].text == ["fresh, exotic"]
    assert t["COMM::eng"].text == ["E9"]
    assert t["TBPM"].text == ["124"] and t["TKEY"].text == ["Dm"]
    assert len(t.getall("COMM::eng")) == 1


def test_write_tags_empty_moods_removes_genre(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 100.0, None)
    assert "TCON" in ID3(p)
    write_tags(p, NAME, [], 3, 100.0, None)
    assert "TCON" not in ID3(p)


def test_write_tags_key_none_leaves_existing_key(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 100.0, "Am")
    write_tags(p, NAME, ["chill"], 3, 100.0, None)
    assert ID3(p)["TKEY"].text == ["Am"]


def test_write_tags_key_none_on_fresh_file_writes_no_key(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 100.0, None)
    assert "TKEY" not in ID3(p)


def test_write_tags_sets_year(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 100.0, None, year="2019")
    assert str(ID3(p)["TDRC"].text[0]) == "2019"


def test_write_tags_year_none_leaves_existing_year(make_mp3):
    p = make_mp3()
    _add(p, TDRC(encoding=3, text=["2004"]))
    write_tags(p, NAME, ["chill"], 3, 100.0, None)
    assert str(ID3(p)["TDRC"].text[0]) == "2004"


def test_write_tags_works_on_file_without_id3_header(make_mp3):
    p = make_mp3()
    mutagen.id3.delete(p)
    with pytest.raises(mutagen.id3.ID3NoHeaderError):
        ID3(p)
    write_tags(p, NAME, ["chill"], 3, 100.0, "Am")
    t = ID3(p)
    assert t["TPE1"].text == ["A"] and t["COMM::eng"].text == ["E3"]


# --- the energy comment and bpm ---------------------------------------------------

def _empty_desc_comments(path):
    return [(c.lang, c.text) for c in ID3(path).getall("COMM") if c.desc == ""]


@pytest.mark.parametrize("write", [
    lambda p: write_tags(p, NAME, ["chill"], 7, 100.0, None),
    lambda p: write_moods(p, ["chill"], 7),
])
def test_energy_comment_replaces_empty_comments_in_any_language(make_mp3, write):
    p = make_mp3()
    _add(p, mutagen.id3.COMM(encoding=3, lang="XXX", desc="", text=["from another tagger"]),
         mutagen.id3.COMM(encoding=3, lang="deu", desc="", text=["noch einer"]),
         mutagen.id3.COMM(encoding=3, lang="eng", desc="", text=["E2"]))
    write(p)
    assert _empty_desc_comments(p) == [("eng", ["E7"])]


@pytest.mark.parametrize("write", [
    lambda p: write_tags(p, NAME, ["chill"], 7, 100.0, None),
    lambda p: write_moods(p, ["chill"], 7),
])
def test_comments_with_a_description_survive(make_mp3, write):
    p = make_mp3()
    _add(p, mutagen.id3.COMM(encoding=3, lang="XXX", desc="ID3v1 Comment", text=["kept"]),
         mutagen.id3.COMM(encoding=3, lang="eng", desc="notes", text=["also kept"]))
    write(p)
    t = ID3(p)
    assert t["COMM:ID3v1 Comment:XXX"].text == ["kept"]
    assert t["COMM:notes:eng"].text == ["also kept"]


def test_bpm_zero_writes_no_bpm_frame(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 0.0, None)
    assert "TBPM" not in ID3(p)


def test_bpm_zero_leaves_an_existing_bpm_alone(make_mp3):
    p = make_mp3()
    _add(p, mutagen.id3.TBPM(encoding=3, text=["124"]))
    write_tags(p, NAME, ["chill"], 3, 0.0, None)
    assert ID3(p)["TBPM"].text == ["124"]


# --- write_moods ---------------------------------------------------------------

def _hand_edited(make_mp3, version=4):
    """A processed file whose name, bpm, key and year were then changed in other software."""
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 100.0, "Am", year="2019", artwork=_jpeg())
    t = ID3(p)
    t.setall("TPE1", [TPE1(encoding=3, text=["Fixed Artist"])])
    t.setall("TIT2", [TIT2(encoding=3, text=["Fixed Title"])])
    t.setall("TBPM", [mutagen.id3.TBPM(encoding=3, text=["126"])])
    t.setall("TKEY", [mutagen.id3.TKEY(encoding=3, text=["11B"])])
    t.add(TXXX(encoding=3, desc="SERATO_PLAYCOUNT", text=["4"]))
    t.save(p, v2_version=version)
    return p


def _frames_except(path, *ids):
    t = ID3(path, translate=False)
    return {k: v for k, v in t.items() if not any(k.startswith(i) for i in ids)}


def test_write_moods_writes_genre_and_energy_and_nothing_else(make_mp3):
    p = _hand_edited(make_mp3)
    before = _frames_except(p, "TCON", "COMM")
    write_moods(p, ["fresh", "exotic"], 8)
    t = ID3(p)
    assert t["TCON"].text == ["fresh, exotic"]
    assert t["COMM::eng"].text == ["E8"]
    assert t["TPE1"].text == ["Fixed Artist"] and t["TIT2"].text == ["Fixed Title"]
    assert t["TBPM"].text == ["126"] and t["TKEY"].text == ["11B"]
    assert str(t["TDRC"].text[0]) == "2019"
    assert _frames_except(p, "TCON", "COMM") == before  # cover and every other frame too


def test_write_moods_empty_list_removes_genre(make_mp3):
    p = _hand_edited(make_mp3)
    write_moods(p, [], 2)
    assert "TCON" not in ID3(p)
    assert ID3(p)["COMM::eng"].text == ["E2"]


def test_write_moods_artwork_becomes_the_single_front_cover(make_mp3):
    p = _hand_edited(make_mp3)
    new = _png()
    write_moods(p, ["chill"], 3, artwork=new)
    pics = ID3(p).getall("APIC")
    assert len(pics) == 1 and pics[0].data == new and pics[0].mime == "image/png"
    assert ID3(p)["TIT2"].text == ["Fixed Title"]


def test_write_moods_keeps_an_id3_v23_file_at_v23(make_mp3):
    p = _hand_edited(make_mp3, version=3)
    assert ID3(p).version[:2] == (2, 3)
    before = _frames_except(p, "TCON", "COMM")
    write_moods(p, ["fresh"], 6)
    assert ID3(p).version[:2] == (2, 3)
    assert ID3(p, translate=False)["TCON"].text == ["fresh"]
    assert _frames_except(p, "TCON", "COMM") == before


def test_write_moods_failure_leaves_original_and_no_stray_file(make_mp3, monkeypatch):
    p = _hand_edited(make_mp3)
    before = p.read_bytes()
    listing = sorted(p.parent.iterdir())

    def locked(src, dst):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(tags_module.os, "replace", locked)
    with pytest.raises(PermissionError):
        write_moods(p, ["fresh"], 6, artwork=_jpeg())
    assert p.read_bytes() == before
    assert sorted(p.parent.iterdir()) == listing


# --- all-or-nothing save --------------------------------------------------------

def test_write_tags_failure_during_save_leaves_original_and_no_stray_file(make_mp3, monkeypatch):
    p = make_mp3(seconds=30)
    before = p.read_bytes()
    listing = sorted(p.parent.iterdir())

    def broken_save(self, filething=None, **kwargs):
        with open(filething, "r+b") as f:  # half-written file, then the disk fills
            f.truncate(100)
        raise OSError("No space left on device")

    monkeypatch.setattr(mutagen.id3.ID3, "save", broken_save)
    with pytest.raises(OSError):
        write_tags(p, NAME, ["chill"], 3, 100.0, "Am", artwork=_jpeg())
    assert p.read_bytes() == before
    assert sorted(p.parent.iterdir()) == listing


def test_write_tags_failed_replace_leaves_original_and_no_stray_file(make_mp3, monkeypatch):
    p = make_mp3(seconds=30)
    before = p.read_bytes()
    listing = sorted(p.parent.iterdir())

    def locked(src, dst):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(tags_module.os, "replace", locked)
    with pytest.raises(PermissionError):
        write_tags(p, NAME, ["chill"], 3, 100.0, "Am")
    assert p.read_bytes() == before
    assert sorted(p.parent.iterdir()) == listing


def test_write_tags_saves_through_a_hidden_temp_file_beside_the_track(make_mp3, monkeypatch):
    p = make_mp3(seconds=10)
    seen = []
    real_replace = tags_module.os.replace

    def spy(src, dst):
        seen.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(tags_module.os, "replace", spy)
    write_tags(p, NAME, ["chill"], 3, 100.0, None)
    [(src, dst)] = seen
    assert dst == p and src.parent == p.parent
    assert src.name.startswith(".trackprep-") and src.name.endswith(".tmp")
    assert sorted(q.name for q in p.parent.iterdir()) == [p.name]


def test_write_tags_into_file_with_name_at_length_cap(make_mp3):
    from trackprep.titles import MAX_FILENAME_UNITS

    name = "a" * (MAX_FILENAME_UNITS - len(".mp3")) + ".mp3"
    p = make_mp3(seconds=10, name=name)
    assert len(p.name) == MAX_FILENAME_UNITS
    write_tags(p, NAME, ["chill"], 3, 100.0, "Am", artwork=_jpeg())
    assert ID3(p)["TCON"].text == ["chill"]
    assert [q.name for q in p.parent.iterdir()] == [name]


# --- artwork -------------------------------------------------------------------

def test_artwork_none_keeps_existing_cover(make_mp3_with_art):
    p = make_mp3_with_art()
    before = ID3(p).getall("APIC")
    assert len(before) == 1
    write_tags(p, NAME, ["chill"], 3, 100.0, None)
    after = ID3(p).getall("APIC")
    assert len(after) == 1
    assert after[0].data == before[0].data
    assert after[0].mime == before[0].mime and after[0].type == before[0].type


def test_artwork_none_on_file_without_cover_adds_nothing(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 3, 100.0, None)
    assert ID3(p).getall("APIC") == []


def test_artwork_bytes_replace_existing_with_single_front_cover(make_mp3_with_art):
    p = make_mp3_with_art()
    _add(p, APIC(encoding=3, mime="image/jpeg", type=PictureType.COVER_BACK,
                 desc="back", data=_jpeg((1, 2, 3))))
    assert len(ID3(p).getall("APIC")) == 2
    new = _jpeg()
    write_tags(p, NAME, ["chill"], 3, 100.0, None, artwork=new)
    pics = ID3(p).getall("APIC")
    assert len(pics) == 1
    assert pics[0].data == new
    assert pics[0].type == PictureType.COVER_FRONT
    assert pics[0].mime == "image/jpeg"


def test_artwork_bytes_on_file_without_cover(make_mp3):
    p = make_mp3()
    new = _jpeg()
    write_tags(p, NAME, ["chill"], 3, 100.0, None, artwork=new)
    pics = ID3(p).getall("APIC")
    assert len(pics) == 1 and pics[0].data == new and pics[0].mime == "image/jpeg"


def test_artwork_png_gets_png_mime(make_mp3):
    p = make_mp3()
    new = _png()
    write_tags(p, NAME, ["chill"], 3, 100.0, None, artwork=new)
    pics = ID3(p).getall("APIC")
    assert len(pics) == 1 and pics[0].data == new and pics[0].mime == "image/png"


# --- read_basic_tags -----------------------------------------------------------

def test_read_basic_tags_returns_artist_and_title(make_mp3):
    p = make_mp3()
    _add(p, TPE1(encoding=3, text=["Some Artist"]), TIT2(encoding=3, text=["Some Title"]))
    assert read_basic_tags(p) == ("Some Artist", "Some Title")


def test_read_basic_tags_missing_frames(make_mp3):
    p = make_mp3()
    assert read_basic_tags(p) == (None, None)


def test_read_basic_tags_no_id3_header(make_mp3):
    p = make_mp3()
    mutagen.id3.delete(p)
    assert read_basic_tags(p) == (None, None)


def test_read_basic_tags_blank_values_are_none(make_mp3):
    p = make_mp3()
    _add(p, TPE1(encoding=3, text=["  "]), TIT2(encoding=3, text=[""]))
    assert read_basic_tags(p) == (None, None)


# --- place_in ------------------------------------------------------------------

def test_place_in_never_overwrites(tmp_path, make_mp3):
    name = TrackName("A", "B", None)
    first = place_in(tmp_path / "out", make_mp3(name="1.mp3"), name)
    second = place_in(tmp_path / "out", make_mp3(name="2.mp3"), name)
    assert first.name == "A - B.mp3" and second.name == "A - B (2).mp3"


def test_place_in_third_collision_counts_on(tmp_path, make_mp3):
    name = TrackName("A", "B", None)
    paths = [place_in(tmp_path / "out", make_mp3(name=f"{i}.mp3"), name) for i in range(3)]
    assert [p.name for p in paths] == ["A - B.mp3", "A - B (2).mp3", "A - B (3).mp3"]
    assert all(p.exists() for p in paths)


def test_place_in_counter_goes_after_version(tmp_path, make_mp3):
    first = place_in(tmp_path / "out", make_mp3(name="1.mp3"), NAME)
    second = place_in(tmp_path / "out", make_mp3(name="2.mp3"), NAME)
    assert first.name == "A - B (C Remix).mp3"
    assert second.name == "A - B (C Remix) (2).mp3"


def test_place_in_keeps_existing_file_contents(tmp_path, make_mp3):
    out = tmp_path / "out"
    out.mkdir()
    existing = out / "A - B.mp3"
    existing.write_bytes(b"do not touch")
    result = place_in(out, make_mp3(name="1.mp3"), TrackName("A", "B", None))
    assert result.name == "A - B (2).mp3"
    assert existing.read_bytes() == b"do not touch"


def test_place_in_creates_missing_folder_and_moves(tmp_path, make_mp3):
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    folder = tmp_path / "deep" / "Set Bucket"
    result = place_in(folder, src, NAME)
    assert folder.is_dir()
    assert result == folder / "A - B (C Remix).mp3"
    assert result.read_bytes() == data
    assert not src.exists()


def test_place_in_works_when_rename_crosses_filesystems(tmp_path, make_mp3):
    """The source is copied, never renamed, so a source on another filesystem is fine. (The
    only renames and links are between a temp file and its final name in one folder.)"""
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    real_link, real_replace = tags_module.os.link, tags_module.os.replace

    def same_folder_only(real):
        def call(a, b, *args, **kwargs):
            if Path(a).parent != Path(b).parent:
                raise OSError(18, "Invalid cross-device link")
            return real(a, b, *args, **kwargs)
        return call

    def no_cross_device(*args, **kwargs):
        raise OSError(18, "Invalid cross-device link")

    with mock.patch.object(tags_module.os, "rename", no_cross_device), \
         mock.patch.object(tags_module.os, "replace", same_folder_only(real_replace)), \
         mock.patch.object(tags_module.os, "link", same_folder_only(real_link)):
        result = place_in(tmp_path / "out", src, NAME)
    assert result.read_bytes() == data
    assert not src.exists()


# --- filing through a hidden temp file -------------------------------------------

def _hidden(folder):
    return [q.name for q in folder.iterdir() if q.name.startswith(".trackprep-")]


def test_place_in_no_mp3_name_exists_while_copying(tmp_path, make_mp3):
    src = make_mp3(name="1.mp3")
    out = tmp_path / "out"
    seen = []
    real_copy = tags_module.shutil.copyfileobj

    def watching_copy(inp, outp, *args, **kwargs):
        seen.append(sorted(q.name for q in out.iterdir()))
        real_copy(inp, outp, *args, **kwargs)
        seen.append(sorted(q.name for q in out.iterdir()))

    with mock.patch.object(tags_module.shutil, "copyfileobj", watching_copy):
        result = place_in(out, src, NAME)
    assert seen and all(not any(n.endswith(".mp3") for n in names) for names in seen)
    assert all(len(names) == 1 and names[0].startswith(".trackprep-")
               and names[0].endswith(".tmp") for names in seen)
    assert [q.name for q in out.iterdir()] == [result.name]


def test_place_in_failure_mid_copy_leaves_nothing_in_the_folder(tmp_path, make_mp3):
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    out = tmp_path / "out"

    def half_then_fail(inp, outp, *args, **kwargs):
        outp.write(inp.read(1000))
        raise OSError("the drive went away")

    with mock.patch.object(tags_module.shutil, "copyfileobj", half_then_fail):
        with pytest.raises(OSError):
            place_in(out, src, NAME)
    assert list(out.iterdir()) == []
    assert src.read_bytes() == data


def _no_hard_links(*args, **kwargs):
    raise OSError(1, "Operation not permitted")  # what a Windows drive in WSL can answer


def test_place_in_without_hard_links_files_the_track(tmp_path, make_mp3):
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    out = tmp_path / "out"
    with mock.patch.object(tags_module.os, "link", _no_hard_links):
        result = place_in(out, src, NAME)
    assert result == out / "A - B (C Remix).mp3"
    assert result.read_bytes() == data
    assert not src.exists()
    assert _hidden(out) == []


def test_place_in_without_hard_links_never_overwrites(tmp_path, make_mp3):
    out = tmp_path / "out"
    out.mkdir()
    (out / "A - B (C Remix).mp3").write_bytes(b"do not touch")
    with mock.patch.object(tags_module.os, "link", _no_hard_links):
        second = place_in(out, make_mp3(name="1.mp3"), NAME)
        third = place_in(out, make_mp3(name="2.mp3"), NAME)
    assert (out / "A - B (C Remix).mp3").read_bytes() == b"do not touch"
    assert second.name == "A - B (C Remix) (2).mp3"
    assert third.name == "A - B (C Remix) (3).mp3"
    assert _hidden(out) == []


@pytest.mark.parametrize("hard_links", [True, False])
def test_place_in_another_writer_taking_the_name_first_wins_it(tmp_path, make_mp3, hard_links):
    """Between our copy finishing and our claim, another writer files a track under the same
    name. Ours goes to (2) and theirs is untouched."""
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    out = tmp_path / "out"
    real_link = tags_module.os.link
    raced = []

    def racing_link(a, b, *args, **kwargs):
        if not raced:
            raced.append(b)
            Path(b).write_bytes(b"the other writer's track")
        if not hard_links:
            raise OSError(1, "Operation not permitted")
        return real_link(a, b, *args, **kwargs)

    with mock.patch.object(tags_module.os, "link", racing_link):
        result = place_in(out, src, NAME)
    assert (out / "A - B (C Remix).mp3").read_bytes() == b"the other writer's track"
    assert result == out / "A - B (C Remix) (2).mp3"
    assert result.read_bytes() == data
    assert _hidden(out) == []


def test_place_in_without_hard_links_a_failed_swap_leaves_no_placeholder(tmp_path, make_mp3):
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    out = tmp_path / "out"

    def locked(a, b):
        raise PermissionError(13, "in use")

    with mock.patch.object(tags_module.os, "link", _no_hard_links), \
         mock.patch.object(tags_module.os, "replace", locked):
        with pytest.raises(PermissionError):
            place_in(out, src, NAME)
    assert list(out.iterdir()) == []
    assert src.read_bytes() == data


def test_move_into_makes_the_new_copy_durable_before_removing_the_source(tmp_path):
    src = tmp_path / "notes.wav"
    src.write_bytes(b"the only copy")
    out = tmp_path / "Needs attention"
    events = []
    real_fsync_file, real_fsync_dir = tags_module.fsync_file, tags_module.fsync_dir
    real_unlink = tags_module.os.unlink

    def fsync_file(path):
        events.append(("fsync file", Path(path).parent))
        real_fsync_file(path)

    def fsync_dir(folder):
        events.append(("fsync folder", Path(folder)))
        real_fsync_dir(folder)

    def unlink(path, *args, **kwargs):
        if Path(path) == src:
            events.append(("remove source", src))
        return real_unlink(path, *args, **kwargs)

    with mock.patch.object(tags_module, "fsync_file", fsync_file), \
         mock.patch.object(tags_module, "fsync_dir", fsync_dir), \
         mock.patch.object(tags_module.os, "unlink", unlink):
        result = move_into(out, src)
    assert result.read_bytes() == b"the only copy"
    removed = events.index(("remove source", src))
    assert ("fsync file", out) in events[:removed]
    assert ("fsync folder", out) in events[:removed]


def test_place_in_failed_copy_leaves_source_and_no_partial(tmp_path, make_mp3):
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    out = tmp_path / "out"

    def boom(*args, **kwargs):
        raise OSError("disk full")

    with mock.patch.object(tags_module.shutil, "copyfileobj", boom):
        with pytest.raises(OSError):
            place_in(out, src, NAME)
    assert src.read_bytes() == data
    assert list(out.iterdir()) == []


def test_place_in_file_already_at_its_name_stays(tmp_path, make_mp3):
    out = tmp_path / "out"
    first = place_in(out, make_mp3(name="1.mp3"), NAME)
    again = place_in(out, first, NAME)
    assert again == first and first.exists()
    assert [p.name for p in out.iterdir()] == ["A - B (C Remix).mp3"]


def test_place_in_counter_fits_windows_name_limit(tmp_path, make_mp3):
    name = TrackName("A", "x" * 300, None)
    out = tmp_path / "out"
    first = place_in(out, make_mp3(name="1.mp3"), name)
    second = place_in(out, make_mp3(name="2.mp3"), name)
    assert len(first.name) == 255
    assert len(second.name) <= 255 and second.name.endswith("x (2).mp3")


# --- copy_into / move_into -------------------------------------------------------

def test_copy_into_keeps_name_and_source(tmp_path):
    src = tmp_path / "in" / "My Song.mp3"
    src.parent.mkdir()
    src.write_bytes(b"audio")
    result = copy_into(tmp_path / "Originals", src)
    assert result == tmp_path / "Originals" / "My Song.mp3"
    assert result.read_bytes() == b"audio"
    assert src.read_bytes() == b"audio"


def test_copy_into_never_overwrites_a_different_file(tmp_path):
    out = tmp_path / "Originals"
    out.mkdir()
    (out / "My Song.mp3").write_bytes(b"older")
    (out / "My Song (2).mp3").write_bytes(b"older 2")
    src = tmp_path / "My Song.mp3"
    src.write_bytes(b"newer")
    result = copy_into(out, src)
    assert result.name == "My Song (3).mp3" and result.read_bytes() == b"newer"
    assert (out / "My Song.mp3").read_bytes() == b"older"
    assert (out / "My Song (2).mp3").read_bytes() == b"older 2"


def test_move_into_keeps_any_extension_and_removes_source(tmp_path):
    out = tmp_path / "Needs attention"
    out.mkdir()
    (out / "notes.wav").write_bytes(b"older")
    src = tmp_path / "notes.wav"
    src.write_bytes(b"newer")
    result = move_into(out, src)
    assert result.name == "notes (2).wav" and result.read_bytes() == b"newer"
    assert not src.exists()


def test_move_into_failed_copy_leaves_source_and_no_partial(tmp_path):
    src = tmp_path / "a.mp3"
    src.write_bytes(b"audio")
    out = tmp_path / "out"

    def boom(*args, **kwargs):
        raise OSError("disk full")

    with mock.patch.object(tags_module.shutil, "copyfileobj", boom):
        with pytest.raises(OSError):
            move_into(out, src)
    assert src.read_bytes() == b"audio"
    assert list(out.iterdir()) == []


def _unlink_fails_for(src):
    """An os.unlink that refuses to delete `src` (held open elsewhere) and deletes anything else."""
    real = tags_module.os.unlink

    def unlink(path, *args, **kwargs):
        if str(path) == str(src):
            raise PermissionError(13, "The process cannot access the file")
        return real(path, *args, **kwargs)

    return unlink


def test_move_into_undoes_the_copy_when_source_cannot_be_removed(tmp_path):
    src = tmp_path / "a.mp3"
    src.write_bytes(b"audio")
    out = tmp_path / "out"
    with mock.patch.object(tags_module.os, "unlink", _unlink_fails_for(src)):
        with pytest.raises(PermissionError):
            move_into(out, src)
    assert list(out.iterdir()) == []
    assert src.read_bytes() == b"audio"


def test_place_in_undoes_the_copy_when_source_cannot_be_removed(tmp_path, make_mp3):
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    out = tmp_path / "out"
    with mock.patch.object(tags_module.os, "unlink", _unlink_fails_for(src)):
        with pytest.raises(PermissionError):
            place_in(out, src, NAME)
    assert list(out.iterdir()) == []
    assert src.read_bytes() == data


def _temp_name_will_not_go(real_unlink):
    """An os.unlink that refuses to delete the tool's hidden temp files and deletes anything else."""

    def unlink(path, *args, **kwargs):
        if Path(path).name.startswith(".trackprep-"):
            raise PermissionError(13, "The process cannot access the file")
        return real_unlink(path, *args, **kwargs)

    return unlink


def test_place_in_counts_a_claimed_name_as_filed_when_the_temp_name_will_not_go(
        tmp_path, make_mp3, caplog):
    src = make_mp3(name="1.mp3")
    data = src.read_bytes()
    out = tmp_path / "out"
    with mock.patch.object(tags_module.os, "unlink", _temp_name_will_not_go(tags_module.os.unlink)):
        dest = place_in(out, src, NAME)
    assert dest == out / "A - B (C Remix).mp3"
    assert dest.read_bytes() == data
    assert not src.exists()
    assert sorted(p.name for p in out.iterdir() if p.suffix == ".mp3") == [dest.name]
    assert "temp" in caplog.text.lower()


# --- the recorded gain shift ---------------------------------------------------------------

def _gain_steps_frame(path):
    frame = ID3(path).get("TXXX:TRACKPREP_GAIN_STEPS")
    return None if frame is None else frame.text


def test_gain_steps_are_written_as_a_txxx_frame(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=-3)
    assert _gain_steps_frame(p) == ["-3"]


def test_gain_steps_frame_accumulates(make_mp3):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=-2)
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=-2)
    assert _gain_steps_frame(p) == ["-4"]
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=5)
    assert _gain_steps_frame(p) == ["1"]


@pytest.mark.parametrize("gain_steps", [None, 0])
def test_no_gain_steps_leaves_the_frame_alone(make_mp3, gain_steps):
    fresh = make_mp3(name="fresh.mp3")
    write_tags(fresh, NAME, ["chill"], 5, 120.0, None, gain_steps=gain_steps)
    assert _gain_steps_frame(fresh) is None
    leveled = make_mp3(name="leveled.mp3")
    write_tags(leveled, NAME, ["chill"], 5, 120.0, None, gain_steps=-2)
    write_tags(leveled, NAME, ["fresh"], 6, 120.0, None, gain_steps=gain_steps)
    assert _gain_steps_frame(leveled) == ["-2"]


@pytest.mark.parametrize("version", [3, 4])
def test_write_moods_never_touches_the_gain_steps_frame(make_mp3, version):
    p = make_mp3()
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=-2)
    if version == 3:
        tags = ID3(p)
        tags.save(p, v2_version=3)
    before = ID3(p, translate=False)["TXXX:TRACKPREP_GAIN_STEPS"]
    write_moods(p, ["fresh"], 8, artwork=_jpeg())
    after = ID3(p, translate=False)["TXXX:TRACKPREP_GAIN_STEPS"]
    assert after == before and after.text == ["-2"]


# --- ReplayGain values follow the gain shift -------------------------------------------------

_RG = {
    "REPLAYGAIN_TRACK_GAIN": "-6.50 dB",
    "replaygain_album_gain": "-7.25 dB",  # descriptions match whatever their case
    "REPLAYGAIN_TRACK_PEAK": "0.988525",
    "REPLAYGAIN_ALBUM_PEAK": "1.000000",
}


def _with_replaygain(make_mp3, values=None):
    p = make_mp3()
    _add(p, *[TXXX(encoding=3, desc=d, text=[v]) for d, v in (values or _RG).items()])
    return p


def _rg(path):
    return {f.desc: f.text[0] for f in ID3(path).getall("TXXX") if f.desc != "TRACKPREP_GAIN_STEPS"}


def _number(text):
    return float(text.split()[0])


def test_replaygain_follows_the_gain_shift(make_mp3):
    p = _with_replaygain(make_mp3)
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=-4)
    rg = _rg(p)
    assert rg["REPLAYGAIN_TRACK_GAIN"] == "-0.50 dB"  # raised by 6.00 dB
    assert rg["replaygain_album_gain"] == "-1.25 dB"
    assert _number(rg["REPLAYGAIN_TRACK_PEAK"]) == pytest.approx(0.988525 / 2, rel=0.003)
    assert _number(rg["REPLAYGAIN_ALBUM_PEAK"]) == pytest.approx(0.5, rel=0.003)
    assert rg["REPLAYGAIN_ALBUM_PEAK"] == f"{10 ** (-6 / 20):.6f}"
    assert len(rg["REPLAYGAIN_TRACK_PEAK"].split(".")[1]) == 6


def test_a_replaygain_gain_that_goes_positive_keeps_its_style(make_mp3):
    p = _with_replaygain(make_mp3, {"REPLAYGAIN_TRACK_GAIN": "-2.00 dB"})
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=-4)
    assert _rg(p)["REPLAYGAIN_TRACK_GAIN"] == "+4.00 dB"


def test_an_unparseable_replaygain_value_is_left_alone(make_mp3, caplog):
    p = _with_replaygain(make_mp3, {**_RG, "REPLAYGAIN_TRACK_GAIN": "loud-ish",
                                    "REPLAYGAIN_TRACK_PEAK": "n/a"})
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=-4)
    rg = _rg(p)
    assert rg["REPLAYGAIN_TRACK_GAIN"] == "loud-ish"
    assert rg["REPLAYGAIN_TRACK_PEAK"] == "n/a"
    assert rg["replaygain_album_gain"] == "-1.25 dB"  # the readable ones still change
    assert "REPLAYGAIN_TRACK_GAIN" in caplog.text and "REPLAYGAIN_TRACK_PEAK" in caplog.text


@pytest.mark.parametrize("gain_steps", [None, 0])
def test_replaygain_is_unchanged_without_a_gain_shift(make_mp3, gain_steps):
    p = _with_replaygain(make_mp3)
    write_tags(p, NAME, ["chill"], 5, 120.0, None, gain_steps=gain_steps)
    assert _rg(p) == _RG


def test_write_moods_leaves_replaygain_unchanged(make_mp3):
    p = _with_replaygain(make_mp3)
    write_moods(p, ["fresh"], 8)
    assert _rg(p) == _RG


# --- the start marker, kept with the file (R107) -------------------------------------------

def _audio(path):
    """The file's bytes after its ID3 tag: the music itself."""
    data = Path(path).read_bytes()
    try:
        return data[ID3(path).size:]
    except mutagen.id3.ID3NoHeaderError:
        return data


def test_the_start_marker_round_trips_and_only_its_frame_changes(make_mp3):
    p = make_mp3(seconds=20)
    tags = ID3(p)
    tags.add(TIT2(encoding=3, text=["Keep me"]))
    tags.add(GEOB(encoding=0, mime="application/octet-stream", desc="Serato Markers2", data=b"\x01\x01abc"))
    tags.save(p)
    audio = _audio(p)
    assert tags_module.read_start(p) is None
    assert tags_module.write_start(p, 12.3456) is True
    assert tags_module.read_start(p) == 12.346
    after = ID3(p)
    assert str(after["TIT2"]) == "Keep me" and after["GEOB:Serato Markers2"].data == b"\x01\x01abc"
    assert after["TXXX:TRACKPREP_START"].text == ["12.346"]
    assert _audio(p) == audio  # never the music


def test_writing_the_same_start_again_does_not_touch_the_file(make_mp3):
    p = make_mp3(seconds=20)
    assert tags_module.write_start(p, 4.0) is True
    before = p.read_bytes(), p.stat().st_mtime_ns
    assert tags_module.write_start(p, 4.0) is False and tags_module.write_start(p, 4.0004) is False
    assert (p.read_bytes(), p.stat().st_mtime_ns) == before
    assert tags_module.write_start(p, 4.5) is True and tags_module.read_start(p) == 4.5


def test_the_start_marker_keeps_an_older_tag_at_its_own_version(make_mp3):
    p = make_mp3(seconds=20)
    tags = ID3(p)
    tags.add(TIT2(encoding=3, text=["Old tag"]))
    tags.save(p, v2_version=3)
    tags_module.write_start(p, 2.0)
    assert ID3(p, translate=False).version[:2] == (2, 3)
    assert tags_module.read_start(p) == 2.0 and str(ID3(p)["TIT2"]) == "Old tag"


def test_a_file_with_no_tag_can_take_the_start_marker(make_mp3):
    p = make_mp3(seconds=20)
    ID3(p).delete(p)
    assert tags_module.read_start(p) is None
    assert tags_module.write_start(p, 0.0) is True and tags_module.read_start(p) == 0.0


@pytest.mark.parametrize("text", ["", "soon", "-3.0", "nan", "inf"])
def test_a_start_marker_that_makes_no_sense_reads_as_none(make_mp3, text):
    p = make_mp3(seconds=20)
    tags = ID3(p)
    tags.add(TXXX(encoding=3, desc="TRACKPREP_START", text=[text]))
    tags.save(p)
    assert tags_module.read_start(p) is None


@pytest.mark.parametrize("seconds", [-1.0, float("nan"), float("inf")])
def test_a_start_that_makes_no_sense_is_not_written(make_mp3, seconds):
    p = make_mp3(seconds=20)
    before = p.read_bytes()
    with pytest.raises(ValueError):
        tags_module.write_start(p, seconds)
    assert p.read_bytes() == before


def test_a_failed_save_beside_a_read_only_file_leaves_no_copy_behind(tmp_path):
    """copy2 carries the read-only flag onto the working copy, and Windows will not delete
    a read-only file: the cleanup has to clear the flag first."""
    import os
    import stat
    from trackprep.atomic import save_atomically
    target = tmp_path / "track.mp3"
    target.write_bytes(b"music")
    os.chmod(target, stat.S_IREAD)

    def save(copy):
        raise OSError("cannot write here")

    try:
        with pytest.raises(OSError):
            save_atomically(target, save)
        assert [p.name for p in tmp_path.iterdir()] == ["track.mp3"]
        assert target.read_bytes() == b"music"
    finally:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
