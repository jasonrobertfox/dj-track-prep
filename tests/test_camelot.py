import pytest

from trackprep.camelot import mixes_with, to_camelot


@pytest.mark.parametrize("key, code", [
    ("Am", "8A"), ("C", "8B"), ("F#m", "11A"), ("F#", "2B"), ("G#m", "1A"), ("B", "1B"),
    ("Em", "9A"), ("E", "12B"), ("C#m", "12A"), ("A#", "6B"), ("Dm", "7A"),
    ("Bb", "6B"), ("Ebm", "2A"), ("Cmaj", "8B"),
])
def test_keys_become_camelot_codes(key, code):
    assert to_camelot(key) == code


def test_every_key_the_analysis_can_name_has_a_code():
    notes = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    codes = {to_camelot(n) for n in notes} | {to_camelot(n + "m") for n in notes}
    assert codes == {f"{n}{letter}" for n in range(1, 13) for letter in "AB"}


def test_no_key_and_nonsense_give_none():
    assert to_camelot(None) is None
    assert to_camelot("") is None
    assert to_camelot("H") is None


def test_a_code_stays_a_code():
    assert to_camelot("8a") == "8A"
    assert to_camelot("08A") == "8A"
    assert to_camelot("11B") == "11B"


def test_mixes_with_is_one_step_either_way_and_the_other_letter():
    assert mixes_with("8A") == ["7A", "9A", "8B"]
    assert mixes_with("1B") == ["12B", "2B", "1A"]
    assert mixes_with("12A") == ["11A", "1A", "12B"]
    assert mixes_with(None) == [] and mixes_with("Am") == []
