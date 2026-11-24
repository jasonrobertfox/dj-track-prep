import hashlib
import io
import subprocess
import sys

import pytest
from mutagen.id3 import APIC, ID3, PictureType
from PIL import Image

from trackprep import artwork
from trackprep.artwork import choose_art, embedded_art, generate_cover, mood_color
from trackprep.models import TrackName
from trackprep.tags import write_tags

CURVE = [(0.0, -20.0), (15.0, -14.0), (30.0, -8.0), (45.0, -11.0), (60.0, -18.0)]
NAME = TrackName("Artist", "Title", None)


def _open(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


def _jpeg(color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, "JPEG")
    return buf.getvalue()


def _close(a, b, tol=6):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# -- generated cover ---------------------------------------------------------

def test_generated_cover_is_a_600px_jpeg():
    img = _open(generate_cover(TrackName("A", "B", None), CURVE, ["chill"], 4))
    assert img.format == "JPEG" and img.size == (600, 600)


def test_same_input_gives_identical_bytes():
    a = generate_cover(NAME, CURVE, ["chill", "fresh"], 7)
    b = generate_cover(NAME, CURVE, ["chill", "fresh"], 7)
    assert a == b


def test_same_input_gives_identical_bytes_in_a_fresh_process():
    code = (
        "import sys, hashlib\n"
        "from trackprep.artwork import generate_cover\n"
        "from trackprep.models import TrackName\n"
        f"data = generate_cover(TrackName('Artist', 'Title', None), {CURVE!r}, ['groovy'], 3)\n"
        "sys.stdout.write(hashlib.sha256(data).hexdigest())\n"
    )
    out = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True,
                         text=True).stdout
    here = hashlib.sha256(generate_cover(NAME, CURVE, ["groovy"], 3)).hexdigest()
    assert out == here


def test_mood_changes_the_dominant_color():
    filthy = _open(generate_cover(NAME, CURVE, ["filthy"], 5)).getpixel((10, 590))
    fresh = _open(generate_cover(NAME, CURVE, ["fresh"], 5)).getpixel((10, 590))
    assert not _close(filthy, fresh, tol=30)


def test_no_moods_uses_neutral_gray():
    img = _open(generate_cover(NAME, CURVE, [], 5))
    assert _close(img.getpixel((10, 10)), (0x55, 0x55, 0x55))
    assert _close(img.getpixel((10, 590)), (0x55, 0x55, 0x55))


def test_one_mood_runs_from_its_color_to_a_40_percent_darker_shade():
    img = _open(generate_cover(NAME, [], ["chill"], 5))
    top = (0x4A, 0x90, 0xA4)
    assert _close(img.getpixel((590, 2)), top)
    assert _close(img.getpixel((590, 597)), tuple(round(c * 0.6) for c in top))


def test_two_moods_run_top_to_bottom_and_extra_words_are_ignored():
    two = generate_cover(NAME, [], ["exotic", "chill"], 5)
    three = generate_cover(NAME, [], ["exotic", "chill", "fresh"], 5)
    assert two == three
    img = _open(two)
    assert _close(img.getpixel((590, 2)), (0xD9, 0x8E, 0x04))
    assert _close(img.getpixel((590, 597)), (0x4A, 0x90, 0xA4))


def test_listed_mood_colors_are_exact():
    assert mood_color("dirty") == (0x8B, 0x5A, 0x2B)
    assert mood_color("filthy") == (0x5C, 0x1A, 0x1A)
    assert mood_color("chill") == (0x4A, 0x90, 0xA4)
    assert mood_color("cool down") == (0x6C, 0x7A, 0x99)
    assert mood_color("exotic") == (0xD9, 0x8E, 0x04)
    assert mood_color("erotic") == (0xA8, 0x32, 0x5E)
    assert mood_color("fresh") == (0x3D, 0xBE, 0x7A)


def test_unknown_word_gets_a_stable_readable_color():
    first = mood_color("groovy")
    assert first == mood_color("groovy")
    assert first != mood_color("moody")
    for word in ["groovy", "moody", "dark", "sunny", "x", "deep house", "acid"]:
        r, g, b = mood_color(word)
        assert 40 <= max(r, g, b) <= 215  # not near-black, not near-white


def test_undrawable_title_does_not_raise():
    data = generate_cover(TrackName("アーティスト", "曲", None), CURVE, ["chill"], 4)
    assert _open(data).size == (600, 600)


def test_undrawable_line_is_left_off_not_drawn_with_boxes():
    blank_artist = generate_cover(TrackName("", "Title", None), CURVE, ["chill"], 4)
    undrawable = generate_cover(TrackName("アーティスト", "Title", None), CURVE, ["chill"], 4)
    assert undrawable == blank_artist
    drawn = generate_cover(TrackName("Artist", "Title", None), CURVE, ["chill"], 4)
    assert drawn != blank_artist


def test_one_undrawable_character_drops_only_that_line():
    blank_title = generate_cover(TrackName("Artist", "", None), CURVE, ["chill"], 4)
    mixed = generate_cover(TrackName("Artist", "Love 曲", None), CURVE, ["chill"], 4)
    assert mixed == blank_title


def test_long_text_is_truncated_with_dots_to_fit():
    font = artwork._font(artwork.TITLE_SIZE)
    fitted = artwork._fit("Very Long Title " * 20, font, 300)
    assert fitted.endswith("...")
    assert artwork._text_width(fitted, font) <= 300
    assert artwork._fit("Short", font, 300) == "Short"


def test_long_title_stays_inside_the_right_margin():
    long = _open(generate_cover(TrackName("Artist", "W" * 200, None), [], [], 5))
    blank = _open(generate_cover(TrackName("Artist", "", None), [], [], 5))
    for x in range(584, 600):
        for y in range(0, 190):
            assert _close(long.getpixel((x, y)), blank.getpixel((x, y))), (x, y)


def test_energy_number_drawn_as_given():
    e4 = generate_cover(NAME, CURVE, ["chill"], 4)
    e9 = generate_cover(NAME, CURVE, ["chill"], 9)
    e42 = generate_cover(NAME, CURVE, ["chill"], 42)
    assert len({e4, e9, e42}) == 3


def test_empty_curve_draws_no_bars():
    img = _open(generate_cover(TrackName("", "", None), [], [], 5))
    assert _close(img.getpixel((300, 300)), (0x55, 0x55, 0x55))


def test_bars_are_drawn_in_the_middle_third():
    flat = _open(generate_cover(TrackName("", "", None), [(0.0, -10.0)], [], 5))
    # One point: one bar at half height, centred in the middle third, near white.
    r, g, b = flat.getpixel((300, 300))
    assert min(r, g, b) > 200
    assert _close(flat.getpixel((300, 150)), (0x55, 0x55, 0x55))
    assert _close(flat.getpixel((300, 450)), (0x55, 0x55, 0x55))


def test_equal_values_draw_half_height_bars():
    img = _open(generate_cover(TrackName("", "", None), [(0.0, -9.0), (8.0, -9.0)], [], 5))
    # Middle third is y 200..400; half height is 100 px centred on y 300.
    assert min(img.getpixel((150, 300))) > 200
    assert min(img.getpixel((150, 265))) > 200
    assert _close(img.getpixel((150, 225)), (0x55, 0x55, 0x55))
    assert _close(img.getpixel((150, 375)), (0x55, 0x55, 0x55))


def test_louder_block_draws_taller_bar():
    img = _open(generate_cover(TrackName("", "", None), [(0.0, -20.0), (8.0, -5.0)], [], 5))
    # Two bars: left is the curve's minimum, right its maximum (full middle third).
    assert min(img.getpixel((450, 210))) > 200
    assert _close(img.getpixel((150, 210)), (0x55, 0x55, 0x55))


# -- embedded art ------------------------------------------------------------

def test_embedded_art_none_without_tag(make_mp3):
    assert embedded_art(make_mp3(seconds=1)) is None


def test_embedded_art_returns_front_cover(make_mp3_with_art):
    data = embedded_art(make_mp3_with_art(seconds=1))
    assert data is not None and data[:2] == b"\xff\xd8"


def test_embedded_art_prefers_front_cover_over_other_pictures(make_mp3):
    path = make_mp3(seconds=1)
    back, front = _jpeg((0, 0, 255)), _jpeg((255, 0, 0))
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.COVER_BACK, desc="b", data=back))
    tags.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.COVER_FRONT, desc="f",
                  data=front))
    tags.save(path, v2_version=4)
    assert embedded_art(path) == front


def test_embedded_art_falls_back_to_first_picture(make_mp3):
    path = make_mp3(seconds=1)
    other = _jpeg((0, 255, 0))
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.ARTIST, desc="a", data=other))
    tags.save(path, v2_version=4)
    assert embedded_art(path) == other


# -- choosing ----------------------------------------------------------------

def test_file_art_wins(make_mp3_with_art, sample_analysis):
    assert choose_art(make_mp3_with_art(seconds=1), b"lookup", NAME, sample_analysis,
                      [], 5) == (None, "file")


def test_any_picture_type_counts_as_file_art(make_mp3, sample_analysis):
    path = make_mp3(seconds=1)
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.OTHER, desc="x",
                  data=_jpeg((1, 2, 3))))
    tags.save(path, v2_version=4)
    assert choose_art(path, b"lookup", NAME, sample_analysis, [], 5) == (None, "file")


def test_lookup_art_beats_generated(make_mp3, sample_analysis):
    assert choose_art(make_mp3(seconds=1), b"lookup", NAME, sample_analysis,
                      [], 5) == (b"lookup", "lookup")


def test_generated_when_nothing_else(make_mp3, sample_analysis):
    img, source = choose_art(make_mp3(seconds=1), None, NAME, sample_analysis, ["chill"], 4)
    assert source == "generated" and img[:2] == b"\xff\xd8"
    assert img == generate_cover(NAME, sample_analysis.energy_curve, ["chill"], 4)


def test_generated_cover_embeds_and_reads_back(make_mp3, sample_analysis):
    path = make_mp3(seconds=1)
    img, _ = choose_art(path, None, NAME, sample_analysis, ["chill"], 4)
    write_tags(path, NAME, ["chill"], 4, 128.0, None, artwork=img)
    assert embedded_art(path) == img
    assert choose_art(path, b"lookup", NAME, sample_analysis, [], 4) == (None, "file")


# -- bundled font ------------------------------------------------------------

def test_bundled_font_is_dejavu_sans_bold():
    assert artwork._font(artwork.ARTIST_SIZE).getname() == ("DejaVu Sans", "Bold")


def test_accented_name_draws_both_lines():
    name = TrackName("Beyoncé", "Déjà Vu", None)
    assert artwork._drawable(name.artist, artwork.ARTIST_SIZE)
    assert artwork._drawable(name.title, artwork.TITLE_SIZE)
    drawn = generate_cover(name, CURVE, ["chill"], 4)
    assert drawn != generate_cover(TrackName("", "Déjà Vu", None), CURVE, ["chill"], 4)
    assert drawn != generate_cover(TrackName("Beyoncé", "", None), CURVE, ["chill"], 4)


def test_cjk_is_still_undrawable_with_the_bundled_font():
    assert not artwork._drawable("アーティスト", artwork.ARTIST_SIZE)
    assert not artwork._drawable("\U0001F525", artwork.TITLE_SIZE)  # emoji


@pytest.fixture
def no_bundled_font(monkeypatch):
    def _missing():
        raise FileNotFoundError("gone")

    monkeypatch.setattr(artwork, "_bundled_font_bytes", _missing)
    artwork._font.cache_clear()
    artwork._glyph_signature.cache_clear()
    yield
    artwork._font.cache_clear()
    artwork._glyph_signature.cache_clear()


def test_falls_back_to_pillow_default_when_bundled_font_is_missing(no_bundled_font):
    assert artwork._font(artwork.ARTIST_SIZE).getname()[0] != "DejaVu Sans"
    blank = generate_cover(TrackName("", "Title", None), CURVE, ["chill"], 4)
    assert generate_cover(TrackName("アーティスト", "Title", None), CURVE, ["chill"], 4) == blank
    assert generate_cover(TrackName("Artist", "Title", None), CURVE, ["chill"], 4) != blank


def test_title_line_includes_the_version():
    with_version = generate_cover(TrackName("Artist", "Song", "Club Mix"), CURVE, ["chill"], 4)
    spelled_out = generate_cover(TrackName("Artist", "Song (Club Mix)", None), CURVE, ["chill"], 4)
    assert with_version == spelled_out


def test_two_versions_of_one_track_get_different_covers():
    club = generate_cover(TrackName("Artist", "Song", "Club Mix"), CURVE, ["chill"], 4)
    dub = generate_cover(TrackName("Artist", "Song", "Dub"), CURVE, ["chill"], 4)
    plain = generate_cover(TrackName("Artist", "Song", None), CURVE, ["chill"], 4)
    assert len({club, dub, plain}) == 3


def test_mood_colors_come_from_the_config_without_an_alias():
    from trackprep import artwork
    from trackprep.config import DEFAULT_MOOD_COLORS

    assert not hasattr(artwork, "MOOD_COLORS")
    for word, color in DEFAULT_MOOD_COLORS.items():
        assert artwork.mood_color(word) == color
