"""Print every Serato frame in an mp3 as hex, for comparing two files by eye or with diff.

    uv run python scripts/check/dump_serato_frames.py <mp3>

For each ID3 GEOB frame whose description starts with "Serato": its description, its length
and its bytes as hex, 16 bytes to a line. The "Serato Markers2" frame stores its entries
base64-encoded, so its decoded payload is printed too; that is where cue entries can be
compared byte for byte.
"""
from __future__ import annotations

import base64
import binascii
import sys
from pathlib import Path

from mutagen import MutagenError
from mutagen.mp3 import MP3

USAGE = "usage: dump_serato_frames.py <mp3>"
MARKERS2 = "Serato Markers2"
VERSION_LEN = 2  # Markers2 data: 2 version bytes, then base64 text, then NUL padding


def hex_lines(data: bytes, width: int = 16) -> list[str]:
    return [f"  {offset:06x}  {data[offset:offset + width].hex(' ')}"
            for offset in range(0, len(data), width)]


def decode_markers2(data: bytes) -> bytes | None:
    """The base64 payload of a "Serato Markers2" frame, or None if it does not decode."""
    text = data[VERSION_LEN:].split(b"\x00", 1)[0].replace(b"\n", b"")
    padding = b"A==" if len(text) % 4 == 1 else b"=" * (-len(text) % 4)
    try:
        return base64.b64decode(text + padding)
    except (binascii.Error, ValueError):
        return None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(USAGE)
        return 2
    path = Path(argv[0]).expanduser()
    if not path.is_file():
        print(f"No such file: {path}")
        return 1
    try:
        tags = MP3(str(path), translate=False).tags
    except MutagenError:
        print(f"{path.name} is not an mp3 file (or it is damaged).")
        return 1

    frames = [f for f in (tags.getall("GEOB") if tags is not None else [])
              if f.desc.startswith("Serato")]
    if not frames:
        print(f"{path.name}: no Serato frames.")
        return 0
    print(f"{path.name}: {len(frames)} Serato frame{'s' if len(frames) != 1 else ''}")
    for frame in frames:
        print()
        print(f"{frame.desc}  ({len(frame.data)} bytes)")
        print("\n".join(hex_lines(frame.data)))
        if frame.desc == MARKERS2:
            payload = decode_markers2(frame.data)
            if payload is None:
                print("  (the base64 payload does not decode)")
            else:
                print(f"{frame.desc}, decoded payload  ({len(payload)} bytes)")
                print("\n".join(hex_lines(payload)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
