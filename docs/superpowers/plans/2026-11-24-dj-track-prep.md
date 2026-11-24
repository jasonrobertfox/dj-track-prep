# DJ Track Prep Tool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An mp3 dropped into an `Inbox` folder comes out renamed, tagged with Jason's mood words and an energy score, carrying up to eight Serato cue points, and sitting in his `Set Bucket`, with a browser page for correcting the tags.

**Architecture:** One Python package, `trackprep`, running inside WSL2 on Jason's Windows laptop. A polling watcher hands each new file to a pipeline of small single-purpose modules (title cleanup, analysis, cue picking, Serato tag writing, mood tagging). State lives in one SQLite file. A small FastAPI app serves the review page. The two heavy models (section detection, audio embedding) sit behind protocols so every test runs with fakes.

**Tech Stack:** Python 3.11 (via `uv`), `mutagen`, `serato-tools`, `librosa`, `torch` (CPU), `transformers` (CLAP), `all-in-one-infer` (section detection, confirmed in Task 1), `scikit-learn`, `pyacoustid` + `musicbrainzngs`, `Pillow`, `fastapi` + `uvicorn` + `jinja2`, `sqlite3`, `pytest`, `ffmpeg`.

**Spec:** https://claude.ai/artifact/SikMRKcXgFzm2vWHzBab3e ("DJ Track Prep Tool -- Design"). Task 2 exports a markdown copy to `docs/superpowers/specs/2026-11-24-dj-track-prep-design.md` so it travels with the repo.

## Global Constraints

- The tool starts from an mp3 already on disk. No code downloads, converts, or fetches audio from any streaming service or converter site.
- Fully offline at play time and at prep time. The only network call is the optional title lookup, and the pipeline must succeed without it.
- No subscription, account, or API the tool depends on to keep working.
- Tags and cues live in the mp3 file. The SQLite file is a working record, never the only copy of something the DJ software needs.
- Never overwrite cues that already exist in a file.
- Every track processed today must work on an 8-pad Serato DJ Pro controller (DDJ-SX3) with no reprocessing.
- Starting vocabulary, exactly: `dirty`, `filthy`, `chill`, `cool down`, `exotic`, `erotic`, `fresh`. `dirty` and `filthy` are one scale: a track gets one or neither.
- Filename pattern: `Artist - Title (Version).mp3`.
- Genre field: mood words joined with `, ` (comma, space). Comment field: `E1` to `E10`.
- Folder names, exactly: `Inbox`, `Set Bucket`, `Originals`, `Needs attention`.
- A file the tool cannot process goes to `Needs attention` with a one-line reason. Nothing is dropped silently.
- The untouched original is always kept in `Originals`.
- Every processed track carries an embedded cover image. Artwork already in a file is never replaced.
- No em dashes in any user-facing copy; use `--`.

## Calls made in this plan (beyond the spec)

- Music root is `C:\Users\<user>\Music\TrackPrep\` (`/mnt/c/Users/<user>/Music/TrackPrep/` inside WSL). Database and config live in `~/.trackprep/` on the Linux side, because SQLite on `/mnt/c` locks badly.
- The review page gets a "Looks right" button. A track only counts as a training example once Jason has edited it or tapped that button.
- All eight cues are also saved in SQLite, with a `trackprep rewrite-cues` command, so cues 5 to 8 can be restored if Serato DJ Lite ever strips them.
- Tracks longer than 15 minutes skip section detection and get pads 1 and 8 only.
- Review page port is 8765.

## Review Focus

1. **A file still being copied into `Inbox`.** Expect the tool to wait until the file stops growing, not process half a file. Test in Task 10.
2. **Two different files that clean to the same name.** Expect the second to land as `Artist - Title (2).mp3`, never overwrite the first. Test in Task 4.
3. **Filenames with no `Artist - Title` shape, characters Windows forbids, or non-Latin text.** Expect a cleaned name that is legal on Windows and never a crash. Test in Task 3.
4. **A track with no clear sections** (ambient, under 30 seconds, or one long groove). Expect pads 1 and 8 to be set and the rest left empty, not cues at arbitrary spots. Test in Task 5.
5. **The mp3 is open in Serato when the tool tries to write to it.** Expect three retries 2 seconds apart, then `Needs attention` with the reason "File is in use by another program". Test in Task 9.

---

## File Structure

```
pyproject.toml
src/trackprep/
  config.py      # paths, vocabulary defaults, settings from ~/.trackprep/config.toml
  models.py      # dataclasses shared across modules
  store.py       # SQLite: tracks, cues, embeddings, tags, vocabulary
  titles.py      # filename/tag parsing and cleanup (pure)
  tags.py        # ID3 read/write, rename, collision handling
  energy.py      # energy score 1-10 and per-block energy curve
  structure.py   # StructureModel protocol, AllInOne adapter, energy fallback
  analysis.py    # analyze(path) -> Analysis (bpm, key, beats, sections, energy)
  cues.py        # pick_cues(analysis) -> list[Cue] (pure)
  serato.py      # read/write Serato cue tags, crate membership
  moods.py       # Embedder protocol, first guess, learned per-word models
  artwork.py     # read embedded art, generate a cover when a track has none
  lookup.py      # optional fingerprint lookup
  pipeline.py    # process one file end to end, failure handling
  watcher.py     # poll Inbox, stable-size check
  cli.py         # trackprep run | process | rewrite-cues
  web/app.py     # review page routes
  web/templates/review.html
tests/           # one test file per module, conftest.py with audio fixtures
scripts/spike/   # Task 1 only, deleted in Task 2
scripts/install_wsl.sh
scripts/register_startup.ps1
docs/spike-findings.md
```

Shared dataclasses, defined once in `models.py` (Task 2) and used by every later task:

```python
@dataclass(frozen=True)
class TrackName:  artist: str; title: str; version: str | None
@dataclass(frozen=True)
class Section:    start: float; end: float; label: str          # seconds
@dataclass(frozen=True)
class Analysis:
    duration: float; bpm: float; key: str | None
    beats: list[float]; downbeats: list[float]
    sections: list[Section]
    energy: int                                   # 1..10
    energy_curve: list[tuple[float, float]]       # (block start seconds, mean RMS dB) per 8 bars
@dataclass(frozen=True)
class Cue:        pad: int; seconds: float; name: str; color: str   # pad 1..8, color "#RRGGBB"
@dataclass(frozen=True)
class Metadata:   artist: str; title: str; year: str | None; artwork: bytes | None   # from the optional lookup
```

---

### Task 1: Cue test on Jason's laptop (throwaway spike, human in the loop)

This task gates everything else. Its code is thrown away. It needs Jason at the laptop with the SB2 plugged in.

**Files:**
- Create: `scripts/spike/write_test_cues.py`, `scripts/spike/read_cues.py`, `scripts/spike/add_to_crate.py`, `scripts/spike/time_structure.py`
- Create: `docs/spike-findings.md`

- [ ] **Step 1: Write the four spike scripts.**
  - `write_test_cues.py <mp3> <out_dir>`: copies the mp3 to `out_dir`, then writes eight hot cues named `C1`..`C8` at 5, 30, 60, 90, 120, 150, 180 seconds and at duration minus 10 seconds, using `serato_tools.track_cues_v2.TrackCuesV2`. Refuses to run if the copy already has cues.
  - `read_cues.py <mp3>`: prints index, name and position of every hot cue in the file.
  - `add_to_crate.py <mp3> <crate_name>`: adds the file to a Serato crate with `serato_tools.crate.Crate`.
  - `time_structure.py <mp3>`: runs `all-in-one-infer` on CPU, prints bpm, the section list and elapsed minutes.
- [ ] **Step 2: Jason sets up the Linux layer.** Admin PowerShell: `wsl --install -d Ubuntu-24.04`, reboot, then in Ubuntu: `curl -LsSf https://astral.sh/uv/install.sh | sh`, `sudo apt install -y ffmpeg`, `uv venv --python 3.11`, `uv pip install serato-tools mutagen`.
- [ ] **Step 3: Write test cues** on a track Jason knows well, into `/mnt/c/Users/<user>/Music/TrackPrep/Set Bucket/`.
- [ ] **Step 4: Check in Serato DJ Lite** with the SB2. Drag `Set Bucket` onto the crates panel, load the track, press pads 1 to 4. Pass: all four jump to 0:05, 0:30, 1:00, 1:30. Then set nothing, close Serato.
- [ ] **Step 5: Run `read_cues.py`.** Pass: `C5`..`C8` are still listed.
- [ ] **Step 6: Set bucket visibility.** Copy a second mp3 into `Set Bucket`, reopen Serato. Does it appear without dragging the folder again? If not, close Serato, run `add_to_crate.py` for it, reopen, and check again.
- [ ] **Step 7: Run `time_structure.py`** after `uv pip install torch --index-url https://download.pytorch.org/whl/cpu` and `uv pip install all-in-one-infer`. If it will not install, try `allin1`, then record "fallback".
- [ ] **Step 8: Only if Step 4 or 5 failed,** repeat Steps 4 to 6 in Mixxx 2.4 or later (Library, right-click track, Metadata, Import From File Tags).
- [ ] **Step 9: Record results** in `docs/spike-findings.md` with exactly these keys:

```
CUE_TARGET: serato | mixxx
CUES_5_8_SURVIVE: yes | no
SETBUCKET_MODE: crate | folder
STRUCTURE_PACKAGE: all-in-one-infer | allin1 | fallback
MINUTES_PER_TRACK: <number>
```

- [ ] **Step 10: Gate.** If `CUE_TARGET` cannot be filled, stop and return to the design. Otherwise continue. `SETBUCKET_MODE` and `STRUCTURE_PACKAGE` select defaults in Tasks 6, 7 and 12.

---

### Task 2: Project skeleton, config, models, store

**Files:**
- Create: `pyproject.toml`, `src/trackprep/config.py`, `src/trackprep/models.py`, `src/trackprep/store.py`, `tests/conftest.py`, `tests/test_config.py`, `tests/test_store.py`
- Create: `docs/superpowers/specs/2026-11-24-dj-track-prep-design.md` (markdown export of the spec)
- Delete: `scripts/spike/`

**Interfaces:**
- Produces: the dataclasses above; `Settings` with `root: Path`, `inbox`, `set_bucket`, `originals`, `needs_attention` (properties under `root`), `db_path: Path`, `lookup_enabled: bool = True`, `setbucket_mode: str`, `structure_package: str`, `mood_prompts: dict[str, str]`; `load_settings(path: Path | None = None) -> Settings`; `Settings.ensure_folders() -> None`.
- Produces: `Store(db_path)` with `add_track(file_hash: str, path: Path, name: TrackName, analysis: Analysis) -> int`, `get_track(track_id) -> dict`, `find_by_hash(file_hash) -> int | None`, `recent_tracks(limit=100) -> list[dict]`, `save_cues(track_id, cues: list[Cue])`, `get_cues(track_id) -> list[Cue]`, `save_embedding(track_id, vec: np.ndarray)`, `get_embedding(track_id) -> np.ndarray`, `set_tags(track_id, words: set[str], energy: int, confirmed: bool)`, `get_tags(track_id) -> tuple[set[str], int, bool]`, `confirmed_examples() -> list[tuple[np.ndarray, set[str]]]`, `vocabulary() -> list[str]`, `add_word(word)`, `rename_word(old, new)`, `remove_word(word)`, `set_art_source(track_id, source: str)` and `get_art_source(track_id) -> str` where source is `"file"`, `"lookup"` or `"generated"`.
- Produces test fixtures in `conftest.py`: `make_mp3(tmp_path, seconds=30, kind="sine"|"clicks"|"silence", name="x.mp3") -> Path` built with `ffmpeg -f lavfi`; `settings(tmp_path) -> Settings` rooted in a temp dir.

- [ ] **Step 1: Write failing tests.**

```python
def test_default_vocabulary_is_the_seven_words(settings):
    assert Store(settings.db_path).vocabulary() == [
        "dirty", "filthy", "chill", "cool down", "exotic", "erotic", "fresh"]

def test_ensure_folders_creates_the_four_folders(settings):
    settings.ensure_folders()
    assert {p.name for p in settings.root.iterdir()} == {
        "Inbox", "Set Bucket", "Originals", "Needs attention"}

def test_cues_round_trip(settings, sample_analysis):
    s = Store(settings.db_path)
    tid = s.add_track("h1", Path("a.mp3"), TrackName("A", "B", None), sample_analysis)
    cues = [Cue(1, 0.5, "Start", "#CCCCCC"), Cue(8, 200.0, "End", "#8800CC")]
    s.save_cues(tid, cues)
    assert s.get_cues(tid) == cues

def test_rename_word_carries_existing_tags(settings, sample_analysis): ...
    # tag a track "fresh", rename_word("fresh", "crisp"), expect get_tags words == {"crisp"}

def test_unconfirmed_tracks_are_not_examples(settings, sample_analysis): ...
    # set_tags(..., confirmed=False) -> confirmed_examples() == []
```

- [ ] **Step 2: Run** `uv run pytest tests/test_config.py tests/test_store.py -v`. Expected: FAIL, modules not found.
- [ ] **Step 3: Implement** `pyproject.toml` (package `trackprep`, console script `trackprep = trackprep.cli:main`, Python `>=3.11,<3.12`), `models.py`, `config.py`, `store.py`. Embeddings are stored as float32 blobs. Default `mood_prompts`:

```python
{"dirty": "gritty, distorted, bass-heavy dance music",
 "filthy": "extremely heavy, aggressive, distorted bass music",
 "chill": "relaxed, mellow, laid-back music",
 "cool down": "calm, slow music for winding down after a peak",
 "exotic": "music with unfamiliar scales and instruments from far away",
 "erotic": "sensual, sultry, slow-burning music",
 "fresh": "clean, bright, crisp, exciting music"}
```

- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Export the spec** to the specs path, delete `scripts/spike/`, commit: `chore: project skeleton, config, store`.

---

### Task 3: Title cleanup

**Files:**
- Create: `src/trackprep/titles.py`, `tests/test_titles.py`

**Interfaces:**
- Produces: `clean_name(filename: str, artist_tag: str | None, title_tag: str | None) -> TrackName`; `format_filename(name: TrackName) -> str`.

- [ ] **Step 1: Write failing tests.**

```python
@pytest.mark.parametrize("raw, artist, title, version", [
    ("Artist - Song (Official Video) [HQ].mp3",            "Artist", "Song", None),
    ("03 - Artist - Song (Extended Mix) 320kbps.mp3",       "Artist", "Song", "Extended Mix"),
    ("Artist - Song (Somebody Remix) (Official Audio).mp3", "Artist", "Song", "Somebody Remix"),
    ("artist_-_song_title_[somesite.com].mp3",              "Artist", "Song Title", None),
    ("Artist – Song (Lyrics).mp3",                          "Artist", "Song", None),   # en dash separator
    ("just a name.mp3",                                     "Unknown Artist", "Just A Name", None),
    ("アーティスト - 曲.mp3",                                  "アーティスト", "曲", None),
])
def test_clean_name(raw, artist, title, version):
    assert clean_name(raw, None, None) == TrackName(artist, title, version)

def test_existing_tags_win_over_filename():
    assert clean_name("xx.mp3", "Real Artist", "Real Song") == TrackName("Real Artist", "Real Song", None)

def test_format_filename():
    assert format_filename(TrackName("A", "B", "C Remix")) == "A - B (C Remix).mp3"
    assert format_filename(TrackName("A", "B", None)) == "A - B.mp3"

def test_format_filename_strips_windows_illegal_characters():
    assert format_filename(TrackName('AC/DC', 'What? "Now": <Go>', None)) == "ACDC - What Now Go.mp3"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_titles.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Junk to strip (case-insensitive, inside brackets or bare): `official video`, `official music video`, `official audio`, `official`, `lyrics`, `lyric video`, `audio`, `hq`, `hd`, `4k`, `visualizer`, `free download`, any `NNNkbps`, any `[...]` holding a domain name, leading track numbers. A parenthetical is kept as `version` when it ends in one of: `remix`, `mix`, `edit`, `version`, `bootleg`, `rework`, `dub`, `vip`, `instrumental`, `flip`. Title-case only when the source is all lower or all upper case. Windows-illegal characters `<>:"/\|?*` are removed; trailing dots and spaces are trimmed.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: title cleanup`.

---

### Task 4: Tag writing and rename

**Files:**
- Create: `src/trackprep/tags.py`, `tests/test_tags.py`

**Interfaces:**
- Consumes: `TrackName`, `format_filename`.
- Produces: `read_basic_tags(path: Path) -> tuple[str | None, str | None]` (artist, title); `write_tags(path: Path, name: TrackName, moods: list[str], energy: int, bpm: float, key: str | None, year: str | None = None, artwork: bytes | None = None) -> None`; `place_in(folder: Path, src: Path, name: TrackName) -> Path` (moves `src` into `folder` under the formatted name, returns the final path).

- [ ] **Step 1: Write failing tests.**

```python
def test_write_tags_sets_genre_and_comment(make_mp3):
    p = make_mp3()
    write_tags(p, TrackName("A", "B", "C Remix"), ["filthy", "cool down"], 7, 128.0, "Am")
    t = mutagen.id3.ID3(p)
    assert t["TCON"].text == ["filthy, cool down"]
    assert t["COMM::eng"].text == ["E7"]
    assert t["TPE1"].text == ["A"] and t["TIT2"].text == ["B (C Remix)"]
    assert t["TBPM"].text == ["128"] and t["TKEY"].text == ["Am"]

def test_write_tags_keeps_serato_frames(make_mp3): ...
    # add a GEOB frame desc "Serato Markers2", write_tags, frame bytes unchanged

def test_place_in_never_overwrites(tmp_path, make_mp3):
    name = TrackName("A", "B", None)
    first = place_in(tmp_path / "out", make_mp3(name="1.mp3"), name)
    second = place_in(tmp_path / "out", make_mp3(name="2.mp3"), name)
    assert first.name == "A - B.mp3" and second.name == "A - B (2).mp3"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_tags.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with `mutagen.id3`, saving as ID3v2.4. Only the frames named in the test are touched; every other frame is left as found.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: tag writing and collision-safe rename`.

---

### Task 5: Cue picking

**Files:**
- Create: `src/trackprep/cues.py`, `tests/test_cues.py`

**Interfaces:**
- Consumes: `Analysis`, `Section`, `Cue`.
- Produces: `pick_cues(a: Analysis) -> list[Cue]`, sorted by pad, at most one cue per pad.

Layout, names and colors (fixed):

| Pad | Name | Color | Chosen as | If absent |
| --- | --- | --- | --- | --- |
| 1 | Start | `#CCCCCC` | first downbeat | always set |
| 2 | Drop | `#CC0000` | start of first `chorus` section | start of the block with the biggest energy rise |
| 3 | Break | `#0000CC` | start of first `break` or `bridge` after pad 2 | start of the block with the biggest energy fall after pad 2 |
| 4 | Outro | `#00CC00` | start of `outro` | last section boundary |
| 5 | Build | `#CCCC00` | start of the section just before pad 2 | empty |
| 6 | Drop 2 | `#CC8800` | start of the next `chorus` after pad 3 | empty |
| 7 | Break 2 | `#00CCCC` | start of the next `break` or `bridge` after pad 6 | empty |
| 8 | End | `#8800CC` | last downbeat | always set |

Rules: every cue snaps to the nearest downbeat within 2 beats, otherwise the nearest beat. An energy rise or fall only counts when it is at least 3 dB. Pads 2 to 7 are dropped when the chosen spot is within 4 bars of another cue. Tracks under 30 seconds, over 15 minutes, or with fewer than 2 sections get pads 1 and 8 only.

- [ ] **Step 1: Write failing tests** using hand-built `Analysis` objects (120 bpm grid, downbeat every 2.0 s).

```python
def test_full_structure_gets_eight_cues(labelled_analysis):
    # intro 0-32, verse 32-64, chorus 64-96, break 96-128, chorus 128-160, bridge 160-192, outro 192-224
    cues = {c.pad: c for c in pick_cues(labelled_analysis)}
    assert [cues[p].seconds for p in range(1, 9)] == [0.0, 64.0, 96.0, 192.0, 32.0, 128.0, 160.0, 222.0]
    assert cues[2].name == "Drop" and cues[2].color == "#CC0000"

def test_cues_snap_to_downbeats(): ...          # section starts at 63.4 -> cue at 64.0
def test_energy_fallback_when_no_chorus_label(): ...   # all labels "inst"; +6 dB at 64 s, -6 dB at 96 s -> pads 2 and 3 there
def test_flat_track_gets_only_start_and_end():  # Review Focus 4
    assert [c.pad for c in pick_cues(flat_analysis(duration=240))] == [1, 8]
def test_short_track_gets_only_start_and_end(): ...    # duration 20 s
def test_long_track_gets_only_start_and_end(): ...     # duration 16 * 60
def test_pads_five_to_eight_never_change_pads_one_to_four(labelled_analysis): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_cues.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `pick_cues`.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: cue picking with fallbacks`.

---

### Task 6: Serato cue tags and set bucket crate

**Files:**
- Create: `src/trackprep/serato.py`, `tests/test_serato.py`

**Interfaces:**
- Consumes: `Cue`, `Settings.setbucket_mode`.
- Produces: `has_cues(path: Path) -> bool`; `read_cues(path: Path) -> list[Cue]`; `write_cues(path: Path, cues: list[Cue]) -> bool` (returns False and writes nothing when the file already has cues); `add_to_set_bucket_crate(path: Path, settings: Settings) -> None` (no-op when `setbucket_mode == "folder"`).

- [ ] **Step 1: Write failing tests.**

```python
def test_write_then_read_round_trips(make_mp3):
    p = make_mp3(seconds=240)
    cues = [Cue(1, 0.0, "Start", "#CCCCCC"), Cue(2, 64.0, "Drop", "#CC0000"), Cue(8, 222.0, "End", "#8800CC")]
    assert write_cues(p, cues) is True
    assert read_cues(p) == cues

def test_existing_cues_are_never_overwritten(make_mp3):
    p = make_mp3(seconds=240)
    write_cues(p, [Cue(1, 10.0, "Mine", "#CC0000")])
    assert write_cues(p, [Cue(1, 0.0, "Start", "#CCCCCC")]) is False
    assert read_cues(p) == [Cue(1, 10.0, "Mine", "#CC0000")]

def test_pad_number_maps_to_serato_index(make_mp3): ...   # pad 1 -> Serato hot cue index 0
def test_folder_mode_does_not_touch_serato_folder(settings, make_mp3): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_serato.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** on `serato_tools.track_cues_v2.TrackCuesV2` and `serato_tools.crate.Crate`. Positions are stored in milliseconds. If `docs/spike-findings.md` says `CUE_TARGET: mixxx`, the tag format is unchanged; only the README instructions differ.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: serato cue tags and crate`.

---

### Task 7: Analysis (energy, key, structure)

**Files:**
- Create: `src/trackprep/energy.py`, `src/trackprep/structure.py`, `src/trackprep/analysis.py`, `tests/test_energy.py`, `tests/test_structure.py`, `tests/test_analysis.py`

**Interfaces:**
- Produces: `energy_score(samples: np.ndarray, sr: int) -> int`; `energy_curve(samples, sr, downbeats: list[float], bars_per_block: int = 8) -> list[tuple[float, float]]`.
- Produces: `class StructureModel(Protocol): def run(self, path: Path) -> tuple[float, list[float], list[float], list[Section]]` (bpm, beats, downbeats, sections); `AllInOneStructure` (adapter over the package named by `Settings.structure_package`); `EnergyStructure` (no model: `librosa.beat.beat_track`, a downbeat every 4th beat, a section boundary wherever the 8-bar energy curve moves 3 dB or more, every label `inst`); `get_structure_model(settings) -> StructureModel`.
- Produces: `estimate_key(samples, sr) -> str | None`; `analyze(path: Path, structure: StructureModel) -> Analysis`.

Energy formula (fixed so scores stay comparable across the library):

```python
rms_n      = clamp((rms_dbfs + 30) / 22)            # -30 dBFS -> 0, -8 dBFS -> 1
onset_n    = clamp(onsets_per_second / 8)
centroid_n = clamp((spectral_centroid_hz - 800) / 3200)
score      = round(1 + 9 * (0.5 * rms_n + 0.3 * onset_n + 0.2 * centroid_n))
```

- [ ] **Step 1: Write failing tests.**

```python
def test_quiet_sine_scores_one():            assert energy_score(sine(db=-30), 44100) == 1
def test_loud_fast_clicks_score_nine_or_more(): assert energy_score(noise_bursts(rate_hz=8, db=-6), 44100) >= 9
def test_score_rises_with_loudness(): ...    # -24, -16, -8 dBFS give non-decreasing scores
def test_energy_structure_finds_a_6db_step(make_step_mp3):
    bpm, beats, downbeats, sections = EnergyStructure().run(make_step_mp3(step_at=64.0, db=6))
    assert any(abs(s.start - 64.0) <= 2.0 for s in sections)
def test_analyze_uses_the_structure_model_it_is_given(make_mp3, fake_structure):
    a = analyze(make_mp3(seconds=60), fake_structure)
    assert a.bpm == fake_structure.bpm and a.sections == fake_structure.sections and 1 <= a.energy <= 10
def test_estimate_key_on_a_major_triad(): assert estimate_key(triad("C", "major"), 22050) == "C"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_energy.py tests/test_structure.py tests/test_analysis.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Key uses `librosa.feature.chroma_cqt` correlated against the Krumhansl-Schmuckler major and minor profiles; minor keys are written like `Am`. `AllInOneStructure` gets one test marked `@pytest.mark.slow` that is skipped unless the package is installed.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: analysis with energy score, key and structure`.

---

### Task 8: Mood tagging

**Files:**
- Create: `src/trackprep/moods.py`, `tests/test_moods.py`

**Interfaces:**
- Consumes: `Store.confirmed_examples()`, `Store.vocabulary()`, `Settings.mood_prompts`.
- Produces: `class Embedder(Protocol): def audio(self, path: Path) -> np.ndarray; def text(self, prompt: str) -> np.ndarray` (both L2-normalized); `ClapEmbedder` (Hugging Face `laion/larger_clap_music`, audio = mean of three 10-second windows centered at 25%, 50% and 75% of the track); `first_guess(vec: np.ndarray, embedder: Embedder, prompts: dict[str, str]) -> set[str]`; `class MoodModel` with `fit(examples: list[tuple[np.ndarray, set[str]]], vocabulary: list[str]) -> None`, `learned_words() -> set[str]`, `predict(vec, embedder, prompts) -> set[str]`; `apply_grit_rule(words: set[str], scores: dict[str, float]) -> set[str]`.

Rules (fixed):
- First guess: cosine similarity of the audio vector against each word's prompt plus one neutral prompt `"music"`; softmax at temperature 0.07; keep words with probability 0.20 or more; at most 3 words.
- A word is "learned" once it has 10 or more confirmed tracks with it and 10 or more confirmed tracks without it. Learned words use `LogisticRegression(class_weight="balanced", max_iter=1000)` on the audio vector and are kept at probability 0.5 or more. Other words keep using the first guess.
- If both `dirty` and `filthy` come out, keep the one with the higher score.

- [ ] **Step 1: Write failing tests** with a fake embedder whose text vectors are one-hot per word.

```python
def test_first_guess_picks_the_closest_word(fake_embedder, prompts):
    assert first_guess(fake_embedder.vec_near("chill"), fake_embedder, prompts) == {"chill"}
def test_first_guess_returns_nothing_for_neutral_audio(fake_embedder, prompts):
    assert first_guess(fake_embedder.vec_near("music"), fake_embedder, prompts) == set()
def test_at_most_three_words(fake_embedder, prompts): ...
def test_dirty_and_filthy_never_both(fake_embedder, prompts):
    words = MoodModel().predict(fake_embedder.vec_between("dirty", "filthy", lean=0.6), fake_embedder, prompts)
    assert words == {"filthy"}
def test_word_is_not_learned_below_ten_examples(): ...     # 9 with, 20 without -> not in learned_words()
def test_learned_word_overrides_first_guess(fake_embedder, prompts):
    # 12 confirmed "exotic" vectors near axis X, 12 confirmed without near axis Y;
    # a new vector near X whose first guess is empty now predicts {"exotic"}
    ...
def test_new_word_added_to_vocabulary_is_learnable(): ...   # "hypnotic", no prompt, 10 with / 10 without -> learned
```

- [ ] **Step 2: Run** `uv run pytest tests/test_moods.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** A word with no prompt and not yet learned is simply never guessed. `ClapEmbedder` gets one `@pytest.mark.slow` test, skipped when the model is not cached.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: mood tagging, first guess plus learning`.

---

### Task 8A: Cover image

**Files:**
- Create: `src/trackprep/artwork.py`, `tests/test_artwork.py`

**Interfaces:**
- Consumes: `TrackName`, `Analysis.energy_curve`.
- Produces: `embedded_art(path: Path) -> bytes | None`; `generate_cover(name: TrackName, energy_curve: list[tuple[float, float]], moods: list[str], energy: int) -> bytes` (600 x 600 JPEG); `choose_art(path: Path, lookup_art: bytes | None, name, analysis, moods, energy) -> tuple[bytes | None, str]` returning the image to embed and its source. Source `"file"` returns `None` for the image, meaning leave the file's art alone.

Order of preference, fixed: artwork already in the file, then artwork from the lookup, then a generated cover.

Generated cover, fixed design: background is a top-to-bottom gradient between the colors of the first two mood words (one word: that color to a 40% darker shade; no words: `#555555`). The energy curve is drawn as vertical bars across the middle third in white at 85% opacity. Artist in the top-left, title under it, `E<n>` in the bottom-right, all in DejaVu Sans Bold. If the font cannot draw a character in the artist or title, that line is left off.

Mood colors: `dirty` `#8B5A2B`, `filthy` `#5C1A1A`, `chill` `#4A90A4`, `cool down` `#6C7A99`, `exotic` `#D98E04`, `erotic` `#A8325E`, `fresh` `#3DBE7A`. A word added later gets a color derived from a hash of the word, so it is stable.

- [ ] **Step 1: Write failing tests.**

```python
def test_generated_cover_is_a_600px_jpeg():
    img = Image.open(io.BytesIO(generate_cover(TrackName("A", "B", None), curve, ["chill"], 4)))
    assert img.format == "JPEG" and img.size == (600, 600)
def test_same_input_gives_identical_bytes(): ...
def test_mood_changes_the_dominant_color(): ...      # ["filthy"] vs ["fresh"] differ at pixel (10, 590)
def test_no_moods_uses_neutral_gray(): ...
def test_undrawable_title_does_not_raise(): ...      # TrackName("アーティスト", "曲", None)
def test_file_art_wins(make_mp3_with_art):
    assert choose_art(make_mp3_with_art(), b"lookup", name, analysis, [], 5) == (None, "file")
def test_lookup_art_beats_generated(make_mp3):
    assert choose_art(make_mp3(), b"lookup", name, analysis, [], 5) == (b"lookup", "lookup")
def test_generated_when_nothing_else(make_mp3):
    img, source = choose_art(make_mp3(), None, name, analysis, ["chill"], 4)
    assert source == "generated" and img[:2] == b"\xff\xd8"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_artwork.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with Pillow.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: cover image, kept, looked up or generated`.

---

### Task 9: Pipeline

**Files:**
- Create: `src/trackprep/pipeline.py`, `tests/test_pipeline.py`

**Interfaces:**
- Consumes: everything from Tasks 2 to 8, plus `lookup.identify` from Task 11 (passed in as an optional callable so this task does not depend on it).
- Produces: `class Pipeline(settings, store, structure: StructureModel, embedder: Embedder, mood_model: MoodModel, identify: Callable[[Path], Metadata | None] | None = None)` with `process(inbox_file: Path) -> ProcessResult`; `@dataclass ProcessResult: ok: bool; track_id: int | None; final_path: Path | None; reason: str | None`.

Order inside `process`, fixed: hash the file; if the hash is already in the store, move it to `Needs attention` with reason `Already processed as <final name>`; copy the original into `Originals`; work on a temp copy on the Linux side; clean the name (lookup result wins over tags, tags win over filename); analyze; pick cues; `write_cues` (skipped silently when the file already has cues); embed and predict moods; `choose_art`; `write_tags` (with the chosen image, if any); `place_in(Set Bucket)`; `add_to_set_bucket_crate`; store track, cues, embedding, art source and unconfirmed tags; delete the inbox file.

- [ ] **Step 1: Write failing tests** with fake structure and embedder.

```python
def test_happy_path(pipeline, settings, make_mp3):
    src = make_mp3(seconds=240, name="artist - song (official video).mp3"); shutil.move(src, settings.inbox)
    r = pipeline.process(settings.inbox / src.name)
    assert r.ok and r.final_path == settings.set_bucket / "Artist - Song.mp3"
    assert (settings.originals / "artist - song (official video).mp3").exists()
    assert not (settings.inbox / src.name).exists()
    assert has_cues(r.final_path)
    assert mutagen.id3.ID3(r.final_path)["COMM::eng"].text[0].startswith("E")

def test_every_processed_track_has_a_cover(pipeline, settings, make_mp3): ...
    # no art in file, no lookup -> final file has an APIC frame and store art source == "generated"
def test_art_already_in_the_file_is_untouched(pipeline, settings, make_mp3_with_art): ...
    # APIC bytes identical before and after, art source == "file"

def test_corrupt_file_goes_to_needs_attention(pipeline, settings):
    bad = settings.inbox / "broken.mp3"; bad.write_bytes(b"not audio")
    r = pipeline.process(bad)
    assert not r.ok
    assert (settings.needs_attention / "broken.mp3").exists()
    assert (settings.needs_attention / "broken.mp3.txt").read_text().strip() == "Could not read this file as audio"

def test_non_mp3_goes_to_needs_attention(pipeline, settings): ...   # reason "Not an mp3 file"
def test_same_audio_twice_is_not_processed_twice(pipeline, settings, make_mp3): ...
def test_hand_set_cues_survive(pipeline, settings, make_mp3): ...   # pre-write one cue, process, read_cues unchanged
def test_locked_file_is_retried_then_parked(pipeline, settings, make_mp3, monkeypatch):   # Review Focus 5
    # place_in raises PermissionError every time -> 3 attempts 2 s apart (sleep patched), then
    # Needs attention with reason "File is in use by another program"
    ...
def test_lookup_failure_does_not_fail_the_track(settings, make_mp3): ...   # identify raises -> still ok
def test_no_inbox_file_is_ever_lost(pipeline, settings, monkeypatch): ...
    # analysis raises RuntimeError -> file is in Needs attention, Originals copy exists
```

- [ ] **Step 2: Run** `uv run pytest tests/test_pipeline.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `Pipeline.process`. Any exception after the `Originals` copy is caught, and the inbox file is moved to `Needs attention` with a one-line reason. Reasons are plain sentences with no stack traces; the traceback goes to `~/.trackprep/trackprep.log`.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: end-to-end pipeline with failure handling`.

---

### Task 10: Watcher and command line

**Files:**
- Create: `src/trackprep/watcher.py`, `src/trackprep/cli.py`, `tests/test_watcher.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `Pipeline.process`, `Store.get_cues`, `serato.write_cues`.
- Produces: `class Watcher(inbox: Path, on_ready: Callable[[Path], None], interval: float = 5.0)` with `poll_once() -> list[Path]` and `run_forever() -> None`; CLI commands `trackprep run` (watcher plus web app), `trackprep process <file>`, `trackprep rewrite-cues [--all | <file>]`.

- [ ] **Step 1: Write failing tests.**

```python
def test_file_is_ready_only_after_two_polls_at_the_same_size(tmp_path):   # Review Focus 1
    seen = []; w = Watcher(tmp_path, seen.append)
    f = tmp_path / "a.mp3"; f.write_bytes(b"x" * 10)
    w.poll_once(); assert seen == []
    f.write_bytes(b"x" * 20)
    w.poll_once(); assert seen == []
    w.poll_once(); assert seen == [f]

def test_ready_file_is_reported_once(tmp_path): ...
def test_hidden_and_temp_files_are_ignored(tmp_path): ...   # ".a.mp3", "a.mp3.part", "a.crdownload", "desktop.ini"
def test_rewrite_cues_restores_all_eight(settings, processed_track):
    # strip cues 5-8 from the file, run cli(["rewrite-cues", str(path)]), read_cues has 8 again
    ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_watcher.py tests/test_cli.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Polling only, because file-change notifications do not cross from Windows into WSL. `rewrite-cues` clears and rewrites the tool's own cues from the store and is the one place existing cues may be replaced; it prints what it will do and needs `--yes`.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: inbox watcher and cli`.

---

### Task 11: Optional online title lookup

**Files:**
- Create: `src/trackprep/lookup.py`, `tests/test_lookup.py`

**Interfaces:**
- Consumes: `Metadata` from `models.py`.
- Produces: `identify(path: Path, timeout: float = 8.0) -> Metadata | None`.

- [ ] **Step 1: Write failing tests** with `acoustid` and `musicbrainzngs` calls patched.

```python
def test_returns_none_when_offline(make_mp3, monkeypatch): ...        # acoustid raises WebServiceError -> None
def test_returns_none_below_confidence(make_mp3, monkeypatch): ...    # best score 0.6 -> None
def test_returns_metadata_at_high_confidence(make_mp3, monkeypatch):  # score 0.95
    assert identify(p) == Metadata("Artist", "Song", "2019", None)
def test_never_raises(make_mp3, monkeypatch): ...                     # any exception inside -> None
```

- [ ] **Step 2: Run** `uv run pytest tests/test_lookup.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Minimum fingerprint score 0.85. The AcoustID application key is read from `~/.trackprep/config.toml`; with no key, `identify` returns `None`. Skipped entirely when `Settings.lookup_enabled` is false.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: optional fingerprint lookup`.

---

### Task 12: Review page

**Files:**
- Create: `src/trackprep/web/app.py`, `src/trackprep/web/templates/review.html`, `tests/test_web.py`

**Interfaces:**
- Consumes: `Store`, `tags.write_tags`, `MoodModel.fit`.
- Produces: `create_app(settings, store, mood_model) -> FastAPI` with routes:
  - `GET /` review page, tracks newest first, 50 per page
  - `GET /audio/{track_id}` streams the file with range support
  - `POST /tracks/{track_id}/words/{word}` toggles a word, returns the row
  - `POST /tracks/{track_id}/energy` body `{"delta": 1 | -1}`, clamps to 1..10
  - `POST /tracks/{track_id}/confirm` the "Looks right" button
  - `POST /vocabulary` body `{"word": str}`; `POST /vocabulary/{word}/rename` body `{"to": str}`; `DELETE /vocabulary/{word}`

  - `GET /art/{track_id}` the track's cover, shown as a thumbnail on each row

Every change writes genre and comment back into the mp3 at once, marks the track confirmed, and refits `MoodModel` in a background task. When the track's art source is `"generated"`, the cover is redrawn with the new words and energy and re-embedded; `"file"` and `"lookup"` covers are never touched.

- [ ] **Step 1: Write failing tests** with `fastapi.testclient.TestClient`.

```python
def test_page_lists_newest_first(client, two_tracks): ...
def test_toggle_word_updates_file_and_store(client, track):
    client.post(f"/tracks/{track.id}/words/fresh")
    assert "fresh" in mutagen.id3.ID3(track.path)["TCON"].text[0]
    assert store.get_tags(track.id)[2] is True          # confirmed
def test_toggling_filthy_removes_dirty(client, track_tagged_dirty): ...
def test_energy_clamps_at_ten(client, track_at_energy_10): ...
def test_confirm_marks_example_without_changing_tags(client, track): ...
def test_rename_word_rewrites_genre_in_files(client, track_tagged_fresh): ...   # rename to "crisp" -> TCON "crisp"
def test_remove_word_strips_it_from_files(client, track_tagged_fresh): ...
def test_two_word_tag_round_trips(client, track): ...    # "cool down" toggled on -> TCON contains "cool down"
def test_generated_cover_is_redrawn_on_correction(client, track_with_generated_art): ...   # APIC bytes change
def test_file_cover_is_not_redrawn_on_correction(client, track_with_file_art): ...         # APIC bytes identical
```

- [ ] **Step 2: Run** `uv run pytest tests/test_web.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** One server-rendered template, no build step, a few lines of plain JavaScript for the chip taps. Each row: play button, `Artist - Title`, one chip per vocabulary word (filled when on), energy with minus and plus, "Looks right". Chips are at least 44 px tall so the page works on a phone. Copy on the page uses `--`, never an em dash.
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: review page`.

---

### Task 13: Install on the laptop and check end to end (human in the loop)

**Files:**
- Create: `scripts/install_wsl.sh`, `scripts/register_startup.ps1`, `README.md`

- [ ] **Step 1: Write `install_wsl.sh`.** Installs `ffmpeg` and `libchromaprint-tools`, creates the `uv` environment, installs the package with CPU-only `torch`, downloads the CLAP and structure models once, writes `~/.trackprep/config.toml` with `root`, `setbucket_mode` and `structure_package` taken from `docs/spike-findings.md`, and calls `Settings.ensure_folders()`.
- [ ] **Step 2: Write `register_startup.ps1`.** Registers a Task Scheduler task "TrackPrep" that runs at logon: `wsl.exe -d Ubuntu-24.04 -- bash -lc "trackprep run"`. Adds a Windows Firewall rule for TCP 8765 on private networks, and sets `networkingMode=mirrored` in `%UserProfile%\.wslconfig` so the review page is reachable from a phone on home wifi.
- [ ] **Step 3: Write `README.md`** for Jason, in plain language: where the four folders are, how to open the review page, what `Needs attention` means, how to add a word, and how to run `trackprep rewrite-cues` after moving to an 8-pad controller.
- [ ] **Step 4: Run the full test suite** in WSL: `uv run pytest -v`. Expected: all pass, slow tests included.
- [ ] **Step 5: Jason drops three tracks into `Inbox`.** Pass when each one: appears in `Set Bucket` under the cleaned name, shows in Serato DJ Lite with four cues on the pads, shows mood words in the genre column and `E<n>` in comments, shows a cover image in Serato, and appears on the review page at `http://localhost:8765`.
- [ ] **Step 6: Jason corrects one track** on the review page from his phone. Pass when the genre column in Serato shows the change after "Rescan ID3 Tags".
- [ ] **Step 7: Reboot the laptop.** Pass when a track dropped into `Inbox` after logon is processed with nothing started by hand.
- [ ] **Step 8: Commit** `chore: install scripts and readme`.
