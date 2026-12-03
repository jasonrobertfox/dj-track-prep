# Drive intake folder and unzip step -- short design

2026-11-30. Small change. First of three pieces; the other two (running the backlog, checking
the library against the "party music" playlist) get their own designs.

## What changed after this was written (same day)

Jason said "start building" before approving this text, and changed three things on the way:

- **Covers are kept.** A zip's cover image goes into each mp3 from it that has no picture.
  The "dropped with the zip" line below no longer applies to cover images.
- **The playlist check and a status page were built in the same pass**, ahead of the backlog
  run. The playlist is read from YouTube Music's own endpoint with no key (the regular
  YouTube view of the playlist proved wrong), and it only ever adds to the record.
- **Cues stay Serato-only for now.** He will keep practising in Serato; a converter to
  rekordbox XML comes at upgrade time.

The install-script change described under Folders was not made. `docs/decisions.md` R46-R52
is the record of what was built.

## Why

Jason has a pile of downloaded songs, some still in zips, and wants one place all music starts
from: `C:\Users\Jason Fox\My Drive\DJ Music\intake`. Today the tool watches
`~/Music/TrackPrep/Inbox` and treats a zip as "not an mp3".

## Goals

- All four folders live under `My Drive\DJ Music` on Google Drive (Jason's call, 2026-11-30):
  `intake`, `Set Bucket`, `Originals`, `Needs attention`.
- A zip dropped in `intake` is opened, its music lands in `intake`, and the zip is removed.
- The tracks then go through the pipeline exactly as if they had been dropped in by hand.

## Not goals

- No downloading or fetching of audio. The hard rule stands: the tool starts from files on disk.
- No other archive types (rar, 7z). They park in `Needs attention` as today.
- No converting wav or flac to mp3.

## Must not happen

- A zip is deleted while any song in it is not safely out.
- An extracted file overwrites a file already in `intake`.
- The pipeline picks up a half-extracted mp3.

## Approaches

1. **Zip as one more file type in the pipeline (picked).** The watcher already waits for a file
   to stop changing and hands it over once. `Pipeline.process` gets a `.zip` branch that calls
   a new `unzip.py`. Extracted files appear in `intake` and the watcher finds them on its next
   polls. Least new machinery; reuses the "wait until settled" and "do not retry a stuck file"
   rules that already exist.
2. A separate unzip pass in the watcher before each poll. Works, but duplicates the settle and
   retry logic the watcher already applies per file.
3. A one-off `trackprep unzip` command. Fine for today's four zips, but every later zip would
   need a manual step.

## Design

### Folders

- New setting `inbox_name` (default `"Inbox"`). `Settings.inbox` becomes `root / inbox_name`.
- Jason's config: `root = "/mnt/c/Users/Jason Fox/My Drive/DJ Music"`, `inbox_name = "intake"`.
- *My call:* `install_wsl.sh` writes those two values when `My Drive/DJ Music` exists under the
  Windows home, and falls back to `Music/TrackPrep` with `Inbox` otherwise.
- *My call:* user-facing text (README, log lines, CLI help) says "the intake folder" where it
  said "Inbox". Code names (`settings.inbox`, `inbox_file`) stay.
- Note: in crate mode the Serato folder is looked for beside the root, so it would be
  `My Drive/_Serato_`. Default is folder mode, so nothing changes today.

### Unzip (`src/trackprep/unzip.py`)

`unpack(zip_path, inbox) -> list[Path]`, called from `Pipeline.process` for a `.zip`.

1. Open the zip and run its built-in integrity check. Not a zip, damaged, or
   password-protected: park the zip in `Needs attention` untouched, with a reason.
2. Sort the entries by kind:
   - **Audio** (mp3, wav, flac, aiff, aif, m4a, aac, ogg, wma) and **nested zips**: kept.
   - **Junk** (`__MACOSX/`, `._*`, `.DS_Store`, `Thumbs.db`, `desktop.ini`) and everything
     else (cover images, text, pdf): dropped with the zip. *My call.*
3. No kept entries: park the zip with "No music in this zip". Never deleted.
4. Write every kept entry into `intake` under a hidden `.trackprep-*.tmp` name (the watcher
   ignores those), using only the entry's file name, never its folder path. Check each
   written size against the zip's own record.
5. When all are written, give each its real name in one step. A name already taken gets
   ` (2)`, ` (3)` and so on. Never an overwrite.
6. Only then delete the zip.
7. Any failure in 4: remove the hidden files written so far and park the zip untouched.

What follows is existing behaviour: mp3s process normally; wav, flac and the rest park in
`Needs attention` as "Not an mp3 file"; a nested zip is unpacked on a later poll; a song
already processed before parks as "Already processed as ...".

### Records

- `docs/decisions.md`: new entries for the Drive root, the unzip step, and dropping non-audio
  zip contents, each with its "if wrong" line.
- `docs/laptop-checklist.md`: add a zip to the first-run test.
- `CLAUDE.md` and `README.md`: folder location and names.

## Tests

`tests/test_unzip.py`: mp3s extracted and zip removed; folders inside the zip flattened; name
clash gets a number; junk dropped; damaged zip parked untouched; password zip parked; zip with
no music parked; failure mid-extract leaves no stray files and keeps the zip; nested zip lands
in intake; a path-escaping entry name (`../../x.mp3`) lands in intake by its file name only.
`tests/test_config.py`: `inbox_name` default and override. `tests/test_pipeline.py`: a zip is
routed to unzip, not parked as "Not an mp3".

## Left to the builder

Exact reason wording, the `ProcessResult` returned for a zip, helper names, and whether the
free-disk check before extracting is worth adding.
