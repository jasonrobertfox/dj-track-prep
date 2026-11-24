# DJ Track Prep Tool -- Design

Nov 24, 2026. Markdown copy of the living design doc at
https://claude.ai/artifact/SikMRKcXgFzm2vWHzBab3e -- if the two differ, the living doc wins.

## What it is and why

The tool turns an mp3 sitting on the laptop into a deck-ready track: a clean title, mood and energy tags in Jason's own words, and cue points at the section changes. It runs on the laptop, offline, with no subscription.

- Jason plays on a DDJ-SB2 for his own listening and wants files he owns, not pay services that need internet.
- He thinks about music by mood and energy, not genre names, so the tags have to match how he picks the next track.
- Prep should take close to zero effort: a file goes in, and it shows up in the set bucket ready to play.

## Goals, non-goals, anti-goals

**Goals**

- An mp3 dropped in one folder comes out renamed, tagged, cued and in the set bucket with no further steps.
- Titles follow one pattern across the whole library, and every track carries a cover image.
- Mood and energy tags use Jason's vocabulary and get more accurate as he corrects them.
- Cue points sit at the section changes: four for the SB2's pads today, eight stored in the file for a bigger controller later.
- Nothing needs internet at play time. Prep works offline too; the online title lookup is optional.

**Non-goals**

- Getting the audio. The tool starts from a file already on disk. It does not download or convert from streaming services or converter sites.
- Replacing the DJ software. No mixing, no waveform display.
- The rekordbox analysis file format.
- A phone app in the first version.

**Anti-goals** (these make it a failure even if it works)

- Anything that needs a subscription or an account to keep working.
- Tags or cues locked inside one program's database. They live in the file.
- A correction step slow enough that Jason skips it.

## Constraints

- **Controller:** Pioneer DDJ-SB2, a laptop controller with 4 performance pads per deck.
- **Laptop:** Windows. Graphics card unknown, so assume none and plan on a few minutes of processing per track.
- **DJ software:** Serato DJ Lite (free with the SB2) is the target, Mixxx (free, open source) the fallback. rekordbox needs a paid plan for the SB2 and is ruled out.
- **Analysis libraries:** built for Linux first, so the tool runs inside WSL2 and reads and writes ordinary Windows folders.
- **Input:** mp3 files.
- **Planned upgrade:** a full-featured controller like the DDJ-SX3: four channels, 8 RGB pads per deck, unlocks Serato DJ Pro with no subscription, does not run rekordbox. Every track the tool has already processed must work on it with no reprocessing.

## How a track moves through it

1. **Inbox.** Jason drops an mp3 into the `Inbox` folder. The tool checks it every few seconds.
2. **Clean the title.** Read the filename and existing tags, strip the junk ("Official Video", "HQ", bitrates, site names, track numbers). With internet it confirms artist, title, year and artwork by audio fingerprint; without it, the cleaned-up name stands. The file is renamed `Artist - Title (Version).mp3`.
3. **Analyze.** BPM, key, beat positions, section boundaries (intro, build, drop, breakdown, outro) and an energy score from 1 to 10.
4. **Write cues.** Up to eight cue points go into the file at the section changes.
5. **Tag.** First-guess mood words go into the genre field. Energy goes into the comment field as `E1` to `E10`.
6. **Set bucket.** The finished file moves to the `Set Bucket` folder that the DJ software reads. The untouched original is kept in `Originals`.
7. **Review.** The track appears at the top of the review page for Jason to listen and correct.

**Cover image.** Every track ends up with one. The tool keeps artwork already in the file. Failing that, it uses the artwork from the online lookup. Failing that, it draws its own: the track's energy shape on a background colored by its mood words, with artist, title and energy number. A cover the tool drew is redrawn when Jason corrects the tags; artwork from the file or the lookup is never replaced.

A file the tool cannot read or analyze goes to `Needs attention` with a one-line reason. Nothing is dropped silently.

## Mood and energy tagging

The tool guesses tags on day one, Jason corrects the wrong ones, and it learns from the corrections. A track can carry more than one word.

| Word | Dial | Notes |
| --- | --- | --- |
| dirty | Grit | One scale with filthy; a track gets one or neither |
| filthy | Grit | Further along than dirty |
| chill | Mood | Low energy, relaxed |
| cool down | Role in the set | The track to reach for after a peak |
| exotic | Flavor | Personal; learned from Jason's examples |
| erotic | Flavor | Personal; learned from Jason's examples |
| fresh | Its own word | "cleaner or exciting"; learned from examples, not forced onto the grit scale |

- **First guess.** A model that scores audio against plain-language descriptions makes the first pass.
- **Learning.** Every correction is stored. Once a word has about 10 examples, a small per-word model trained on Jason's picks takes over from the first guess.
- **Review page.** A browser page lists tracks newest first. Each row has a play button, the words as tap-on, tap-off chips, and the energy number with up and down nudges. Fixing a track should take a few seconds. The page also opens on a phone on home wifi.
- **Changing the vocabulary.** Words can be added, renamed or removed from the review page.
- **Where tags live.** Mood words go in the genre field, comma-separated so two-word tags like cool down stay intact, for example `filthy, exotic`. Energy goes in the comment field.

## Cues

Each track gets up to eight cue points written into the mp3 itself. Pads 1 to 4 are the set the SB2 uses today; pads 5 to 8 wait in the file for an 8-pad controller.

| Pad | Cue | If the track has no such section |
| --- | --- | --- |
| 1 | First beat | Always present |
| 2 | First drop | The biggest rise in energy |
| 3 | Breakdown | The biggest fall in energy after pad 2 |
| 4 | Start of the outro | The last section change |
| 5 | Start of the build into the first drop | Left empty |
| 6 | Second drop | Left empty |
| 7 | Second breakdown | Left empty |
| 8 | Last bar of the track | Always present |

- Pads 1 to 4 mean the same thing on any controller. Each cue carries a name and a color by section type.
- Every cue snaps to the nearest downbeat.
- Cues are stored in Serato's tag format inside the file.
- A file that already has cues is left alone. The tool never overwrites cues Jason set by hand. It also keeps its own record of all eight cues, so they can be rewritten into the file later without reprocessing.

## Claude's calls (Jason can overrule)

- Serato DJ Lite is the target DJ software, with Mixxx as the fallback.
- Dirty and filthy are one scale.
- Filenames follow `Artist - Title (Version).mp3`.
- Folders are named `Inbox`, `Set Bucket`, `Originals` and `Needs attention`.
- The online title lookup is on when internet is there and skipped when it is not.
- Untouched originals are kept until Jason says to stop keeping them.
- The review page has no password and is reachable only on the home network.
