"""Copy an mp3 and write eight test cues into the copy, for the laptop cue checks.

    uv run python scripts/check/write_test_cues.py <mp3> <out_dir>

The cues are named C1 to C8, on pads 1 to 8, at 0:05, 0:30, 1:00, 1:30, 2:00, 2:30, 3:00 and
ten seconds before the end. They are written with the same code the tool uses
(trackprep.serato.write_cues). The original file is never changed.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from mutagen import MutagenError
from mutagen.mp3 import MP3

from trackprep.models import Cue
from trackprep.serato import has_cues, write_cues

USAGE = "usage: write_test_cues.py <mp3> <out_dir>"
FIXED_TIMES = [5, 30, 60, 90, 120, 150, 180]
FROM_END = 10
MIN_SECONDS = 200
# Serato's own first eight hot cue colors.
COLORS = ["#CC0000", "#CC4400", "#CC8800", "#CCCC00", "#88CC00", "#44CC00", "#00CC00", "#00CC44"]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print(USAGE)
        return 2
    source, out_dir = Path(argv[0]).expanduser(), Path(argv[1]).expanduser()

    if not source.is_file():
        print(f"No such file: {source}")
        return 1
    try:
        duration = MP3(str(source)).info.length
    except MutagenError:
        print(f"{source.name} is not an mp3 file (or it is damaged); pick another track.")
        return 1
    if duration < MIN_SECONDS:
        print(f"{source.name} is {duration:.0f} seconds long; pick a track of at least "
              f"{MIN_SECONDS} seconds so all eight cues fit.")
        return 1
    if out_dir.exists() and not out_dir.is_dir():
        print(f"{out_dir} is a file, not a folder; give a folder for the copy.")
        return 1
    if out_dir.resolve() == source.parent.resolve():
        print("Give a different folder from the track's own, so the original is never changed.")
        return 1

    copy = out_dir / source.name
    made_copy = False
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        made_copy = not copy.exists()
        if made_copy:
            shutil.copy2(source, copy)
        if has_cues(copy):
            if made_copy:
                copy.unlink()
                print(f"{source.name} already has cues of its own; pick a track with no cues, "
                      "or remove its cues in Serato first.")
            else:
                print(f"{copy} already has cues; delete that copy, or give another folder, "
                      "and run this again.")
            return 1

        times = [*FIXED_TIMES, duration - FROM_END]
        cues = [Cue(pad, float(t), f"C{pad}", COLORS[pad - 1]) for pad, t in enumerate(times, 1)]
        written = write_cues(copy, cues)
    except (ValueError, OSError, MutagenError) as e:
        if made_copy:
            copy.unlink(missing_ok=True)
        print(f"Could not write the test cues into {copy}: {' '.join(str(e).split())}")
        return 1
    if not written:
        print(f"Nothing written: the file already has cues ({copy}).")
        return 1
    print(f"Wrote 8 cues into {copy}:")
    for cue in cues:
        minutes, seconds = divmod(cue.seconds, 60)
        print(f"  pad {cue.pad}  {cue.name}  {int(minutes)}:{seconds:06.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
