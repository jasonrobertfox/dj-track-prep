"""Decide which cover image a track gets, and draw one when nothing else is available.

Order of preference: art already in the file (left alone), then art from the optional
lookup, then a generated cover. The generated cover is an original abstract design: a
gradient from the mood colors, the energy curve as bars, and artist, title and energy
as text (the title with its version in brackets, so remixes of one track differ). It is
deterministic: the same inputs always give byte-identical JPEG output.
"""
from __future__ import annotations

import colorsys
import hashlib
import io
from functools import lru_cache
from importlib import resources
from pathlib import Path

from mutagen.id3 import APIC, ID3, ID3NoHeaderError, PictureType
from PIL import Image, ImageDraw, ImageFont

from trackprep.config import DEFAULT_MOOD_COLORS
from trackprep.models import Analysis, TrackName

SIZE = 600
MARGIN = 36
ARTIST_SIZE = 40
TITLE_SIZE = 32
ENERGY_SIZE = 56
ARTIST_Y = MARGIN
TITLE_Y = MARGIN + 52
JPEG_QUALITY = 90
NEUTRAL = (0x55, 0x55, 0x55)
TEXT_COLOR = (255, 255, 255)
BAR_COLOR = (255, 255, 255, round(0.85 * 255))
BAR_FILL = 0.7  # share of each bar's slot that is drawn; the rest is the gap
BAR_MIN_HEIGHT = 0.1  # the quietest block still shows as a short bar
ELLIPSIS = "..."
FONT_FILE = "DejaVuSans-Bold.ttf"  # DejaVu 2.37, bundled under trackprep/fonts/

MOOD_COLORS: dict[str, tuple[int, int, int]] = DEFAULT_MOOD_COLORS

_NOTDEF = "￿"  # a noncharacter no font maps, so it renders as the missing-glyph box


# -- choosing ------------------------------------------------------------------

def embedded_art(path: Path) -> bytes | None:
    """The front cover's bytes, else the first embedded picture's, else None."""
    pictures = _pictures(path)
    for pic in pictures:
        if pic.type == PictureType.COVER_FRONT:
            return pic.data
    return pictures[0].data if pictures else None


def embedded_pictures(path: Path) -> list[bytes]:
    """The bytes of every picture embedded in the file, in tag order."""
    return [pic.data for pic in _pictures(path)]


def choose_art(
    path: Path,
    lookup_art: bytes | None,
    name: TrackName,
    analysis: Analysis,
    moods: list[str],
    energy: int,
) -> tuple[bytes | None, str]:
    """(image to embed, source). Source "file" returns None: leave the file's art alone."""
    if _pictures(path):
        return None, "file"
    if lookup_art:
        return lookup_art, "lookup"
    return generate_cover(name, analysis.energy_curve, moods, energy), "generated"


def _pictures(path: Path) -> list[APIC]:
    try:
        return ID3(path).getall("APIC")
    except ID3NoHeaderError:
        return []


# -- generated cover -------------------------------------------------------------

def mood_color(word: str) -> tuple[int, int, int]:
    """The listed color for a starting word; any other word gets one from its SHA-256.

    Derived colors keep brightness and saturation in a middle band so white text and
    bars stay readable on them.
    """
    if word in MOOD_COLORS:
        return MOOD_COLORS[word]
    digest = hashlib.sha256(word.encode("utf-8")).digest()
    hue = int.from_bytes(digest[:2], "big") / 65536
    saturation = 0.45 + digest[2] / 255 * 0.3
    value = 0.45 + digest[3] / 255 * 0.3
    r, g, b = colorsys.hsv_to_rgb(hue, saturation, value)
    return round(r * 255), round(g * 255), round(b * 255)


def generate_cover(
    name: TrackName,
    energy_curve: list[tuple[float, float]],
    moods: list[str],
    energy: int,
) -> bytes:
    """A 600 x 600 JPEG cover drawn from the track's moods, energy curve, name and energy."""
    top, bottom = _gradient_ends(moods)
    img = Image.new("RGB", (SIZE, SIZE))
    draw = ImageDraw.Draw(img)
    for y in range(SIZE):
        t = y / (SIZE - 1)
        draw.line([(0, y), (SIZE - 1, y)], fill=tuple(
            round(a + (b - a) * t) for a, b in zip(top, bottom)))

    img = _draw_bars(img, [level for _, level in energy_curve])

    draw = ImageDraw.Draw(img)
    width = SIZE - 2 * MARGIN
    title = f"{name.title} ({name.version})" if name.version else name.title
    for text, size, y in ((name.artist, ARTIST_SIZE, ARTIST_Y), (title, TITLE_SIZE, TITLE_Y)):
        font = _font(size)
        if text and _drawable(text, size):
            draw.text((MARGIN, y), _fit(text, font, width), font=font, fill=TEXT_COLOR,
                      anchor="la")
    draw.text((SIZE - MARGIN, SIZE - MARGIN), f"E{energy}", font=_font(ENERGY_SIZE),
              fill=TEXT_COLOR, anchor="rd")

    out = io.BytesIO()
    img.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def _gradient_ends(moods: list[str]) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    if not moods:
        return NEUTRAL, NEUTRAL
    first = mood_color(moods[0])
    if len(moods) == 1:
        return first, tuple(round(c * 0.6) for c in first)
    return first, mood_color(moods[1])


def _draw_bars(img: Image.Image, levels: list[float]) -> Image.Image:
    """Vertical bars across the middle third, centred on its midline."""
    if not levels:
        return img
    band_top, band_bottom = SIZE // 3, 2 * SIZE // 3
    band = band_bottom - band_top
    mid = (band_top + band_bottom) / 2
    low, high = min(levels), max(levels)
    slot = (SIZE - 2 * MARGIN) / len(levels)
    bar = max(1.0, slot * BAR_FILL)

    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for i, level in enumerate(levels):
        if high == low:
            share = 0.5
        else:
            share = BAR_MIN_HEIGHT + (1 - BAR_MIN_HEIGHT) * (level - low) / (high - low)
        half = band * share / 2
        centre = MARGIN + slot * (i + 0.5)
        draw.rectangle([centre - bar / 2, mid - half, centre + bar / 2, mid + half],
                       fill=BAR_COLOR)
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


# -- text --------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _font(size: int) -> ImageFont.FreeTypeFont:
    """DejaVu Sans Bold shipped inside the package; Pillow's default font if it won't load.

    No system font path is used either way.
    """
    try:
        return ImageFont.truetype(io.BytesIO(_bundled_font_bytes()), size)
    except OSError:
        return ImageFont.load_default(size=size)


def _bundled_font_bytes() -> bytes:
    return resources.files("trackprep").joinpath("fonts", FONT_FILE).read_bytes()


@lru_cache(maxsize=None)
def _glyph_signature(char: str, size: int) -> tuple[tuple[int, int], bytes]:
    mask = _font(size).getmask(char)
    return mask.size, bytes(mask)


def _drawable(text: str, size: int) -> bool:
    """True when the font has a glyph for every character.

    A character the font lacks renders as the missing-glyph box, so its mask matches
    the mask of a noncharacter no font maps.
    """
    notdef = _glyph_signature(_NOTDEF, size)
    return all(_glyph_signature(c, size) != notdef for c in text)


def _text_width(text: str, font: ImageFont.FreeTypeFont) -> int:
    return font.getbbox(text, anchor="la")[2]


def _fit(text: str, font: ImageFont.FreeTypeFont, width: int) -> str:
    """`text`, or as much of it as fits in `width` followed by "..."."""
    if _text_width(text, font) <= width:
        return text
    for end in range(len(text) - 1, 0, -1):
        candidate = text[:end].rstrip() + ELLIPSIS
        if _text_width(candidate, font) <= width:
            return candidate
    return ELLIPSIS if _text_width(ELLIPSIS, font) <= width else ""
