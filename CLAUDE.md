# trackprep

A personal tool for Jason Fox. It takes an mp3 dropped into a folder and makes it ready for DJ
software: clean `Artist - Title (Version).mp3` name, mood words in the genre field, an energy
score, a cover image, leveled volume, and cue points at section changes. It files the track in
a `Set Bucket` folder and shows it on a local review page where he taps to correct it.

It was built in one long session by a coordinator with Opus implementers and reviewers, task
by task with a review after each. Development continues here in Claude Code.

## Hard rule

**The tool starts from an mp3 already on disk. No code downloads, converts, or fetches audio
from any streaming service or converter site.** This was settled at the start and is not to be
reopened by adding a downloader, a ripper, or a hook into a converter website.

## Where things stand

- `main` holds everything to date (merged 2026-12-03 as a pause point, PR #1): the first build
  plus the Drive intake, zips, playlist check and `/status` page (R46-R52) and all later work
  through R115. About 1350 tests; the only failures on Windows are the six Linux-only ones.
  New work goes on a branch off `main`.
- Jason's music lives in `My Drive/DJ Music` under his Windows home (`intake`, `Set Bucket`,
  `Originals`, `Needs attention`). All music starts in `intake`.
- His PC has no WSL. The core install runs on plain Windows from `.venv` (`py -3.12 -m uv sync`;
  `uv` is not on the PATH), with the config in his Windows home. Run things as
  `.venv/Scripts/trackprep ...` and `.venv/Scripts/python -m pytest`. Six older tests fail
  there because they need Linux; see the end of the 2026-11-30 section of `docs/decisions.md`.
  Both models are installed there too (torch CPU, transformers, all-in-one-infer, plus
  `torchaudio==2.11.1` added by hand, see R61), so `run` and `process` work without WSL.
- On that PC the tool runs at logon from the Task Scheduler task "TrackPrep"
  (`scripts/register_startup_windows.ps1`, R115), not through the app's preview server or a
  process started from a Claude session (both stop with the app). Its output goes to
  `run-output.log` and `run-errors.log` beside the database. Restart it after code changes:
  `Stop-ScheduledTask TrackPrep`, then `Start-ScheduledTask TrackPrep`. Never install the
  venv's Python under `AppData` from inside the Claude app: Windows keeps it private to the
  app (R115).
- **Cues follow a versioned cue model in the background (R97).** To change how cues are
  chosen: change the rules, raise `cues.MODEL_VERSION`, restart the tool. The worker in
  `recue.py` updates every track with the page up. Never stop the page for a batch
  re-cue, and never run `rewrite-cues --repick` over the library for a model change.
  Jason was locked out of the page by exactly that and said so.
- `progress.py` holds what the pipeline is doing now; `/status` shows it live. `flags.py`
  holds the review flag sentences. The review page edits name and key and removes tracks.
  Each row links to a cue page (`/tracks/<id>/cues`) that previews cues and phrases and
  only reads (R80-R81).
- The mood model is `laion/larger_clap_general`. Do not go back to `larger_clap_music`: that
  published checkpoint is untrained (R69). The tests use a fake embedder, so they cannot
  catch a broken model; check a real track when anything about the model changes.
  `trackprep reguess` redoes embeddings, mood guesses and missing keys for processed tracks.
- Key tags are Camelot codes (`8A`); names come from the playlist entry when one clearly
  belongs to the file; each track carries review flags. See R57-R61.
- Cues, up to eight hot cues. Pads 1 to 4 (Jason's controller is a 4-pad DDJ-SB2) have
  jobs (R117): 1 Beat in where the kick first comes in, 2 the first Breakdown, 3 the Drop
  out of it, 4 the most useful of the rest; the rest on 5 to 8 in time order. A first
  breakdown to drop that is not 8, 16 or 32 bars is flagged. The Start is a marker of its own
  (pad 0 in the record, never a hot cue, R106); it is also kept in the file as the text
  tag `TXXX:TRACKPREP_START` (R107). Names come from one set of
  eight (`cues.NAMES`): Start, Beat in, Verse, Chorus, Drop, Breakdown, Outro, Cue. Do not
  add a name without asking Jason: he cut the list down ("It's too many things"). A
  section with the kick and bass out is a Breakdown and the return is a Drop, measured
  from the audio (`Analysis.bar_levels`, R82). Use DJ terms with Jason, and read up before
  naming or designing anything musical: R82 exists because that was skipped.
  `agreement.py` checks each section change with three other listeners (the plain signal,
  CLAP, and a change in the low, mid or high band); a cue none hears ends in "?" and the
  track is flagged. Cues sit on the section model's own bar (the band-change shift was
  withdrawn, R106) and show as short codes (S, B, D, D2). See R75-R106. On the
  laptop, Google Drive showed the library as read only in Serato (likely streamed files,
  not confirmed).
- **Almost nothing has run on real hardware.** Jason loaded the first batch in Serato on
  his laptop once (2026-11-30) and found the cues confusing (since reworked, not re-checked).
  Not on the controller, not the install scripts on Windows. `docs/laptop-checklist.md` is the first-run test and
  has not been worked through. Expect it to find things.
- Read `docs/decisions.md` before changing behaviour. It lists every judgment call made during
  the build, what each costs if wrong, what was reviewed and left alone, and what was never
  tested.

## Open design question: the upgrade target changed

The build assumed the later upgrade was a Serato controller (written as "DDJ-SX3" in the
design doc and plan), so cues are written as Serato tags, eight per track.

Jason has since said the upgrade he means is the **XDJ-RX3**, a standalone unit, and that he
wants to stop DJing from a laptop. That changes the picture:

- Standalone, the XDJ-RX3 plays from a USB drive prepared by rekordbox (Export mode). It does
  not read Serato's cue tags from the files.
- Connected to a computer, it also works as a controller for rekordbox or Serato DJ Pro, so the
  current Serato tags would still work in that mode only.
- The tool writes nothing rekordbox can use for cues today. Titles, genre (mood words),
  comment (energy), key, cover art and leveled audio are ordinary tags and carry over as they are.

So the main piece of future work is getting cues and structure into rekordbox, most likely by
writing a rekordbox XML file it can import. This has not been designed. Talk it through with
Jason before building; do not assume the Serato path stays the primary one.

## Layout

- `src/trackprep/` -- the package.
  - `pipeline.py` runs one file through everything; `watcher.py` feeds it from the intake folder.
  - `unzip.py` -- opens a zip dropped in the intake folder.
  - `playlist.py` -- reads a public YouTube Music playlist (names only). `status.py` -- pairs
    playlist entries with files and says which step each song is at.
  - `titles.py`, `tags.py` -- names and ID3 tags. `atomic.py` -- the one safe save.
  - `analysis.py`, `energy.py`, `structure.py`, `cues.py` -- tempo, key, energy, sections, cue picks.
  - `agreement.py` -- second and third opinions on where sections change.
  - `preview.py` -- the small listening copy the cue page plays.
  - `recue.py` -- the background worker that keeps cues on the current cue model.
  - `covers.py` -- real covers from the playlist's pictures (`trackprep covers`, R85).
  - `serato.py` -- Serato cue tags, saved loops and crate. Use its `_Markers2`, never
    serato-tools' `TrackCuesV2` directly: the library cannot read back a long frame (R108).
  - `moods.py` -- mood tagging (CLAP first guess, then learns from corrections).
  - `lyrics.py`, `lyrics_check.py` -- lyrics from each vocals stem with Whisper, checked
    against LRCLIB; kept in the record only (R111).
  - `twoway.py` -- cues changed in Serato come back into the record (R113).
  - `checks.py` -- second opinions on the key and the beat grid, from the stems (R114).
  - `loudness.py`, `framegain.py` -- volume leveling. The only code that changes audio bytes.
  - `artwork.py`, `lookup.py` -- cover image; optional online lookup.
  - `store.py`, `config.py`, `models.py`, `cli.py`.
  - `web/` -- the review page (FastAPI, server-rendered, port 8765).
- `tests/` -- one file per module.
- `scripts/install_wsl.sh`, `scripts/register_startup.ps1` -- install on the Windows laptop.
- `scripts/check/` -- helpers the laptop checklist uses.
- `docs/superpowers/specs/` and `plans/` -- the original design and build plan. Historical;
  where they disagree with the code or with `docs/decisions.md`, those win.

## Running it

It targets Python 3.11 under WSL2 Ubuntu 24.04 on a Windows laptop, and reads and writes the
Windows Music folder (`TrackPrep/Inbox`, `Set Bucket`, `Originals`, `Needs attention`).
Settings and the database live in `~/.trackprep/`.

    uv sync                       # core install; add --extra models for the real models
    uv run pytest -q              # full suite, about 5 minutes
    uv run pytest tests/test_tags.py -q
    uv run trackprep run          # watcher plus review page
    uv run trackprep page         # review and status pages only, no models needed
    uv run trackprep playlist     # read the playlist, list songs with no file yet
    uv run trackprep unzip        # open every zip in the intake folder, no models needed
    uv run trackprep process <file.mp3>
    uv run trackprep covers       # real covers from the playlist's pictures (needs internet)
    uv run trackprep stems        # measure stems for tracks processed before R95 (slow)
    uv run trackprep rewrite-cues --all

`ffmpeg` must be on the PATH (leveling and several tests use it). Check a test run's exit
status directly; do not pipe pytest through `tail` or `head`.

## Things that must stay true

Each of these was a bug or a near miss during the build.

- **Never damage a music file.** Every write to an existing music file goes through
  `atomic.save_atomically`. New files reach their folder under a hidden temporary name and take
  the real name in one step.
- **Leveling keeps a change only if every check passes**, and only ever touches the pipeline's
  private working copy. A refusal leaves the track at its own level; it never fails the track.
- **The title tag ends with the key** ("Song - 8A", R117; it was at the front, R113); the
  file name does not. A title
  changed in the DJ software is never rewritten.
- **Never overwrite a cue that exists.** Auto cues fill empty pads only. `rewrite-cues` needs
  `--replace` to do otherwise. The one exception is what Jason does himself on the review page:
  move, add, rename, delete, or drag to another pad (R93, R109). That is saved and marked
  `edited`, and no later cue model changes its time, pad or name; a deleted pick never comes
  back. Colors follow names (settings page); a color set in Serato is never undone.
  What Jason changes in Serato comes back into the record as his (`by = "serato"`, R113).
- **Never replace artwork the tool did not make**, and never revert edits made in the DJ
  software. Review-page corrections write only mood words, the energy comment and the tool's
  own cover, plus the artist, title or key when Jason types a new one there (R63), the
  start marker's own tag when he moves the Start (R107), and a saved loop he sets or
  deletes on the deck (R108).
- **The tool never picks a loop, and never writes over or removes one it did not write.**
  Jason was offered automatic mix-in and mix-out loops and chose "Only ones I set" (R108).
- **Works offline.** Models load from the local cache only. The online lookup is optional and
  off without a key.
- **The playlist only adds.** Nothing in the library is ever removed or changed because of the
  playlist, and the library may hold songs the playlist does not. The playlist check is
  optional; a failed read keeps the last list.
- **A zip is deleted only after everything in it is safely out.**
- **No lock-in, no subscriptions, no service that needs the internet to play music.**

## Working with Jason

- Plain, direct, short. No em dashes; use `--`.
- Give options and a recommendation; he makes the call.
- His mood words: dirty, filthy, chill, cool down, exotic, erotic, fresh. He thinks about music
  by mood and energy, not genre names.
