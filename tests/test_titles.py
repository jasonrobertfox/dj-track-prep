import re

import pytest

from trackprep.models import TrackName
from trackprep.titles import clean_name, format_filename


@pytest.mark.parametrize("raw, artist, title, version", [
    ("Artist - Song (Official Video) [HQ].mp3",            "Artist", "Song", None),
    ("03 - Artist - Song (Extended Mix) 320kbps.mp3",       "Artist", "Song", "Extended Mix"),
    ("Artist - Song (Somebody Remix) (Official Audio).mp3", "Artist", "Song", "Somebody Remix"),
    ("artist_-_song_title_[somesite.com].mp3",              "Artist", "Song Title", None),
    ("Artist – Song (Lyrics).mp3",                          "Artist", "Song", None),   # en dash separator
    ("just a name.mp3",                                     "Unknown Artist", "Just A Name", None),
    ("アーティスト - 曲.mp3",                                  "アーティスト", "曲", None),
])
def test_clean_name(raw, artist, title, version):
    assert clean_name(raw, None, None) == TrackName(artist, title, version)


def test_existing_tags_win_over_filename():
    assert clean_name("xx.mp3", "Real Artist", "Real Song") == TrackName("Real Artist", "Real Song", None)


def test_format_filename():
    assert format_filename(TrackName("A", "B", "C Remix")) == "A - B (C Remix).mp3"
    assert format_filename(TrackName("A", "B", None)) == "A - B.mp3"


def test_format_filename_strips_windows_illegal_characters():
    assert format_filename(TrackName('AC/DC', 'What? "Now": <Go>', None)) == "ACDC - What Now Go.mp3"


# --- Edge cases beyond the brief's contract -------------------------------------

@pytest.mark.parametrize("raw, artist, title, version", [
    # Empty or junk-only stems fall back to placeholders instead of empty strings.
    ("",                                       "Unknown Artist", "Unknown Title", None),
    (".mp3",                                   "Unknown Artist", "Unknown Title", None),
    ("(Official Video) [HQ].mp3",              "Unknown Artist", "Unknown Title", None),
    ("03 - (Official Audio) 320kbps.mp3",      "Unknown Artist", "Unknown Title", None),
    # Uppercase extension is still an extension.
    ("Artist - Song.MP3",                      "Artist", "Song", None),
    # Hyphens inside names and numbers that belong to the artist are not separators or track numbers.
    ("Jay-Z - 99 Problems.mp3",                "Jay-Z", "99 Problems", None),
    ("50 Cent - In Da Club.mp3",               "50 Cent", "In Da Club", None),
    ("01. Artist - Song.mp3",                  "Artist", "Song", None),
    # Bare junk is only stripped at the end, so a real word in the title survives.
    ("Artist - Audio Cure.mp3",                "Artist", "Audio Cure", None),
    ("Artist - Song Official Music Video.mp3", "Artist", "Song", None),
    # Non-junk, non-version brackets stay in the title.
    ("Artist - Song (feat. Other).mp3",        "Artist", "Song (feat. Other)", None),
    ("Artist - Song [Radio Edit].mp3",         "Artist", "Song", "Radio Edit"),
    # Several junk words in one bracket.
    ("Artist - Song [Official Video HD].mp3",  "Artist", "Song", None),
    # Numeric artist names are not track numbers.
    ("311 - Amber.mp3",                        "311", "Amber", None),
    ("112 - Cupid.mp3",                        "112", "Cupid", None),
    ("3 - 311 - Amber.mp3",                    "311", "Amber", None),
    # All upper case is title-cased (known all-caps keywords stay upper); mixed case is left alone.
    ("ARTIST - SONG (VIP).mp3",                "Artist", "Song", "VIP"),
    ("ABBA - Dancing Queen.mp3",               "ABBA", "Dancing Queen", None),
    ("don't stop - it's me.mp3",               "Don't Stop", "It's Me", None),
    # A reserved Windows device name as the whole stem is just a title.
    ("CON.mp3",                                "Unknown Artist", "Con", None),
])
def test_clean_name_edge_cases(raw, artist, title, version):
    assert clean_name(raw, None, None) == TrackName(artist, title, version)


def test_title_tag_is_cleaned_and_gives_version():
    assert clean_name("x.mp3", "A", "Song (Radio Edit) (Official Audio)") == TrackName("A", "Song", "Radio Edit")


def test_partial_tags_fill_from_filename():
    assert clean_name("File Artist - File Song.mp3", "Tag Artist", None) == TrackName("Tag Artist", "File Song", None)
    assert clean_name("File Artist - File Song.mp3", None, "Tag Song") == TrackName("File Artist", "Tag Song", None)


def test_all_caps_tags_are_left_as_is():
    assert clean_name("x.mp3", "ABBA", "SOS") == TrackName("ABBA", "SOS", None)


def test_casing_decided_by_filename_only():
    assert clean_name("daft punk - one more time.mp3", "Daft Punk", None) == TrackName(
        "Daft Punk", "One More Time", None
    )


def test_trailing_dots_in_names_are_kept():
    assert clean_name("x.mp3", "R.E.M.", "Song") == TrackName("R.E.M.", "Song", None)
    assert clean_name("x.mp3", "t.A.T.u.", "Song") == TrackName("t.A.T.u.", "Song", None)
    assert clean_name("R.E.M. - Losing My Religion.mp3", None, None) == TrackName(
        "R.E.M.", "Losing My Religion", None
    )


def test_blank_tags_are_ignored():
    assert clean_name("Artist - Song.mp3", "  ", "") == TrackName("Artist", "Song", None)


def test_filename_version_used_when_title_tag_has_none():
    assert clean_name("A - Song (Extended Mix).mp3", "A", "Song") == TrackName("A", "Song", "Extended Mix")


def test_format_filename_trims_trailing_dots_and_spaces():
    assert format_filename(TrackName("Artist. ", "Song... ", "Dub. ")) == "Artist - Song (Dub).mp3"


def test_format_filename_fills_empty_parts():
    assert format_filename(TrackName("???", "<>", "**")) == "Unknown Artist - Unknown Title.mp3"


def test_format_filename_removes_control_characters():
    assert format_filename(TrackName("A\tB", "C\x00D\n", None)) == "A B - CD.mp3"


_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _assert_windows_legal(name: str) -> None:
    assert name.endswith(".mp3")
    assert not _ILLEGAL.search(name)
    stem = name[:-4]
    assert stem and stem == stem.rstrip(". ")
    assert stem.split(".")[0].strip().upper() not in _RESERVED
    assert len(name.encode("utf-16-le")) // 2 <= 255


@pytest.mark.parametrize("raw", [
    "", ".mp3", "CON.mp3", "nul.mp3", "LPT1 - COM2.mp3", "...mp3", " . .mp3",
    "trailing dot. .mp3", "a:b - c?d.mp3", "| - |.mp3", "---.mp3", " - .mp3",
    "(remix).mp3", "[]().mp3", "曲.mp3", "\U0001F525 - \U0001F525.mp3",
    "x" * 400 + ".mp3", "\U0001F525" * 300 + ".mp3",
])
def test_clean_then_format_is_always_windows_legal(raw):
    _assert_windows_legal(format_filename(clean_name(raw, None, None)))


def test_format_reserved_names_are_legal():
    _assert_windows_legal(format_filename(TrackName("CON", "NUL", None)))


def test_format_overlong_name_is_capped():
    name = format_filename(TrackName("A" * 300, "B" * 300, "C" * 300))
    _assert_windows_legal(name)
    assert name.startswith("A")


# --- what converter sites and uploaders leave in a name (R117) -------------------------

@pytest.mark.parametrize("artist_tag, title_tag, artist, title, version", [
    ("Chico Rose x 71 Digits", "Somebody's Watching Me - Spinnin' Records (192k)",
     "Chico Rose x 71 Digits", "Somebody's Watching Me", None),
    ("Baby Bash", "Suga Suga ft. Frankie J - Bashtown Music (192k)", "Baby Bash", "Suga Suga ft. Frankie J", None),
    ("The Magician", "Sunlight feat. Years & Years - The Magician (192k)",
     "The Magician", "Sunlight feat. Years & Years", None),
    ("Defected Records", "Fatboy Slim 'Praise You' (Purple Disco Machine Remix)",
     "Fatboy Slim", "Praise You", "Purple Disco Machine Remix"),
    ("RALPH FELIX & SDJM", "The Heat (I Wanna Dance With Somebody) (Music Video)",
     "RALPH FELIX & SDJM", "The Heat (I Wanna Dance With Somebody)", None),
    # Left alone: a title with a dash of its own, and a bracket that is not a bit rate.
    ("Artist", "Song - Part 2", "Artist", "Song - Part 2", None),
    ("Artist", "Song (100k Edit)", "Artist", "Song", "100k Edit"),
])
def test_uploader_leftovers_come_off(artist_tag, title_tag, artist, title, version):
    assert clean_name("x.mp3", artist_tag, title_tag) == TrackName(artist, title, version)
