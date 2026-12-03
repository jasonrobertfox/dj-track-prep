"""The one way trackprep changes a music file that already exists, and the hidden temp
files it and the filing code use.

mutagen rewrites a tag in place and may shift the whole audio payload, so a save cut off
part way (WSL killed, Windows shut down, the drive dropped) can leave a broken file. Instead
the file is copied to a hidden temp file beside it, the copy is saved and flushed to disk,
and the copy is swapped in with one rename. The file on disk is always either the old one
or the new one, never half of each.
"""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Callable

TEMP_PREFIX = ".trackprep-"
TEMP_SUFFIX = ".tmp"


def make_temp(folder: Path) -> Path:
    """A new empty hidden temp file in `folder`.

    The name is short and fixed in shape (`.trackprep-<random>.tmp`), so it fits beside a
    track whose own name is already at the filename length limit, and it does not end in
    .mp3, so folder watchers and DJ software ignore it.
    """
    fd, name = tempfile.mkstemp(dir=folder, prefix=TEMP_PREFIX, suffix=TEMP_SUFFIX)
    os.close(fd)
    return Path(name)


def save_atomically(path: Path, save: Callable[[Path], None]) -> None:
    """Change the file at `path` by running `save` on a copy, then swapping the copy in.

    `save(copy)` writes the changes into the copy. The copy is flushed to disk, renamed over
    `path` with os.replace, and the folder is flushed so the rename survives a crash. On any
    failure the copy is removed and `path` is left byte for byte as it was. On Windows the
    rename fails with PermissionError while another program holds the file open; that too
    leaves `path` untouched.

    Each call copies the whole file once, so a change across many tracks (a vocabulary
    rename on the review page) copies each of them once.
    """
    path = Path(path)
    tmp = make_temp(path.parent)
    try:
        shutil.copy2(path, tmp)
        save(tmp)
        fsync_file(tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            # copy2 brings a read-only flag along, and Windows will not delete such a file:
            # without this a failed save beside a read-only track leaves a whole copy of it.
            os.chmod(tmp, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        tmp.unlink(missing_ok=True)
        raise
    fsync_dir(path.parent)


def fsync_file(path: Path) -> None:
    """Flush the file's contents to disk.

    Linux flushes through a read-only handle. Windows refuses that (EBADF), so there the
    file is opened for update instead; nothing is written through either handle.
    """
    try:
        with open(path, "rb") as f:
            os.fsync(f.fileno())
    except OSError:
        with open(path, "rb+") as f:
            os.fsync(f.fileno())


def fsync_dir(folder: Path) -> None:
    """Make a rename or a new name in `folder` durable; skipped where directories cannot be
    opened (Windows)."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
