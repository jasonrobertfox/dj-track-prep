import base64
import io
import os
import struct
from pathlib import Path

import pytest
from mutagen.id3 import APIC, COMM, GEOB, ID3, TCON, TDAT, TDRC, TIT2, TPE1, TYER, PictureType
from PIL import Image
from serato_tools.crate import Crate
from serato_tools.track_cues_v1 import TrackCuesV1
from serato_tools.track_cues_v2 import TrackCuesV2

from trackprep import serato as serato_module
from trackprep.models import Cue
from trackprep.serato import (
    OldMarkersOnly,
    add_to_set_bucket_crate,
    crate_paths,
    cue_pads,
    empty_pads,
    fill_empty_pads,
    has_cues,
    read_cues,
    write_cues,
)

V2 = TrackCuesV2


# --- helpers that build Serato frames the way Serato would ---------------------

def _cue_entry(index: int, ms: int, name: str = "", color: str = "CC0000") -> V2.CueEntry:
    return V2.CueEntry(b"\x00", index, ms, b"\x00", bytes.fromhex(color), b"\x00\x00", name)


def _loop_entry(index: int, start_ms: int, end_ms: int, name: str = "") -> V2.LoopEntry:
    return V2.LoopEntry(b"\x00", index, start_ms, end_ms, b"\xff\xff\xff\xff",
                        b"\x00\x27\xaa\xe1", 0, False, name)


def _markers2_bytes(entries) -> bytes:
    """Encode entries as a Serato Markers2 frame payload."""
    payload = b"\x01\x01"
    for e in entries:
        data = e.dump()
        payload += e.NAME.encode() + b"\x00" + struct.pack(">I", len(data)) + data
    payload += b"\x00"
    b64 = base64.b64encode(payload).replace(b"=", b"A")
    return (b"\x01\x01" + b64).ljust(470, b"\x00")


def _markers1_bytes(cue_ms: int | None) -> bytes:
    """A Serato Markers_ frame: 5 cue slots then 9 loop slots, first cue set if cue_ms given.

    Built by hand: serato-tools cannot encode an entry with an unset position.
    """
    def enc(b3: bytes) -> bytes:  # Serato's 3-in-4 byte encoding
        a, b, c = b3
        return bytes([a >> 5, ((b >> 6) | (a << 2)) & 0x7F, ((c >> 7) | (b << 1)) & 0x7F, c & 0x7F])

    unset = b"\x7f" + b"\x7f" * 4
    entries = []
    for i in range(14):
        kind = 1 if i < 5 else 3
        if i == 0 and cue_ms is not None:
            start = b"\x00" + enc(struct.pack(">I", cue_ms)[1:])
            color = enc(b"\xcc\x00\x00")
        else:
            start, color = unset, b"\x00" * 4
        entries.append(start + unset + b"\x00\x7f\x7f\x7f\x7f\x7f" + color + bytes([kind, 0]))
    return b"\x02\x05" + struct.pack(">I", len(entries)) + b"".join(entries) + enc(b"\xff\xff\xff")


def _add_geob(path: Path, key: str, data: bytes) -> None:
    t = ID3(path)
    t.add(GEOB(encoding=0, mime="application/octet-stream", desc=key, data=data))
    t.save(path, v2_version=4)


def _v2_entries(path: Path):
    return TrackCuesV2(ID3(path)).entries


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 10, 200)).save(buf, "JPEG")
    return buf.getvalue()


# --- write / read --------------------------------------------------------------

def test_write_then_read_round_trips(make_mp3):
    p = make_mp3(seconds=240)
    cues = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 64.0, "Drop", "#CC0000"), Cue(8, 222.0, "End", "#8800CC")]
    assert write_cues(p, cues) is True
    assert read_cues(p) == cues


def test_existing_cues_are_never_overwritten(make_mp3):
    p = make_mp3(seconds=240)
    write_cues(p, [Cue(1, 10.0, "Mine", "#CC0000")])
    before = p.read_bytes()
    assert write_cues(p, [Cue(1, 0.0, "Start", "#CCCCCC")]) is False
    assert read_cues(p) == [Cue(1, 10.0, "Mine", "#CC0000")]
    assert p.read_bytes() == before


def test_default_cannot_overwrite_cues_on_other_pads(make_mp3):
    p = make_mp3(seconds=240)
    write_cues(p, [Cue(5, 10.0, "Mine", "#CC0000")])
    assert write_cues(p, [Cue(1, 0.0, "Start", "#CCCCCC")]) is False
    assert read_cues(p) == [Cue(5, 10.0, "Mine", "#CC0000")]


def test_replace_true_swaps_out_existing_cues(make_mp3):
    p = make_mp3(seconds=240)
    write_cues(p, [Cue(1, 10.0, "Mine", "#CC0000"), Cue(7, 99.0, "Old", "#00CCCC")])
    new = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 64.0, "Drop", "#CC0000")]
    assert write_cues(p, new, replace=True) is True
    assert read_cues(p) == new


def test_replace_true_on_file_without_cues_writes(make_mp3):
    p = make_mp3(seconds=60)
    assert write_cues(p, [Cue(3, 1.5, "A", "#0000CC")], replace=True) is True
    assert read_cues(p) == [Cue(3, 1.5, "A", "#0000CC")]


def test_pad_number_maps_to_serato_index(make_mp3):
    p = make_mp3(seconds=60)
    write_cues(p, [Cue(1, 1.0, "One", "#CC0000"), Cue(8, 2.0, "Eight", "#8800CC")])
    indexes = {e.name: e.index for e in _v2_entries(p) if isinstance(e, V2.CueEntry)}
    assert indexes == {"One": 0, "Eight": 7}


def test_positions_stored_in_whole_milliseconds(make_mp3):
    p = make_mp3(seconds=120)
    write_cues(p, [Cue(1, 64.0004, "Drop", "#CC0000")])
    [entry] = [e for e in _v2_entries(p) if isinstance(e, V2.CueEntry)]
    assert entry.position == 64000
    [cue] = read_cues(p)
    assert abs(cue.seconds - 64.0004) < 0.001


def test_color_comes_back_upper_case(make_mp3):
    p = make_mp3(seconds=60)
    write_cues(p, [Cue(1, 1.0, "x", "#cc00cc")])
    assert read_cues(p)[0].color == "#CC00CC"


def test_non_ascii_names_round_trip(make_mp3):
    p = make_mp3(seconds=60)
    cues = [Cue(1, 1.0, "Café ドロップ", "#CC0000")]
    write_cues(p, cues)
    assert read_cues(p) == cues


def test_the_start_marker_is_not_written_as_a_hot_cue(make_mp3):
    """Pad 0 is the start marker (R106): it never takes a pad. It goes into the file as a
    plain tag in the same save (R107)."""
    from trackprep.tags import read_start
    p = make_mp3(seconds=60)
    write_cues(p, [Cue(0, 0.5, "Start", "#CCCCCC"), Cue(1, 16.0, "Drop", "#CC0000")])
    assert read_cues(p) == [Cue(1, 16.0, "Drop", "#CC0000")]
    assert read_start(p) == 0.5


def test_cues_written_without_a_start_leave_the_start_marker_as_it_was(make_mp3):
    from trackprep.tags import read_start, write_start
    p = make_mp3(seconds=60)
    write_start(p, 3.25)
    write_cues(p, [Cue(1, 16.0, "Drop", "#CC0000")])
    assert read_start(p) == 3.25
    write_cues(p, [Cue(0, 9.0, "Start", "#CCCCCC"), Cue(1, 20.0, "Drop", "#CC0000")])  # has cues: refused
    assert read_start(p) == 3.25 and read_cues(p) == [Cue(1, 16.0, "Drop", "#CC0000")]


@pytest.mark.parametrize("bad", [Cue(-1, 1.0, "x", "#CC0000"), Cue(9, 1.0, "x", "#CC0000"),
                                 Cue(1, 1.0, "x", "CC0000"), Cue(1, -1.0, "x", "#CC0000")])
def test_invalid_cues_are_rejected_without_writing(make_mp3, bad):
    p = make_mp3(seconds=60)
    before = p.read_bytes()
    with pytest.raises(ValueError):
        write_cues(p, [bad])
    assert p.read_bytes() == before


def test_file_without_id3_tag(make_mp3):
    p = make_mp3(seconds=30)
    ID3(p).delete(p)
    assert has_cues(p) is False and read_cues(p) == []
    assert write_cues(p, [Cue(1, 1.0, "x", "#CC0000")]) is True
    assert read_cues(p) == [Cue(1, 1.0, "x", "#CC0000")]


# --- has_cues ------------------------------------------------------------------

def test_has_cues_false_on_clean_file(make_mp3):
    assert has_cues(make_mp3(seconds=30)) is False


def test_has_cues_true_after_write(make_mp3):
    p = make_mp3(seconds=30)
    write_cues(p, [Cue(4, 3.0, "x", "#CCCC00")])
    assert has_cues(p) is True


def test_has_cues_sees_cues_written_by_serato(make_mp3):
    p = make_mp3(seconds=30)
    _add_geob(p, "Serato Markers2", _markers2_bytes([_cue_entry(2, 5000, "Hand set")]))
    assert has_cues(p) is True
    assert read_cues(p) == [Cue(3, 5.0, "Hand set", "#CC0000")]


def test_markers2_with_only_loops_and_color_has_no_cues(make_mp3):
    p = make_mp3(seconds=30)
    _add_geob(p, "Serato Markers2", _markers2_bytes(
        [V2.ColorEntry(b"\x00", b"\xff\x99\x99"), _loop_entry(0, 1000, 3000)]))
    assert has_cues(p) is False


def test_has_cues_sees_cues_in_old_markers_frame(make_mp3):
    p = make_mp3(seconds=30)
    _add_geob(p, "Serato Markers_", _markers1_bytes(cue_ms=7000))
    assert has_cues(p) is True
    assert write_cues(p, [Cue(1, 0.0, "Start", "#CCCCCC")]) is False


def test_old_markers_frame_with_empty_slots_has_no_cues(make_mp3):
    p = make_mp3(seconds=30)
    _add_geob(p, "Serato Markers_", _markers1_bytes(cue_ms=None))
    assert has_cues(p) is False


def test_replace_clears_cues_in_old_markers_frame(make_mp3):
    p = make_mp3(seconds=30)
    _add_geob(p, "Serato Markers_", _markers1_bytes(cue_ms=7000))
    assert write_cues(p, [Cue(2, 1.0, "New", "#CC0000")], replace=True) is True
    assert read_cues(p) == [Cue(2, 1.0, "New", "#CC0000")]
    old = TrackCuesV1(ID3(p))
    entries = [e for e in old.entries if type(e) is TrackCuesV1.Entry]
    assert len(entries) == 14
    assert not any(e.start_position_set for e in entries if e.type == TrackCuesV1.EntryType.CUE)


# --- filling only the empty pads --------------------------------------------------

SAVED = [Cue(n, n * 10.0, f"Saved {n}", "#CC0000") for n in range(1, 9)]


def _serato_file_with_cue_on_pad_2(make_mp3):
    """Cues as Serato wrote them: a track color, a hand-set cue on pad 2, a saved loop."""
    p = make_mp3(seconds=120)
    color = V2.ColorEntry(b"\x00", bytes.fromhex("FF0000"))
    _add_geob(p, "Serato Markers2", _markers2_bytes(
        [color, _cue_entry(1, 33_333, "Mine", "0000CC"), _loop_entry(0, 1000, 5000, "L")]))
    return p


def test_empty_pads_lists_the_saved_cues_whose_pad_is_free(make_mp3):
    p = _serato_file_with_cue_on_pad_2(make_mp3)
    assert [c.pad for c in empty_pads(p, SAVED)] == [1, 3, 4, 5, 6, 7, 8]


def test_fill_keeps_a_hand_set_cue_and_fills_the_other_pads(make_mp3):
    p = _serato_file_with_cue_on_pad_2(make_mp3)
    [hand_set] = [e for e in _v2_entries(p) if isinstance(e, V2.CueEntry)]
    assert fill_empty_pads(p, SAVED) == [1, 3, 4, 5, 6, 7, 8]
    cues = read_cues(p)
    assert cues == [SAVED[0], Cue(2, 33.333, "Mine", "#0000CC"), *SAVED[2:]]
    entries = _v2_entries(p)
    [kept] = [e for e in entries if isinstance(e, V2.CueEntry) and e.index == 1]
    assert kept.dump() == hand_set.dump()  # byte for byte
    assert isinstance(entries[0], V2.ColorEntry)
    assert any(isinstance(e, V2.LoopEntry) and e.name == "L" for e in entries)


def test_fill_on_a_file_with_every_saved_pad_set_writes_nothing(make_mp3):
    p = make_mp3(seconds=120)
    write_cues(p, SAVED[:3])
    before = p.read_bytes()
    assert fill_empty_pads(p, SAVED[:3]) == []
    assert p.read_bytes() == before


def test_fill_on_a_file_without_cues_writes_them_all(make_mp3):
    p = make_mp3(seconds=120)
    assert fill_empty_pads(p, SAVED) == list(range(1, 9))
    assert read_cues(p) == SAVED


def test_fill_leaves_the_older_marker_frame_alone(make_mp3):
    p = _serato_file_with_cue_on_pad_2(make_mp3)
    old = _markers1_bytes(cue_ms=33_333)
    _add_geob(p, "Serato Markers_", old)
    fill_empty_pads(p, SAVED)
    assert ID3(p)["GEOB:Serato Markers_"].data == old


def test_cues_only_in_the_older_marker_frame_are_refused_untouched(make_mp3):
    p = make_mp3(seconds=120)
    _add_geob(p, "Serato Markers_", _markers1_bytes(cue_ms=7000))
    before = p.read_bytes()
    with pytest.raises(OldMarkersOnly):
        empty_pads(p, SAVED)
    with pytest.raises(OldMarkersOnly):
        fill_empty_pads(p, SAVED)
    assert p.read_bytes() == before


def test_fill_treats_a_pad_set_only_in_the_older_frame_as_taken(make_mp3):
    # Pad 2 is set in the newer frame, pad 1 only in the older one: both are taken.
    p = _serato_file_with_cue_on_pad_2(make_mp3)
    _add_geob(p, "Serato Markers_", _markers1_bytes(cue_ms=7000))
    assert [c.pad for c in empty_pads(p, SAVED)] == [3, 4, 5, 6, 7, 8]
    assert fill_empty_pads(p, SAVED) == [3, 4, 5, 6, 7, 8]
    assert 1 not in [c.pad for c in read_cues(p)]
    assert cue_pads(p) == list(range(1, 9))


def test_cue_pads_lists_pads_with_a_cue_in_either_frame(make_mp3):
    p = _serato_file_with_cue_on_pad_2(make_mp3)
    assert cue_pads(p) == [2]
    q = make_mp3(seconds=30, name="old.mp3")
    _add_geob(q, "Serato Markers_", _markers1_bytes(cue_ms=7000))
    assert cue_pads(q) == [1]
    assert cue_pads(make_mp3(seconds=30, name="none.mp3")) == []


# --- everything else survives --------------------------------------------------

def test_other_frames_survive_a_cue_write(make_mp3):
    p = make_mp3(seconds=30)
    art = _jpeg()
    t = ID3(p)
    t.add(TIT2(encoding=3, text="Title"))
    t.add(TPE1(encoding=3, text="Artist"))
    t.add(TCON(encoding=3, text="chill, fresh"))
    t.add(COMM(encoding=3, lang="eng", desc="", text="E4"))
    t.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.COVER_FRONT, desc="", data=art))
    t.add(GEOB(encoding=0, mime="application/octet-stream", desc="Serato BeatGrid", data=b"\x01\x00grid"))
    t.add(GEOB(encoding=0, mime="application/octet-stream", desc="Serato Overview", data=b"\x01\x05over"))
    t.save(p, v2_version=4)
    before = {k: v for k, v in ID3(p).items() if k != "GEOB:Serato Markers2"}

    assert write_cues(p, [Cue(1, 1.0, "x", "#CC0000")]) is True

    after = ID3(p)
    for key, frame in before.items():
        assert after[key] == frame, key
    assert after["GEOB:Serato BeatGrid"].data == b"\x01\x00grid"
    assert after["GEOB:Serato Overview"].data == b"\x01\x05over"
    assert after.getall("APIC")[0].data == art


def _frames(path: Path) -> dict:
    """Every ID3 frame as stored, without mutagen translating v2.3 frames to v2.4."""
    return dict(ID3(path, translate=False).items())


@pytest.mark.parametrize("version", [3, 4])
def test_cue_write_changes_only_serato_cue_frames(make_mp3, version):
    p = make_mp3(seconds=30)
    t = ID3(p)
    t.add(TIT2(encoding=1, text="Title"))
    t.add(TPE1(encoding=1, text="Artist"))
    t.add(COMM(encoding=1, lang="eng", desc="", text="E4"))
    t.add(GEOB(encoding=0, mime="application/octet-stream", desc="Serato Analysis", data=b"\x02\x01"))
    if version == 3:
        t.update_to_v23()
        t.add(TYER(encoding=1, text="1999"))
        t.add(TDAT(encoding=1, text="1503"))
    else:
        t.add(TDRC(encoding=3, text="1999-03-15"))
    t.save(p, v2_version=version)
    before = _frames(p)
    assert ID3(p, translate=False).version[:2] == (2, version)

    assert write_cues(p, [Cue(1, 1.0, "x", "#CC0000")]) is True

    after = _frames(p)
    assert ID3(p, translate=False).version[:2] == (2, version)
    assert set(after) == set(before) | {"GEOB:Serato Markers2"}
    for key, frame in before.items():
        assert after[key] == frame, key


def test_id3_v22_file_is_refused_untouched(make_mp3, tmp_path):
    p = make_mp3(seconds=5)
    # Minimal ID3v2.2 tag (TT2 frame) in front of the audio; mutagen cannot write v2.2.
    frame = b"TT2" + (6).to_bytes(3, "big") + b"\x00Title"
    header = b"ID3\x02\x00\x00" + bytes([0, 0, 0, len(frame)])
    audio = p.read_bytes()
    audio = audio[10 + int.from_bytes(bytes(b & 0x7F for b in audio[6:10]), "big"):] if audio[:3] == b"ID3" else audio
    p.write_bytes(header + frame + audio)
    before = p.read_bytes()
    with pytest.raises(ValueError):
        write_cues(p, [Cue(1, 1.0, "x", "#CC0000")])
    assert p.read_bytes() == before


# --- all-or-nothing save --------------------------------------------------------

def test_failure_during_save_leaves_original_and_no_temp_file(make_mp3, monkeypatch):
    p = make_mp3(seconds=30)
    before = p.read_bytes()
    listing = sorted(p.parent.iterdir())

    def broken_save(self, filething=None, **kwargs):
        target = filething if filething is not None else self.filename
        with open(target, "r+b") as f:  # half-written file, then the disk fills
            f.truncate(100)
        raise OSError("No space left on device")

    monkeypatch.setattr(serato_module.MP3, "save", broken_save)
    with pytest.raises(OSError):
        write_cues(p, [Cue(1, 1.0, "x", "#CC0000")])
    assert p.read_bytes() == before
    assert sorted(p.parent.iterdir()) == listing


def test_failure_before_replace_leaves_original_and_no_temp_file(make_mp3, monkeypatch):
    p = make_mp3(seconds=30)
    before = p.read_bytes()
    listing = sorted(p.parent.iterdir())

    def broken_fsync(fd):
        raise OSError("I/O error")

    monkeypatch.setattr(serato_module.os, "fsync", broken_fsync)
    with pytest.raises(OSError):
        write_cues(p, [Cue(1, 1.0, "x", "#CC0000")])
    assert p.read_bytes() == before
    assert sorted(p.parent.iterdir()) == listing


def test_temp_file_is_beside_target_and_not_named_mp3(make_mp3, monkeypatch):
    p = make_mp3(seconds=30)
    seen = []
    real_replace = os.replace

    def spy(src, dst):
        seen.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(serato_module.os, "replace", spy)
    write_cues(p, [Cue(1, 1.0, "x", "#CC0000")])
    [(src, dst)] = seen
    assert dst == p and src.parent == p.parent
    assert src.name.startswith(".trackprep-") and src.name.endswith(".tmp")
    assert p.name not in src.name  # fixed short name, so long track names still fit
    assert sorted(q.name for q in p.parent.iterdir()) == [p.name]


def test_cues_write_into_file_with_name_at_length_cap(make_mp3):
    from trackprep.titles import MAX_FILENAME_UNITS

    name = "a" * (MAX_FILENAME_UNITS - len(".mp3")) + ".mp3"
    p = make_mp3(seconds=10, name=name)
    assert len(p.name) == MAX_FILENAME_UNITS
    assert write_cues(p, [Cue(1, 1.0, "x", "#CC0000")]) is True
    assert read_cues(p) == [Cue(1, 1.0, "x", "#CC0000")]
    assert [q.name for q in p.parent.iterdir()] == [name]


# --- golden bytes (independent of serato-tools' encoder) ------------------------

# Markers2 entry for hot cue index 1 at 64000 ms, color CC0000, named "Drop", encoded by hand
# from the published Serato format: name, NUL, u32 length, then
# 00 | index | u32 position ms | 00 | RGB | 00 00 | UTF-8 name | NUL.
_GOLDEN_CUE = (b"CUE\x00" + bytes.fromhex("00000011")
               + bytes.fromhex("00 01 0000FA00 00 CC0000 0000") + b"Drop\x00")
# Frame for that one cue: version 01 01, base64 of (01 01 + entries) with "=" written as "A",
# NUL-padded to 470 bytes.
_GOLDEN_FRAME = (b"\x01\x01" + b"AQFDVUUAAAAAEQABAAD6AADMAAAAAERyb3AA").ljust(470, b"\x00")


def test_golden_frame_bytes_match_hand_encoding():
    assert base64.b64decode(_GOLDEN_FRAME[2:].rstrip(b"\x00")) == b"\x01\x01" + _GOLDEN_CUE


def test_read_cues_decodes_golden_frame(make_mp3):
    p = make_mp3(seconds=120)
    _add_geob(p, "Serato Markers2", _GOLDEN_FRAME)
    assert read_cues(p) == [Cue(2, 64.0, "Drop", "#CC0000")]


def test_write_cues_produces_golden_frame(make_mp3):
    p = make_mp3(seconds=120)
    write_cues(p, [Cue(2, 64.0, "Drop", "#CC0000")])
    assert ID3(p)["GEOB:Serato Markers2"].data == _GOLDEN_FRAME


def test_write_cues_wraps_base64_lines_like_serato(make_mp3):
    p = make_mp3(seconds=240)
    cues = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 64.0, "Drop", "#CC0000"), Cue(8, 222.0, "End", "#8800CC")]
    write_cues(p, cues)
    payload = b"\x01\x01"
    for c in cues:
        body = (b"\x00" + bytes([c.pad - 1]) + struct.pack(">I", round(c.seconds * 1000)) + b"\x00"
                + bytes.fromhex(c.color[1:]) + b"\x00\x00" + c.name.encode() + b"\x00")
        payload += b"CUE\x00" + struct.pack(">I", len(body)) + body
    b64 = base64.b64encode(payload).replace(b"=", b"A")
    wrapped = b"\n".join(b64[i:i + 72] for i in range(0, len(b64), 72))
    assert ID3(p)["GEOB:Serato Markers2"].data == (b"\x01\x01" + wrapped).ljust(470, b"\x00")


@pytest.mark.parametrize("replace", [False, True])
def test_loops_track_color_and_bpm_lock_survive(make_mp3, replace):
    p = make_mp3(seconds=30)
    color = V2.ColorEntry(b"\x00", b"\x99\xff\x99")
    loop = _loop_entry(0, 1000, 3000, "Loop A")
    lock = V2.BpmLockEntry(True)
    existing = [color, loop, lock]
    if replace:
        existing.insert(1, _cue_entry(0, 9000, "Old"))
    _add_geob(p, "Serato Markers2", _markers2_bytes(existing))

    assert write_cues(p, [Cue(2, 1.0, "New", "#CC0000")], replace=replace) is True

    entries = _v2_entries(p)
    assert [e.color for e in entries if isinstance(e, V2.ColorEntry)] == [b"\x99\xff\x99"]
    loops = [e for e in entries if isinstance(e, V2.LoopEntry)]
    assert [(lp.index, lp.startposition, lp.endposition, lp.name) for lp in loops] == [(0, 1000, 3000, "Loop A")]
    assert [e.enabled for e in entries if isinstance(e, V2.BpmLockEntry)] == [True]
    assert read_cues(p) == [Cue(2, 1.0, "New", "#CC0000")]


def test_unknown_markers2_entry_blocks_the_write(make_mp3):
    p = make_mp3(seconds=30)

    class Future(V2.Entry):
        NAME = "FUTURE"
        FIELDS = ("data",)

    _add_geob(p, "Serato Markers2", _markers2_bytes([Future(b"\x01\x02")]))
    before = p.read_bytes()
    with pytest.raises(ValueError):
        write_cues(p, [Cue(1, 1.0, "x", "#CC0000")])
    assert p.read_bytes() == before


# --- set bucket crate ----------------------------------------------------------

def test_folder_mode_does_not_touch_serato_folder(settings, make_mp3):
    settings.setbucket_mode = "folder"
    p = make_mp3(seconds=5)
    before = p.read_bytes()
    root_parent = settings.root.parent
    listing = sorted(root_parent.rglob("*"))
    add_to_set_bucket_crate(p, settings)
    assert sorted(root_parent.rglob("*")) == listing
    assert not any(part == "_Serato_" for q in root_parent.rglob("*") for part in q.parts)
    assert p.read_bytes() == before


def test_crate_mode_adds_track_to_set_bucket_crate(settings, make_mp3):
    settings.setbucket_mode = "crate"
    p = make_mp3(seconds=5)
    add_to_set_bucket_crate(p, settings)
    crate_file, entry = crate_paths(p, settings)
    assert crate_file.name == "Set Bucket.crate"
    assert crate_file.parent.name == "Subcrates" and crate_file.parent.parent.name == "_Serato_"
    assert crate_file.exists()
    assert Crate(str(crate_file)).tracks() == [entry]


def test_crate_mode_does_not_duplicate_and_keeps_other_tracks(settings, make_mp3):
    settings.setbucket_mode = "crate"
    a = make_mp3(seconds=5, name="a.mp3")
    b = make_mp3(seconds=5, name="b.mp3")
    add_to_set_bucket_crate(a, settings)
    add_to_set_bucket_crate(b, settings)
    add_to_set_bucket_crate(a, settings)
    crate_file, entry_a = crate_paths(a, settings)
    _, entry_b = crate_paths(b, settings)
    assert Crate(str(crate_file)).tracks() == [entry_a, entry_b]


def test_new_crates_do_not_share_state(tmp_path, settings, make_mp3):
    settings.setbucket_mode = "crate"
    a = make_mp3(seconds=5, name="a.mp3")
    add_to_set_bucket_crate(a, settings)
    other = Crate(str(tmp_path / "other" / "_Serato_" / "Subcrates" / "x.crate"))
    assert other.tracks() == []


def test_unknown_setbucket_mode_raises(settings, make_mp3):
    settings.setbucket_mode = "bogus"
    with pytest.raises(ValueError):
        add_to_set_bucket_crate(make_mp3(seconds=5), settings)


def test_crate_track_path_from_wsl_windows_drive(settings):
    settings.root = Path("/mnt/c/Users/jason/Music/TrackPrep")
    track = Path("/mnt/c/Users/jason/Music/TrackPrep/Set Bucket/A - B.mp3")
    crate_file, entry = crate_paths(track, settings)
    assert entry == "Users/jason/Music/TrackPrep/Set Bucket/A - B.mp3"
    assert crate_file == Path("/mnt/c/Users/jason/Music/_Serato_/Subcrates/Set Bucket.crate")


def test_crate_track_path_on_linux_path(settings):
    settings.root = Path("/home/u/Music/TrackPrep")
    _, entry = crate_paths(Path("/home/u/Music/TrackPrep/Set Bucket/x.mp3"), settings)
    assert entry == "home/u/Music/TrackPrep/Set Bucket/x.mp3"
