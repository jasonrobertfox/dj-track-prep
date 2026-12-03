# trackprep

trackprep is a personal DJ prep tool. Drop an mp3 into a folder and it makes the track ready
to play in Serato, then lists it on a review page you can use from your phone.

What it does to each track:

- **Name:** a clean `Artist - Title (Version).mp3` file name. The title tag starts with the
  key ("8A - Ocean Drive"), so Serato shows and sorts by key.
- **Tempo, key and energy:** BPM, Camelot key and an energy score `E1` to `E10` in the
  comment. A second listener checks the key and the beat grid and flags the track when they
  disagree.
- **Moods:** your own mood words (dirty, chill, fresh...) in the genre field. It guesses
  first and learns from every correction you make.
- **Cues:** finds the sections (verse, breakdown, drop, outro) and puts up to eight hot cues
  on them: the best four on pads 1 to 4, plus a Start marker.
- **Volume and cover:** levels the volume safely and adds a cover image if there is none.
- **Stems and lyrics:** splits each track into vocals, drums, bass and the rest, and writes
  down the lyrics word by word (on this computer, checked against public lyrics).

On the review page you fix anything it got wrong: rename, set the key or moods, move,
add, rename or recolor cues, and set saved loops while the track plays. Changes go into the
file. Cues you change in Serato come back into the tool and are kept as yours.

It does not get music for you: it starts from mp3 files already on disk and never downloads
or converts audio from anywhere. All the listening runs on your own computer. Working on the code?
Start with [CONTRIBUTING.md](CONTRIBUTING.md).

<p><img src="docs/images/review-list.png" width="300" alt="The review page on a phone: each track with its cover, key, tempo, cue codes and a small waveform">
<img src="docs/images/deck.png" width="300" alt="A track's deck: the zoomed waveform with a saved loop, stem switches and the loop controls"></p>

A song open on the review page, playing from its Drop:

<p><img src="docs/images/song-deck.png" width="640" alt="Ocean Drive open on the review page while it plays: cover, 1A key with a second guess of 3B, the cue pads with their times, a colored phrase map, the zoomed waveform with a voice strip and the lyric being sung with the current word lit, stem switches, loop and beat-nudge controls, the review flags, mood words and the energy score"></p>

From the top: the key and what it mixes with; the hot cue pads (S is the Start marker, `?`
means only a guess); the phrase map of the whole track; the zoomed waveform with a strip
showing where there is a voice (pink) and where it is clean for a loop (green); the lyric
being sung, word by word; the stems; loops and cue nudging; then the flags, mood words and
energy. The **Phrase map** button opens a page with every cue and phrase spelled out.

## Install

Before you start: Ubuntu 24.04 must be installed in WSL. If it is not, run
`wsl --install -d Ubuntu-24.04` in PowerShell and restart.

1. In the Ubuntu window:

       git clone https://github.com/jasonrobertfox/dj-track-prep ~/dj-track-prep && ~/dj-track-prep/scripts/install_wsl.sh

2. In PowerShell opened as administrator, run the command the install prints at the end. Use
   "Run as administrator" from your own Windows account, not a separate administrator
   account: the startup task is set up for whoever runs it. It looks like this:

       powershell -ExecutionPolicy Bypass -File "\\wsl.localhost\Ubuntu-24.04\home\<you>\dj-track-prep\scripts\register_startup.ps1"

The first command installs everything, downloads the models and writes the settings file
`~/.trackprep/config.toml`. The second starts trackprep every time you log on to Windows and
lets your phone reach the review page. Then run `wsl --shutdown` once (or restart) and work
through [docs/laptop-checklist.md](docs/laptop-checklist.md).

The first install downloads the models from the internet once. After that, preparing tracks
works offline, and playing them never needs the internet.

## The four folders

They live in your Windows Music folder, under `TrackPrep`:

| Folder | What it is for |
| --- | --- |
| `Inbox` | Drop mp3s or zips here. The tool checks it every few seconds and waits until a file has finished copying. A zip is opened, its music is put here, and the zip is removed. The folder's name is the `inbox_name` setting. |
| `Set Bucket` | Finished tracks. Point Serato at this folder. |
| `Originals` | The untouched file you dropped in, kept in case you ever want it back. |
| `Needs attention` | Files the tool could not finish, each with a `.txt` file beside it saying why. |

## Day to day

1. Drop an mp3 into `Inbox`.
2. A few minutes later it is in `Set Bucket` under its cleaned name, with cues on pads 1 to 4,
   mood words, energy and a cover. In Serato it shows up in the `Set Bucket` folder or crate.
3. Open the review page and listen. Tap a mood word to switch it on or off, nudge the energy
   with `-` and `+`, or tap `Looks right` if it is already right. Every change is written into
   the mp3 straight away.
4. In Serato, right-click the track and choose "Rescan ID3 Tags" to see a change you made
   on the review page.

## The review page

- On the laptop: open `http://localhost:8765`.
- From your phone, on the same wifi: open `http://<laptop IP address>:8765`, for example
  `http://192.168.1.23:8765`. Find the address with `ipconfig` in PowerShell (the IPv4
  Address under your Wi-Fi adapter). Use the number, never the laptop's name: the page only
  answers at `localhost` or an IP address, which stops other web pages from reaching it.
- Away from home: Tailscale on the PC and phone (one account), then `http://<PC name>:8765`.
  Never open the port on the router: the page has no password.

## Mood words and how the tool learns

The starting words are `dirty`, `filthy`, `chill`, `cool down`, `exotic`, `erotic` and
`fresh`. `dirty` and `filthy` are one scale: a track gets one or neither. A track can carry
several words.

- At first, the tool guesses each word by comparing the sound with a short description of it.
- Any change you make on a row, and `Looks right`, marks that track's words as confirmed.
- Once a word has about 10 confirmed tracks with it and 10 without, the tool stops guessing
  that word from the description and uses what it learned from your picks.
- Add, rename or remove words on the Settings page. Renaming keeps what the tool
  has learned and updates every track. Removing a word takes it off every track. A new word
  has no description, so the tool only starts suggesting it once it has learned it from you.
- Each starting word's description was stored with the word when the tool's database was
  first created. Renaming a word on the review page keeps its description. You can add a
  `[mood_prompts]` table to `~/.trackprep/config.toml`, but it only affects a brand-new
  database; after the first run, changes there do nothing.

## Needs attention

Each file in `Needs attention` has a `.txt` file beside it holding one of these reasons. To try
again, move the mp3 back into `Inbox` and delete its `.txt` file.

| Reason | What it means and what to do |
| --- | --- |
| `Not an mp3 file` | Only mp3s are handled. Delete it or keep it somewhere else. |
| `Could not read this file as audio` | The file is damaged or not really audio. Try another copy of the track. |
| `File is in use by another program` | Something (usually Serato) held the file open in `Set Bucket`. Close it there, then move the mp3 back to `Inbox`. |
| `Already processed as <name>` | The same file went through before; the finished track is `<name>` in `Set Bucket`. Delete the duplicate. |
| `Could not process this file: <step> failed` | Something went wrong at that step. Details are in the log file. Move it back to `Inbox` once; if it fails again, keep the log lines. |

The `<step>` is one of: `reading the file`, `keeping the original`, `making a working copy`,
`name cleanup`, `audio analysis`, `cue picking`, `mood tagging`, `volume leveling`,
`cue writing`, `cover art`, `tag writing`, `filing into Set Bucket`, `saving the track record`.

## Cues

The tool stores up to eight hot cues in each file. Pads 1 to 4, the ones the SB2 has, hold
the four most useful in time order: normally the first drop, the first breakdown, a chorus
or second drop, and the way out. Pads 5 to 8 hold the rest, also in time order. A repeat is
numbered, as in Drop 2.

The **Start** is not a hot cue and takes no pad. It is a marker the tool keeps and the
review page shows (S). It is saved in the file as a plain text tag (`TRACKPREP_START`) so
it is never lost, but Serato does not read that, so in Serato a track loads at the top. Leave Serato's "play from first cue point" off, or it will load at hot cue 1, which is
now the first real cue. A track that opens without a beat gets a "Beat in" cue on the first
bar.

Every cue has one of eight names: Start, Beat in, Verse, Chorus, Drop, Breakdown, Outro,
or Cue (a spot you mark yourself). A **Breakdown** is a section where the kick and bass are
stripped out, and a **Drop** is where they come back; both are measured from the audio. A
bridge or break is also called a Breakdown, and an instrumental or solo a Verse.

Every section change is checked by two other listeners that know nothing of the section
model: the plain signal, and the mood model. Where neither hears a change, the cue's name
ends in "?" (as in `Verse 2?`), it is chosen after the others, and the track is flagged on
the review page. Treat a "?" cue as a guess and check it by ear.

A drop cue sits on the first beat the kick and bass are in.

**Editing cues:** drag a code onto another pad to swap them; tap one to move, rename or delete
it; tap an empty pad (+) to add one. Your changes stay. Colors per name are on Settings.

**Loops** are yours; the tool never picks one. On the deck tap a bar count (1/2 to 16), or
In and Out, then change the count or slide it a **beat** while it plays. **Save loop**
writes a Serato saved loop (DJ Pro only; not yet checked there). **Lyrics** show under the
close-up, word by word; the strip on top is green where there is no voice to loop over.

To check them, tap **Preview cues and phrases** on a track's row. The cue page plays a small preview of the
track, lists each cue with a "Lead-in" button (from 2 bars before it), shows whether each
cue comes after a whole number of 8-bar phrases, and draws the track as phrases counted
from the start of each section (4, 8, 16 or 32 bars) that you can tap to play from. "Beat
click" plays a blip on every beat the tool found. The page changes nothing.
A file that already has cues keeps them: the tool never overwrites cues you set.

**Moving to an 8-pad controller later.** Pads 5 to 8 should already be in the files. If
Serato DJ Lite removed them when it saved a file (laptop checklist item 2), put the tool's
saved cues back. Stop the tool first (see "Starting, stopping and the log"), so two programs
are not writing the same file, and close Serato. Then in Ubuntu:

    trackprep rewrite-cues --all          # lists, per file, the pads it would fill; changes nothing
    trackprep rewrite-cues --all --yes    # does it

This only fills pads that have no cue now. A pad that has a cue keeps it, including any you
set by hand in Serato. For one track: `trackprep rewrite-cues "<path to the mp3>" --yes`.

`--replace` (as in `trackprep rewrite-cues --all --replace --yes`) is different and destructive:
it swaps every cue in those files for the tool's saved ones, and the cues you set by hand are
lost. Without `--yes` it only lists which cues would be lost.

## Cover images

Every finished track has a cover. Artwork already in the file is kept. Otherwise the online
lookup's cover is used, if that is on. Otherwise the tool draws one: the track's energy shape
on a color from its mood words, with artist, title and energy. A drawn cover is redrawn when
you change the track's words or energy; real artwork is never replaced. If you later put your
own artwork on a track (in Serato or another tagger), the tool notices and leaves it alone
from then on.

## Volume leveling

Every track is brought to about the same loudness, so you do not have to ride the gain knobs
between tracks. Nothing is re-encoded: an mp3 stores a gain value in each of its frames, and
the tool shifts those values. That changes the volume in every player and leaves the sound
otherwise exactly as it was. The change comes in steps of 1.5 dB, so tracks land within about
a step of each other; Serato's Auto Gain can stay on for the fine matching. A quiet track is
raised only as far as its peaks allow without clipping, so a very dynamic one can stay a
little quieter than the rest. A track Serato has already analyzed is left at its own level, and
Serato's Auto Gain setting covers those.

The target is -14 LUFS. To change it, add a line such as `target_lufs = -12` (higher is
louder) to `~/.trackprep/config.toml`; to switch leveling off, add `level_audio = false`.
Restart the tool after either. Tracks already filed are not changed.

The untouched original is always in `Originals`. The amount applied is recorded in the file
itself, in a tag named `TRACKPREP_GAIN_STEPS` (the number of 1.5 dB steps, negative for
quieter), and in the log. After the change the tool measures and decodes the result, and keeps
it only if the level moved by the intended amount and nothing else changed. The level is
compared second by second, and a small share of seconds that moved by another amount is
tolerated. If it cannot measure a track, or the result does not pass, it files the track as
it came in and says why in the log.

## Optional online lookup

The tool can confirm artist, title, year and cover from an audio fingerprint. It is off unless
you add a free AcoustID key; nothing else needs an account. To turn it on:

1. Get a key at https://acoustid.org (sign in, then "Register a new application").
2. Add this line to `~/.trackprep/config.toml` (`nano ~/.trackprep/config.toml`):
   `acoustid_key = "your key"`
3. Restart the tool (log off and on, or see below).

It sends the fingerprint to AcoustID and asks MusicBrainz and the Cover Art Archive. With no
internet it is skipped and the cleaned file name stands. To turn it off again, delete the line.

## Settings

`~/.trackprep/config.toml` holds `root` (where the four folders are), `setbucket_mode`
(`folder` or `crate`, set during the laptop checklist), `structure_package` (which section
model, also from the checklist), `acoustid_key`, and, if you add them, `level_audio` and
`target_lufs` (see "Volume leveling"). Restart the tool after changing it.

## Starting, stopping and the log

- trackprep starts on its own at logon. To start it now: `Start-ScheduledTask -TaskName TrackPrep`
  in PowerShell.
- To stop it: `pkill -INT -f "trackprep run"` in Ubuntu (it finishes the track in progress
  first), or `wsl --shutdown` in PowerShell (stops everything in WSL at once).
- To run it by hand in an Ubuntu window instead (with it stopped as above): `trackprep run`.
  Ctrl+C stops it after the track in progress.
- The log is `~/.trackprep/trackprep.log` in Ubuntu. From Windows:
  `\\wsl.localhost\Ubuntu-24.04\home\<you>\.trackprep\trackprep.log`.

## Uninstall

1. In PowerShell as administrator (from your own account, as when installing): run the same
   `register_startup.ps1` command with `-Uninstall` added. This removes the startup task and the firewall rules. If you want WSL
   back on its old networking, delete the `networkingMode=mirrored` line from
   `%UserProfile%\.wslconfig` (a copy of your earlier file is beside it as
   `.wslconfig.before-trackprep`, if you had one).
2. In Ubuntu:

       rm ~/.local/bin/trackprep
       rm -rf ~/dj-track-prep ~/.trackprep ~/.cache/huggingface ~/.cache/demucs-infer

   `~/.trackprep` holds what the tool learned from your corrections; keep a copy if you might
   come back. The model caches may be shared with other tools you use; skip them if so.
3. Your music is not touched: the `TrackPrep` folders in your Music folder stay until you
   delete them.
