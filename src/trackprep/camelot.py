"""Camelot wheel codes for musical keys: `Am` is `8A`, `C` is `8B`.

The wheel numbers the twelve keys 1 to 12 so that neighbours mix well. `A` is minor, `B` is
major. From any code, the keys that blend with it are the same number with the other letter
(the relative major or minor) and the same letter one step either way round the wheel.
"""
from __future__ import annotations

_MAJOR = {"B": 1, "F#": 2, "C#": 3, "G#": 4, "D#": 5, "A#": 6,
          "F": 7, "C": 8, "G": 9, "D": 10, "A": 11, "E": 12}
_MINOR = {"G#": 1, "D#": 2, "A#": 3, "F": 4, "C": 5, "G": 6,
          "D": 7, "A": 8, "E": 9, "B": 10, "F#": 11, "C#": 12}
_FLATS = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#", "Cb": "B", "Fb": "E"}


def to_camelot(key: str | None) -> str | None:
    """`Am` -> `8A`, `F#` -> `2B`. None for no key or one that cannot be read. A value that
    is already a Camelot code comes back tidied (`8a` -> `8A`)."""
    if not key:
        return None
    text = key.strip()
    if _is_code(text):
        return text[:-1].lstrip("0") + text[-1].upper()
    minor = text.endswith("m") and not text.endswith("maj")
    tonic = text[:-1] if minor else text.removesuffix("maj")
    tonic = tonic[:1].upper() + tonic[1:]
    tonic = _FLATS.get(tonic, tonic)
    number = (_MINOR if minor else _MAJOR).get(tonic)
    return None if number is None else f"{number}{'A' if minor else 'B'}"


def from_camelot(code: str | None) -> str | None:
    """`8A` -> `Am`, `2B` -> `F#`. None when `code` is not a Camelot code."""
    if not code or not _is_code(code.strip()):
        return None
    code = code.strip()
    number, minor = int(code[:-1]), code[-1].upper() == "A"
    for tonic, n in (_MINOR if minor else _MAJOR).items():
        if n == number:
            return tonic + ("m" if minor else "")
    return None


def mixes_with(code: str | None) -> list[str]:
    """The three codes that blend with `code`: one step down, one step up, and the other
    letter. Empty when `code` is not a Camelot code."""
    if not code or not _is_code(code):
        return []
    number, letter = int(code[:-1]), code[-1].upper()
    down = 12 if number == 1 else number - 1
    up = 1 if number == 12 else number + 1
    return [f"{down}{letter}", f"{up}{letter}", f"{number}{'B' if letter == 'A' else 'A'}"]


def _is_code(text: str) -> bool:
    return (len(text) in (2, 3) and text[-1] in "AaBb" and text[:-1].isdigit()
            and 1 <= int(text[:-1]) <= 12)
