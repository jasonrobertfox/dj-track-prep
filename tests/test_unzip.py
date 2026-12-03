import io
import zipfile

import pytest
from mutagen.id3 import ID3
from PIL import Image

from trackprep import unzip
from trackprep.unzip import BAD_ZIP, NO_MUSIC, PASSWORD_ZIP, UnzipRefused, audio_names, unpack


@pytest.fixture
def inbox(tmp_path):
    folder = tmp_path / "intake"
    folder.mkdir()
    return folder


def _zip(inbox, entries, name="songs.zip"):
    """A zip in the intake folder holding `entries` (archive name -> bytes)."""
    path = inbox / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for arc, data in entries.items():
            z.writestr(arc, data)
    return path


def _jpeg():
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(out, "JPEG")
    return out.getvalue()


def _names(folder):
    return sorted(p.name for p in folder.iterdir())


def test_music_comes_out_and_the_zip_is_removed(inbox):
    z = _zip(inbox, {"a.mp3": b"AAAA", "b.mp3": b"BBBBBB"})
    placed = unpack(z, inbox)
    assert _names(inbox) == ["a.mp3", "b.mp3"]
    assert sorted(p.name for p in placed) == ["a.mp3", "b.mp3"]
    assert (inbox / "a.mp3").read_bytes() == b"AAAA"
    assert (inbox / "b.mp3").read_bytes() == b"BBBBBB"


def test_folders_inside_the_zip_are_flattened(inbox):
    unpack(_zip(inbox, {"Album/CD1/a.mp3": b"A", "Album/b.mp3": b"B"}), inbox)
    assert _names(inbox) == ["a.mp3", "b.mp3"]


def test_a_taken_name_gets_a_number_and_nothing_is_overwritten(inbox):
    (inbox / "a.mp3").write_bytes(b"MINE")
    unpack(_zip(inbox, {"a.mp3": b"NEW", "x/a.mp3": b"NEWER"}), inbox)
    assert _names(inbox) == ["a (2).mp3", "a (3).mp3", "a.mp3"]
    assert (inbox / "a.mp3").read_bytes() == b"MINE"
    assert {(inbox / "a (2).mp3").read_bytes(), (inbox / "a (3).mp3").read_bytes()} == {
        b"NEW", b"NEWER"}


def test_junk_and_other_files_go_with_the_zip(inbox):
    unpack(_zip(inbox, {"a.mp3": b"A", "__MACOSX/._a.mp3": b"x", ".DS_Store": b"x",
                        "notes.txt": b"x", "booklet.pdf": b"x", "Thumbs.db": b"x"}), inbox)
    assert _names(inbox) == ["a.mp3"]


def test_other_audio_and_nested_zips_are_kept(inbox):
    unpack(_zip(inbox, {"a.wav": b"W", "b.flac": b"F", "more.zip": b"Z"}), inbox)
    assert _names(inbox) == ["a.wav", "b.flac", "more.zip"]


def test_a_path_escaping_name_lands_in_the_intake_folder(inbox, tmp_path):
    unpack(_zip(inbox, {"../../evil.mp3": b"E", "C:\\Windows\\w.mp3": b"W"}), inbox)
    assert _names(inbox) == ["evil.mp3", "w.mp3"]
    assert not (tmp_path / "evil.mp3").exists()
    assert not (tmp_path.parent / "evil.mp3").exists()


def test_names_are_made_safe_and_visible(inbox):
    unpack(_zip(inbox, {'what?.mp3': b"A", ".hidden.mp3": b"B"}), inbox)
    assert _names(inbox) == ["hidden.mp3", "what_.mp3"]


def test_a_damaged_zip_is_refused_and_left_alone(inbox):
    z = inbox / "broken.zip"
    z.write_bytes(b"this is not a zip at all")
    with pytest.raises(UnzipRefused) as e:
        unpack(z, inbox)
    assert e.value.reason == BAD_ZIP
    assert _names(inbox) == ["broken.zip"]
    assert z.read_bytes() == b"this is not a zip at all"


def test_a_zip_with_a_corrupt_song_is_refused_with_nothing_left_behind(inbox):
    z = _zip(inbox, {"a.mp3": b"A" * 5000, "b.mp3": bytes(range(256)) * 40})
    data = bytearray(z.read_bytes())
    at = data.find(b"b.mp3") + 40  # inside b.mp3's compressed bytes
    data[at] ^= 0xFF
    data[at + 1] ^= 0xFF
    z.write_bytes(bytes(data))
    before = z.read_bytes()
    with pytest.raises(UnzipRefused) as e:
        unpack(z, inbox)
    assert e.value.reason == BAD_ZIP
    assert _names(inbox) == ["songs.zip"]
    assert z.read_bytes() == before


def test_a_password_zip_is_refused(inbox):
    z = _zip(inbox, {"a.mp3": b"A"})
    data = bytearray(z.read_bytes())
    for magic, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # set the "encrypted" flag
        at = data.find(magic)
        data[at + offset] |= 0x1
    z.write_bytes(bytes(data))
    with pytest.raises(UnzipRefused) as e:
        unpack(z, inbox)
    assert e.value.reason == PASSWORD_ZIP
    assert _names(inbox) == ["songs.zip"]


def test_a_zip_with_no_music_is_refused_never_deleted(inbox):
    z = _zip(inbox, {"readme.txt": b"hello", "cover.jpg": _jpeg()})
    with pytest.raises(UnzipRefused) as e:
        unpack(z, inbox)
    assert e.value.reason == NO_MUSIC
    assert _names(inbox) == ["songs.zip"]


def test_a_failure_part_way_leaves_only_the_zip(inbox, monkeypatch):
    z = _zip(inbox, {"a.mp3": b"A", "b.mp3": b"B", "c.mp3": b"C"})
    real = unzip._extract
    calls = []

    def flaky(archive, info, dest):
        calls.append(info.filename)
        if len(calls) == 3:
            raise OSError("disk full")
        real(archive, info, dest)

    monkeypatch.setattr(unzip, "_extract", flaky)
    with pytest.raises(OSError):
        unpack(z, inbox)
    assert _names(inbox) == ["songs.zip"]


def test_nothing_takes_a_real_name_until_everything_is_written(inbox, monkeypatch):
    z = _zip(inbox, {"a.mp3": b"A", "b.mp3": b"B"})
    real = unzip._extract
    seen = []

    def watch(archive, info, dest):
        seen.append([n for n in _names(inbox) if not n.startswith(".")])
        real(archive, info, dest)

    monkeypatch.setattr(unzip, "_extract", watch)
    unpack(z, inbox)
    assert seen == [["songs.zip"], ["songs.zip"]]


def test_the_zips_cover_goes_into_tracks_that_have_none(inbox, make_mp3, make_mp3_with_art):
    bare = make_mp3(seconds=2, name="bare.mp3")
    own = make_mp3_with_art(seconds=2, name="own.mp3")
    own_art = ID3(own).getall("APIC")[0].data
    cover = _jpeg()
    z = _zip(inbox, {"bare.mp3": bare.read_bytes(), "own.mp3": own.read_bytes(),
                     "cover.jpg": cover})
    unpack(z, inbox)
    assert _names(inbox) == ["bare.mp3", "own.mp3"]
    assert ID3(inbox / "bare.mp3").getall("APIC")[0].data == cover
    assert ID3(inbox / "own.mp3").getall("APIC")[0].data == own_art


def test_several_images_with_no_clear_cover_are_not_used(inbox, make_mp3):
    bare = make_mp3(seconds=2, name="bare.mp3")
    z = _zip(inbox, {"bare.mp3": bare.read_bytes(), "1.jpg": _jpeg(), "2.jpg": _jpeg()})
    unpack(z, inbox)
    assert ID3(inbox / "bare.mp3").getall("APIC") == []


def test_a_zip_that_cannot_be_deleted_still_gives_up_its_music(inbox, monkeypatch):
    z = _zip(inbox, {"a.mp3": b"A"})
    real = type(z).unlink

    def stuck(self, *args, **kwargs):
        if self.name == "songs.zip":
            raise PermissionError("held open")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(type(z), "unlink", stuck)
    assert [p.name for p in unpack(z, inbox)] == ["a.mp3"]
    assert _names(inbox) == ["a.mp3", "songs.zip"]


def test_audio_names_lists_without_extracting(inbox):
    z = _zip(inbox, {"x/a.mp3": b"A", "b.flac": b"B", "notes.txt": b"n", "__MACOSX/._a.mp3": b"j"})
    assert sorted(audio_names(z)) == ["a.mp3", "b.flac"]
    assert _names(inbox) == ["songs.zip"]
    assert audio_names(inbox / "missing.zip") == []
