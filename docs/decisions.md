# Decisions made during the build

Calls the build's coordinator made on Jason's behalf while the tool was being built, in the
order they were made. Each line gives the decision and what it costs if the call was wrong.
Any of them can be reversed; none is baked in beyond the code it names.

`R4` was later reversed by `R35`, and part of `R43` by `R44`. They stay in the list so the
history reads straight.

## Before and during the task-by-task build

- **R1.** Build the whole tool before testing cue tags on the laptop. The laptop results only
  flip settings, and the cue format is the same for Serato and Mixxx. *If wrong:* if cue tags
  fail in both programs, the cue-writing module (`serato.py`) is rework.
- **R2.** Keep the laptop test scripts until Jason has run them. *If wrong:* nothing.
  (Superseded by R27.)
- **R3.** The heavy model packages (torch, transformers, the section model) are an optional
  extra called `models`. The core tool and its tests run without them. *If wrong:* the install
  script has to get the extra right; if it does not, moods fall back to nothing and sections to
  the built-in method.
- **R4.** `write_cues` takes a `replace` switch, off by default, used only by `rewrite-cues`.
  *If wrong:* a careless caller could wipe hand-set cues. (Reversed for the command by R35.)
- **R5.** `trackprep run` first started only the folder watcher; the review page was wired in
  later. *If wrong:* nothing, it is wired in now.
- **R6.** Defaults until the laptop says otherwise: `setbucket_mode = "folder"`,
  `structure_package = "all-in-one-infer"`. *If wrong:* one line each in `config.toml`.
- **R7.** Worked on a branch called `build` in one workspace instead of a separate git
  worktree. *If wrong:* nothing.
- **R8.** The store refuses a track tagged both `dirty` and `filthy`, since they are one scale.
  *If wrong:* a track Jason wants tagged with both cannot be; the scale pairing is editable.
- **R9.** A track with no detectable tempo gets only the first and last cue. *If wrong:* such
  tracks have two cues instead of eight.
- **R10.** If a file carries Serato data the tool cannot parse, cue writing is skipped for that
  track and everything else still happens. *If wrong:* that track has no auto cues.
- **R11.** `allin1` stays a valid value for `structure_package`. *If wrong:* nothing.
- **R12.** Key is written as musical notation with sharps (`C`, `Am`, `F#m`), not Camelot
  numbers. *If wrong:* Jason wanted `8A` style; it is a small change in one place.
- **R13.** Once the tagger has learned, it only guesses words that are in the vocabulary. A
  removed word is never guessed. *If wrong:* nothing practical.
- **R14.** The DejaVu Sans Bold font is bundled inside the package so covers render accented
  names. *If wrong:* about 700 KB in the repo.
- **R15.** A generated cover shows the version in the title line ("Title (Remix)").
  *If wrong:* long titles are tighter on the cover.
- **R16.** When a track fails partway, its database row is removed so it can be retried.
  *If wrong:* nothing; the alternative was a false "already processed".
- **R17.** If adding to the Serato crate fails, the track still counts as done. The file is in
  Set Bucket and the error is logged. *If wrong:* in crate mode a track can be missing from the
  crate while present in the folder.
- **R18.** A file that is not an mp3 goes to `Needs attention` untouched, with no extra copy in
  `Originals`. *If wrong:* nothing lost; the untouched file is the copy.
- **R19.** The online lookup is skipped entirely when it is switched off. *If wrong:* nothing.
- **R20.** Logging is set up by the command line, not by the pipeline. *If wrong:* nothing.
- **R21.** `pipeline.py` stays one file. *If wrong:* a later tidy-up.
- **R22.** The online lookup uses a small direct web client with one overall deadline, in a
  worker thread, instead of the `musicbrainzngs` library. *If wrong:* the tool owns a little
  more network code; a slow lookup can never stall processing.
- **R23.** The one cover request asks for the release group's front image. *If wrong:* now and
  then the cover is from a different pressing of the same release.
- **R24.** A mood word keeps its meaning when renamed: its description and its place on the
  dirty/filthy scale travel with the word, not its spelling. Added as its own task (12B).
  *If wrong:* nothing; without it a rename reset the word.
- **R25.** The review page only answers requests addressed to `localhost` or to a numeric
  address. From the phone, use the laptop's IP address, not its name. *If wrong:* a small
  inconvenience on the phone.
- **R26.** When a vocabulary change cannot write a file (open in Serato, say), the track is
  flagged "file out of date" and the next successful save clears it. *If wrong:* nothing.
- **R27.** The throwaway laptop spike became a checklist that uses the real tool
  (`docs/laptop-checklist.md`). Its results still set the two settings in R6. *If wrong:*
  nothing.
- **R28.** The startup task runs the tool through a hidden PowerShell window. *If wrong:* a
  console may flash at logon.

## After the whole-branch review

- **R29.** One shared "write to a hidden copy, then swap" save is the only way the tool writes
  an existing music file. *If wrong:* a vocabulary rename copies each file once, which is
  slower on a big library.
- **R30.** Corrections on the review page write only the mood words, the energy comment and
  the tool's own cover. Title, BPM and key edits made in Serato survive. *If wrong:* nothing.
- **R31.** The tool remembers the cover it made and redraws it only while the file still
  carries that exact image. Any other image is Jason's and is never replaced. *If wrong:* if
  another program re-saves the tool's cover, the tool stops updating it.
- **R32.** A finished file reaches `Set Bucket` under a hidden temporary name and takes its
  real name in one step, so Serato never sees a half-copied mp3. *If wrong:* more complicated
  filing; see the note on stray files below.
- **R33.** Tracks over 15 minutes skip the section model entirely and use the built-in method.
  *If wrong:* long mixes get rougher cue placement.
- **R34.** The tool runs with model downloads switched off. Only the install script fetches
  models. *If wrong:* to refresh a model, re-run the install script.
- **R35.** `rewrite-cues` fills only empty pads. Replacing existing cues needs `--replace`.
  This reverses R4 for the command. *If wrong:* restoring a cue Jason moved on purpose needs
  the extra flag.

## Volume leveling

- **R36.** Leveling is done inside the tool in Python, not by calling the `mp3gain` program,
  which could not be installed or tested during the build. *If wrong:* this is the riskiest
  code in the tool. R37, R43, R44 and R45 exist because of it.
- **R37.** Check or revert. Leveling touches only the tool's private working copy, and the
  leveled copy is kept only if it passes every check. Leveling never fails a track. *If wrong:*
  a track ends up at its original level.
- **R38.** Target loudness is -14 LUFS, a setting (`target_lufs`). Quiet tracks are raised only
  until peaks reach -1 dBTP. *If wrong:* loud club masters are cut 6 to 8 dB, so the gain knobs
  sit higher. Change the one setting.
- **R39.** When filling empty pads, a cue stored only in Serato's older cue block counts as
  taken. *If wrong:* nothing; the reverse would overwrite a hand cue.
- **R40.** A failure deleting the hidden temporary file after a successful filing is logged,
  not treated as a failed filing. *If wrong:* a stray hidden file is left behind.
- **Parked.** On a drive without hard links, a kill at the wrong instant can leave a 0-byte
  `.mp3` placeholder in `Set Bucket`. Left as is; the laptop checklist says to look for one.
  *If wrong:* an empty track shows up and must be deleted by hand.
- **Parked.** Hidden `.trackprep-*.tmp` files left by a kill are not cleaned up. Left as is.
  *If wrong:* each is a full-size copy taking disk space until deleted by hand.
- **Parked.** `rewrite-cues` dry run does not predict one kind of refusal. Left as is.
  *If wrong:* the dry run says a file will be written and the real run safely skips it.
- **R41.** A file Serato has already analyzed is not leveled, because Serato's stored Auto Gain
  would then be off by the amount applied. *If wrong:* tracks already in Serato keep their own
  level and rely on Serato's Auto Gain.
- **R42.** When leveling is applied, existing ReplayGain tags are corrected by the same amount.
  *If wrong:* another player that reads those tags could be slightly off.
- **R43.** Although the review approved leveling, its two audio-safety notes were fixed before
  shipping: stricter recognition of real audio frames, and a stronger check of the result.
  *If wrong:* one more round of work, already spent.
- **R44.** The second-by-second check compares every audible second, including ones that hit
  full scale, and decoding uses ffmpeg's floating-point mp3 decoder. This reverses a rule set
  in R43 that made the check blind on loud, clipped masters. *If wrong:* on a laptop whose
  ffmpeg lacks that decoder, no track is leveled and the log says "not leveled" for each.
- **R45.** A file with stray data in the middle of its audio (two files joined, a tag
  mid-stream) is not leveled. Zero padding at the end is fine. *If wrong:* those files keep
  their own level.

## Reviewed and left alone

Raised by the final review and deliberately not acted on:

- Files with very old ID3 v2.2 tags get no auto cues.
- A very long file name can exceed Windows' 260-character path limit under `Set Bucket`.
- A file that crashes the whole program is not marked, so it could be retried on each restart.
  The main cause (long mixes in the section model) was removed by R33.
- Analysis decodes a long mix in one go, about 300 MB of memory for an hour.
- The Serato crate file is saved in place, not through the hidden-copy swap. Music files are
  not affected.
- The 2 percent allowance in the leveling check lets one bad second through on a long track.
  The reviewer judged it not a real hole after R45.
- A `TAG+` block before an ID3v1 tag is not recognized, so the last 26 ms of such a file stays
  at its old level.
- ReplayGain values stored in APEv2 tags are not corrected.
- If the float decoder is missing, the log does not name it as the cause.

## Never tested during the build

These could only be checked on the laptop. `docs/laptop-checklist.md` walks through them.

- Nothing has been loaded in real Serato or played on the DDJ-SB2.
- The section model and the mood model have never run. Their packages could not be installed in
  the build environment.
- The install script and the startup script have never run on Windows or WSL.
- Filing on a Windows drive from WSL (the hard-link step in R32).
- Leveling on CRC-protected, dual-channel and intensity-stereo mp3 files.
- Whether Serato marks an analyzed file exactly the way R41 looks for.
