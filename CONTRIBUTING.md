# Working on trackprep

This is for anyone who wants to help with the code. [README.md](README.md) is how to *use* it.
Read this, then [`docs/decisions.md`](docs/decisions.md) before you change how anything
behaves: every judgment call is written down there with what it costs if it is wrong.

## What it is

A personal tool for one DJ. Drop an mp3 into a folder and it comes out ready to play:

- a clean `Artist - Title (Version).mp3` name and tags,
- the key as a Camelot code (`8A`), the tempo, an energy score `E1`-`E10`,
- mood words (dirty, filthy, chill, fresh...) in the genre field, learned from corrections,
- a cover image, and leveled volume,
- hot cues at the section changes (Breakdown, Drop, Chorus...), a start marker, and any
  loops he sets by hand,

then files it in `Set Bucket` and shows it on a review page (FastAPI, port 8765) that works
from a phone on the home network. Tap to correct; corrections go straight into the file.

<p><img src="docs/images/review-list.png" width="300" alt="The review list on a phone">
<img src="docs/images/deck.png" width="300" alt="A track's deck: zoomed waveform, stems, loops"></p>

On the left, the list: each track's cue codes in time order (S = start, B = Breakdown,
D = Drop, V = Verse, C = Chorus, a number for a repeat, "?" when no second listener agreed)
and a small waveform coloured by its lows, mids and highs. On the right, a track's deck: the
waveform close up, scrolling under a fixed line as it plays, with beat lines, cue markers and
saved loops (gold). Cues can be dragged and snapped to a beat; stems switch on and off while
it plays; a bar count starts a loop that can be slid a beat and saved.

## The one rule that is not up for discussion

**The tool starts from an mp3 already on disk.** No code downloads, rips or converts audio
from a streaming service or converter site, and no hook into one. Please do not add one.

## How it fits together

```mermaid
flowchart LR
    A[intake folder] -->|watcher.py| B[pipeline.py]
    B --> C[analysis.py<br>tempo, key, beats]
    B --> D[structure.py<br>sections + stems<br>all-in-one model]
    B --> E[moods.py<br>CLAP embedding]
    C & D --> F[cues.py<br>pick cues]
    F --> G[agreement.py<br>3 other listeners vote]
    B --> H[loudness.py / framegain.py<br>leveling]
    G --> I[serato.py<br>cue tags]
    B --> J[tags.py<br>ID3 tags, name]
    I & J --> K[Set Bucket]
    B --> L[(store.py<br>SQLite)]
    L --> M[web/app.py<br>review page]
    M -->|corrections.py| K
    N[recue.py<br>background worker] --> L
    N --> K
```

| Module | What it does |
|---|---|
| `pipeline.py` | Runs one file through every step. `watcher.py` feeds it from the intake folder; `unzip.py` opens zips there. |
| `analysis.py`, `energy.py` | Tempo, key, beats, energy, per-bar levels and bands. |
| `structure.py` | The section model (all-in-one, with Demucs stems). Keeps small stem previews for the page. |
| `cues.py` | Chooses cues. `MODEL_VERSION` is the version of these rules. |
| `agreement.py` | Checks each section change with three other listeners (signal, CLAP, a band change). |
| `recue.py` | Background worker: brings every track up to the current `MODEL_VERSION`, one at a time, with the page up. |
| `serato.py` | Serato hot cues, saved loops and crate. Always use its `_Markers2`, never serato-tools' `TrackCuesV2` directly (it cannot read back a long frame). |
| `tags.py`, `titles.py` | ID3 tags, names, filing. `atomic.py` is the one safe way to change a music file. |
| `moods.py` | Mood guesses from CLAP, then learned from corrections. |
| `loudness.py`, `framegain.py` | Volume leveling: the only code that changes audio bytes. |
| `covers.py`, `artwork.py`, `lookup.py` | Cover images, optional online lookup. |
| `playlist.py`, `status.py` | Reads a public YouTube Music playlist (names only) and shows which songs have a file. |
| `store.py` | SQLite: tracks, cues, loops, embeddings, vocabulary. |
| `web/app.py`, `web/corrections.py` | The review page and every change it can make. Templates are server-rendered Jinja with plain JavaScript; `_exact.js` is the Web Audio player. |

## Setting up

Python 3.11. `ffmpeg` must be on the PATH.

```bash
git clone https://github.com/jasonrobertfox/dj-track-prep && cd dj-track-prep
uv sync                    # core; add --extra models for the real models (torch, ~GBs)
uv run pytest -q           # the whole suite, 5 to 10 minutes
uv run pytest tests/test_cues.py -q
```

On plain Windows without `uv` on the PATH: `py -3.12 -m uv sync`, then
`.venv/Scripts/python -m pytest -q`. Six tests need Linux and fail on Windows (listed at
the end of the 2026-11-30 section of `docs/decisions.md`).

The tests use a fake section model and a fake embedder, so they run without the models.
That also means they cannot catch a broken model: check a real track when anything about
the models changes.

To try the page without the models, on a copy of a music folder:

```bash
uv run trackprep page      # review and status pages only, http://localhost:8765
```

Settings and the database live in `~/.trackprep/` (`config.toml`, `trackprep.db`). Point
`root` and `db_path` in `config.toml` at a scratch folder so you never work on a real
library by accident.

## Things that must stay true

Each of these was a bug or a near miss. Tests guard most of them.

- **Never damage a music file.** Every write to an existing file goes through
  `atomic.save_atomically` (copy, change the copy, swap it in). New files arrive under a
  hidden name and take the real one in one step.
- **Never overwrite a cue or loop that exists** unless the tool wrote it. A cue moved by
  hand on the page is marked `edited` and the tool never moves it again.
- **Never revert edits made in the DJ software**, and never replace artwork the tool did
  not make.
- **The tool never picks a loop.** Loops are only ever set by hand.
- **Cue names come from one set of eight** (`cues.NAMES`). Do not add one without asking.
- **To change how cues are chosen**: change the rules, raise `cues.MODEL_VERSION`. The
  worker updates every track in the background. Never take the page down for a batch job.
- **Works offline.** Models load from the local cache; the online lookup is optional.
- **The playlist only adds**, and a zip is deleted only after everything in it is out.

## Good places to start

- **rekordbox export.** The DJ is moving to an XDJ-RX3, a standalone unit that plays from a
  USB stick prepared by rekordbox and does not read Serato's cue tags. Cues, the start
  marker (a memory cue there) and loops need to go into a rekordbox XML file. Not designed
  yet: talk it through before building. See "Open design question" in `CLAUDE.md`.
- **Loops in Serato DJ Pro.** Saved loops are written to the published format but have never
  been opened in Pro (the DJ runs Lite). See R108.
- **Bar-line phase.** Several of the DJ's own cue corrections were one or two beats, where
  the beat tracker put the bar line in the wrong place. A second beat tracker as a check
  is an open idea.
- **Using the stems for cues**: vocals in and out, the kick apart from the bass, how big a
  drop is. The stems are measured for every track already (R95).

## Style

- Plain, direct words in the UI, the docs and commit messages. No em dashes (use `--`).
- Comments and docstrings say *why*, in sentences.
- One test file per module in `tests/`. Write the test that would have caught the bug.
- Check a test run's exit status; do not pipe pytest through `tail`.
