"""Print the hot cues stored in an mp3, for the laptop cue checks.

    uv run python scripts/check/read_cues.py <mp3>

Prints pad, name, time (m:ss.mmm) and color of every cue in the "Serato Markers2" frame,
the frame Serato DJ reads hot cues from.
"""
from __future__ import annotations

import sys
from pathlib import Path

from mutagen import MutagenError

from trackprep.serato import has_cues, read_cues

USAGE = "usage: read_cues.py <mp3>"


def format_time(seconds: float) -> str:
    """65.5 -> "1:05.500"."""
    millis = round(seconds * 1000)
    minutes, millis = divmod(millis, 60_000)
    return f"{minutes}:{millis // 1000:02d}.{millis % 1000:03d}"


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
        cues = read_cues(path)
        any_cues = has_cues(path)
    except MutagenError:
        print(f"{path.name} is not an mp3 file (or it is damaged).")
        return 1

    if not cues:
        if any_cues:
            print(f"{path.name}: no cues in the Serato Markers2 frame, but the older "
                  "Serato Markers_ frame holds some.")
        else:
            print(f"{path.name}: no cues.")
        return 0
    print(f"{path.name}: {len(cues)} cue{'s' if len(cues) != 1 else ''}")
    print("pad  name  time  color")
    for cue in cues:
        print(f"{cue.pad}  {cue.name}  {format_time(cue.seconds)}  {cue.color}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
