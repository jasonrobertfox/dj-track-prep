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

## Drive intake, zips and the playlist check (2026-11-30)

Made with Jason in Claude Code, after the first build.

- **R46.** All four folders can live under one folder on Google Drive
  (`My Drive/DJ Music`), and the intake folder's name is a setting (`inbox_name`, his is
  `intake`). Jason's call. *If wrong:* `Originals` doubles what Drive stores; move `root`
  back with one line in `config.toml`.
- **R47.** A zip in the intake folder is one more file type in the pipeline, not a separate
  pass. Its audio and nested zips come out into the intake folder under hidden names, take
  their real names only when all are written, and only then is the zip deleted. A damaged,
  password-protected or music-free zip is parked untouched. *If wrong:* a kill between the
  names being taken and the zip being deleted leaves both; the copies then park as "Already
  processed".
- **R48.** A zip's cover image is written into each mp3 from it that has no picture, so it is
  kept inside the tracks; text, pdf and folder clutter go with the zip. Jason asked for
  covers to be kept. A zip with several images and none named like a cover gives no cover.
  *If wrong:* a wrong image lands on tracks from a mixed zip; the tool then treats it as the
  file's own art and never replaces it.
- **R49.** The playlist is read from YouTube Music's own web endpoint, with no key and no
  sign-in, not from the official YouTube Data API. The regular YouTube view of the same
  playlist hid 11 of Jason's songs and appended 5 recommended ones; the YouTube Music view
  matched what he sees. *If wrong:* it is unofficial and can break when YouTube changes it.
  A failed read keeps the last saved list and nothing else depends on it. It reads names
  only, never audio: the hard rule stands.
- **R50.** The playlist only ever adds. Its record in the store keeps every entry ever seen;
  one that leaves the playlist is marked, not deleted, and no file is ever touched because of
  the playlist. An empty reading is ignored. Jason's rule. *If wrong:* nothing lost.
- **R51.** A playlist entry is paired with a file by the words in their names, best pairs
  first, each file used once. Different version words ("extended", "instrumental") cap a
  pair at "not sure". *If wrong:* a song shows as "have" when the file is another version,
  or as "not sure" when it is the same; there is no way yet to settle a pair by hand.
- **R52.** `trackprep page` serves the review and status pages with no watcher and no models.
  *If wrong:* nothing; it is one more command.

- **R53.** `atomic.fsync_file` falls back to an update handle when a read-only one is
  refused, which is what Windows does. Nothing is written through either. This let the core
  tool (unzip, pages, playlist) run on plain Windows without WSL. *If wrong:* on Linux a
  flush that fails for a real reason is tried a second time before the error is raised.
- **R54.** Jason settles a "not sure" pair himself on the status page: "Same song" or
  "Different song". The answer is stored against the playlist entry with the file's name and
  a fingerprint of its contents, so it still holds after the file is unpacked, renamed and
  filed. *If wrong:* a track whose bytes change before processing (a zip cover written into
  it) is found by name only, and may be asked about again after it is renamed.
- **R55.** `trackprep unzip` opens every zip in the intake folder without the models. A zip
  it cannot use is left in place with the reason printed, not parked. *If wrong:* nothing.
- **R56.** On Jason's Windows PC the core install lives in `.venv` (made by `uv sync`,
  Python 3.11) and the config in his Windows home. The models extra is not installed there.
  *If wrong:* nothing lost; the WSL install path is unchanged.

- **R57.** The key tag is written as a Camelot code (`8A`), reversing R12 for the tag. The
  store keeps the musical key, and the review page shows both with the three codes that mix
  with it. Jason asked for Camelot. *If wrong:* one line in the pipeline. rekordbox does its
  own key analysis on import and may show its own answer.
- **R58.** A file's name comes from the playlist entry that belongs to it, ahead of the
  file's tags and file name (the optional lookup still wins). Ripped files are named
  "Title - Uploader", which reads backwards as a track name; the playlist knows the artist.
  Only a clear match is used, or one Jason called the same song. *If wrong:* a wrong pairing
  puts the wrong name on a track; "not sure" pairs are never used for names.
- **R59.** Each track carries review flags, plain sentences shown on its row: name guessed
  from the file name, no name, no mood words, no key, no tempo, very long, very short, not
  leveled and why. *If wrong:* noise on the page. They are set once, at processing.
- **R60.** The section model is always handed a wav that ffmpeg decodes from the track into
  a temporary folder, never the mp3. Its own mp3 reading needs a decoder package that is not
  in the install and did not work on Windows. *If wrong:* a few seconds per track and a
  temporary file about ten times the mp3's size. The track itself is not touched.
- **R61.** Both models run on plain Windows, so WSL was not set up. `torchaudio` had to be
  added by hand (2.11.1, CPU build, no dependencies): the section model imports it without
  declaring it, and it is not in `uv.lock`. *If wrong:* the WSL install script would hit the
  same missing package and quietly fall back to finding sections from energy alone.

- **R62.** The pipeline reports each step as it starts to a shared in-memory `Progress`, and
  the status page shows the song being processed, its step, the queue in the order it will
  be taken, and what just finished, refreshed every few seconds. Jason asked for this after
  a batch stalled unseen. *If wrong:* nothing; it is display only and empty after a restart.
- **R63.** The review page can change a track's name, change its key, and remove a track.
  This widens R30: a name or key Jason types on the review page is written into the file
  (artist, title, key tag), the file is renamed to match, and the tool's own cover is
  redrawn. Edits made in the DJ software are still never reverted, and nothing but these
  explicit edits writes those fields after processing. *If wrong:* renaming a file Serato
  already has in its library makes Serato lose track of it; rename before importing.
- **R64.** "Remove" moves the file to `Needs attention` with a one-line reason and drops its
  record. Nothing is deleted, and the untouched original stays in `Originals`.
  *If wrong:* nothing lost; move the file back to the intake folder to process it again.
- **R65.** "Looks right" clears a track's review flags; tapping a mood word clears the "no
  mood words" flag; a corrected name or key clears its own flag. *If wrong:* a flag Jason
  had not read is gone once he confirms the track.
- **R66.** Names: a playlist title whose only dash is inside its brackets keeps the entry's
  artist; an artist listed twice is named once; and a title tag that already reads
  "Artist - Title" wins over the artist tag (usually the uploader), flagged as a guess.
  *If wrong:* a real title with a dash in it is split in two; the flag asks Jason to check.
- **R67.** The tool runs on Jason's PC as its own hidden process, started by hand, with its
  output in `run-output.log` and `run-errors.log` beside the database. The app's preview
  server stopped it after 50 minutes. *If wrong:* it does not start at logon or survive a
  restart; a startup task for plain Windows has not been written.
- **R68.** A track tried a second time does not get a second identical copy in `Originals`.

- **R69.** The mood model is `laion/larger_clap_general`, not `laion/larger_clap_music`.
  The music checkpoint, as published (checked by its SHA-256 against Hugging Face), has
  untrained weights: every normalisation weight is exactly 1.0, every text prompt gives the
  same vector, and audio and text never line up. No threshold could have worked. The
  general checkpoint tells Jason's tracks and prompts apart. This was invisible to the
  tests, which use a fake embedder. *If wrong:* one constant in `moods.py`, then
  `trackprep reguess`. Embeddings made with the old model are worthless and must be redone.
- **R70.** Words not yet learned are guessed relative to the library: a word fits a track
  that sits closer to its prompt than the library's tracks usually do (0.8 standard
  deviations; failing that, the single best word above 0.3), at most two words. A fixed
  threshold guessed "dirty" for nearly everything, because that prompt sits close to all
  dance music. Under 20 tracks, the fixed threshold is still used. *If wrong:* guesses are
  relative, so a library that is all one mood still gets a spread of words.
- **R71.** A key is named down to a fit of 0.3 (was 0.5) and flagged "a weak guess" below
  0.5. *If wrong:* more wrong keys in the tag, each flagged for Jason to check by ear.
- **R72.** `trackprep reguess` listens to every processed track again, replaces its
  embedding, guesses words for tracks Jason has not checked and a key for tracks with none.
  A checked track keeps its words; a track with a key keeps it. *If wrong:* nothing lost.

- **R73.** The energy score is rebuilt. It was half raw loudness mapped from -30 to -8 dBFS,
  and every modern master sits near the top of that, so all of the first 43 real tracks
  scored 6, 7 or 8. It is now five parts, each mapped across the range those 43 tracks
  actually cover: how busy (onsets a second, 30%), how hard the hits land (20%), tempo
  (20%), brightness (15%) and mastered loudness (15%), with the sum stretched so that
  library spans 2 to 9. The ranges are fixed numbers, so scores stay comparable. On the same
  tracks it now runs from 2 to 10. *If wrong:* the ranges were set from one library of
  dance music and will sit badly on very different music; a half-time tempo reading (75 for
  150) pulls a track down. It is a first guess, and Jason nudges it.
- **R74.** `reguess` also re-scores energy for tracks Jason has not checked, at the level
  the track was mastered at (leveling's change is added back). *If wrong:* nothing lost.
- **R75.** Cues run in time order and are named for what the section is. Jason loaded the
  first batch in Serato and said the cues made no sense. The fixed jobs per pad (2 Drop,
  3 Break, 4 Outro, 5 Build, 6 Drop 2, 7 Break 2, 8 End) put pad 5 before pad 2 on the
  waveform, called the first chorus of a pop song a "Drop", called a final chorus "Outro",
  put "Break" on verses by the energy fallback, and spent a pad on the last bar. Now: pad 1
  is Start; consecutive sections with the same label are one cue; names are Verse, Chorus,
  Break (break and bridge), Inst, Solo, Intro, Outro, numbered on repeat; one color per
  kind. With more sections than pads, the last section (the way out) is kept first, then
  the first of each kind, then the second of each, in the order chorus, break, verse, inst,
  solo, intro, outro. No cue within four bars of another or of the end. The energy curve is
  only used when the model gave no sections ("Energy up", "Energy down"). *If wrong:* cues
  land on the wrong sections; `rewrite-cues --repick --replace` redoes them. *Costs:* on a
  4-pad controller (the SB2) the pads reach only the first four cues in time, so the outro
  is usually on screen only. The old layout kept the four most useful on pads 1 to 4. Jason
  has been told; a "best four first, rest after" layout is the alternative. A number can
  appear without its first (Chorus 2 with no Chorus) when the first one is where Start is.
- **R78.** Best four on pads 1 to 4 (this replaces the plain time order in R75, the same
  day). Jason's controller is a DDJ-SB2 with four pads, and in plain time order they reached
  only the first four cues, so the outro was on screen only. He chose "best four". The
  cues are chosen most useful first (Start, Beat in if there is one, the way out, then the
  first of each kind starting with chorus and break); the first four chosen go on pads 1 to
  4 in time order, the rest on 5 to 8 in time order. *Costs:* on the waveform the two sets
  interleave, so pad numbers do not run left to right across all eight.
- **R79.** Each section change is checked by two listeners that are independent of the
  section model (`agreement.py`); Jason asked for "multi model point of agreement
  checking". Each compares the four bars before a spot with the four after. (1) The plain
  signal: distance between average log-mel spectrum plus chroma, ranked against every bar
  in the track; it votes yes when the spot or a bar beside it ranks 0.7 or higher. (2) The
  mood model (CLAP): 1 minus the cosine similarity of the two embeddings; yes at 0.12 or
  more. Measured on 12 of his tracks, 80 boundaries against 79 bars at least 6 bars from
  any boundary: both said yes at 78% of boundaries and 22% of the others; neither at 10%
  and 43%. A cue with no votes keeps its place only after every other cue, and its name
  ends in "?"; the track gets a review flag naming them. *If wrong:* a real change is
  marked "?" (about 1 in 10 by that measure) or a made-up one is not; nothing is removed,
  only marked and reordered. *Limits:* the thresholds come from 12 tracks and were not
  validated against Jason's ear; the "other bars" include real changes inside a run of the
  same label, so the listeners are better than the 22% suggests; this checks that the
  sound changes at the spot, not that the label (Verse or Chorus) is right, and not that
  the beat grid is right. Both listeners must be available: with no mood model nothing is
  marked. Start, Beat in and the energy-fallback cues are not checked. It adds about 5
  seconds a track.
- **R76.** A track whose first beat is more than 4 seconds in gets Start at 0:00 and a
  "Beat in" cue on the first bar. Before, Start sat on the first downbeat the model found,
  which was 18 seconds in on one track and 54 on another. 18 of 130 tracks have one.
- **R77.** `rewrite-cues --repick` chooses the cues again from the saved analysis and, with
  `--yes`, runs the R79 check, saves them and refreshes the unsure-cues flag. A dry run
  skips the check (it listens to every track). It was run with `--replace` on all 130
  tracks twice on 2026-11-30 (time order, then best four with the check), each time after
  checking that every file still held exactly the cues the tool had saved (none set by hand).
- **R80.** A cue page per track (`/tracks/<id>/cues`, the "Cues" link on each row), so
  Jason can check cues and phrasing by ear; he asked to "preview each choice to check
  phrasing and split the phrases easily ... maybe at a lower quality for speed". It lists
  each cue with "Lead-in" (plays from 2 bars before) and "From cue", says for each whether
  it sits on a phrase line, and draws the track as phrases of 4, 8 or 16 bars with one cell
  per bar to tap. Where phrases start is picked to put the most cues and section changes
  on a phrase line, and can be moved a bar at a time. "Beat click" plays a blip on every
  beat the tool found, to hear whether its grid sits on the music. The page only reads: it
  changes no cue and no file. *Limits:* the click is timed off the browser's audio clock,
  good for hearing a grid that is half a beat or a bar out, not for a few milliseconds;
  "on a phrase line" is counted on the section model's own bar lines, so a wrong grid
  still looks tidy; nothing here says how the cue sits on Serato's own grid.
- **R81.** The cue page plays a preview, not the mp3 (`preview.py`): mono Ogg Vorbis at the
  analysis rate, decoded by the same code as the analysis, so its timeline matches the
  cue times to the sample (checked on a real track: offset 0). About a fifth of the mp3's
  size and 3 seconds to make. Kept in `previews` beside the database, the 40 most
  recently used. A browser that cannot play Ogg gets the mp3 itself. *If wrong:* delete the
  folder; it is remade on demand.
- **R82.** Sections are called Breakdown and Drop where the audio says so. Jason: "We
  should be calling these things the break down and the drop where appropriate", and he
  asked whether music and DJ theory had been researched. It had not: the names were the
  section model's, and that model was trained on pop songs (the Harmonix set: intro,
  verse, chorus, bridge, inst, outro), which does not describe a dance track. What the
  reading turned up, and what was done with it:
  - A dance track is built intro, (breakdown), build-up, drop, breakdown, build-up, drop,
    outro, in blocks of 8, 16 or 32 bars. A breakdown strips the track back, most often
    by taking the kick and bass out; the drop is where the full track comes back. The drop
    does the job a chorus does in a song, but the two are not the same thing.
  - rekordbox does the same split itself: its phrase analysis uses song words (verse,
    chorus, bridge) for tracks it rates as mid energy and energy words (up, down) for
    high-energy ones. So "the right words depend on the track" is an established answer.
  - DJ guides agree on what cues are for: the first beat, the mix-in, the drop, the
    breakdown and the mix-out (the start of the outro).
  So: `Analysis.bar_levels` keeps each bar's level and its 30 to 150 Hz level. A section
  whose median bass is 8 dB or more under the track's full level (the 85th percentile of
  its bars) is thin; within 4 dB is full. Thin is a Breakdown, or the Outro when nothing
  full follows it. A full section straight after a thin one is a Drop, and the drop runs
  on through full sections the model calls chorus, inst or the label the drop started
  with. The model's intro and outro keep their names. Everything else keeps the model's
  word, so a song with no stripped section reads Verse, Chorus, Bridge as before. Measured
  on 129 of his tracks, sections sit in two clear heaps (within about 1 dB of full, or 10
  to 25 dB under), which is why two fixed thresholds work. Drops and breakdowns come first
  for pads 1 to 4. *If wrong:* a quiet verse with no bass in a song is called a Breakdown
  and the chorus after it a Drop (for a remix that is usually right; for a ballad it is
  not). *Limits:* a build-up is not told apart from the breakdown it ends; a breakdown
  that keeps the kick (a "percussion break") is not seen; the thresholds were set from
  the numbers, not checked against Jason's ear; a track with almost no bass band gets no
  Drop or Breakdown at all. `rewrite-cues --repick` measures bar levels for tracks
  analysed before they were kept.
- **R83.** A drop cue goes on the first beat the kick and bass are in (`agreement.
  drop_beats`). Jason: "on many of the drop cues the cue point precedes the actual shift in
  the song phrasing ... the cue should actually be the first beat of the new phrase".
  Measured first: at bar level 179 of 212 drop cues were already on the bar the bass comes
  back; beat by beat, 145 of the 165 that could be judged were on the exact beat, and the
  bass onset sat a median 19 ms after the cue. About 20 were a beat or two out (the bar
  line off), and those are what this moves: the nearest beat within two bars where the
  kick is in, at least three of the four beats from it are in, and the two beats before
  are out. A drop with no such beat is left where the section starts. *Not explained:*
  those numbers do not amount to "many", so what Jason heard may be something else: the
  first "Drop" in a track is often only the bass coming in after the intro, with the real
  drop later; or the old phrase map, which drew one fixed 8-bar grid over the whole track
  and so showed correct cues as "3 bars into a phrase". He was asked for an example.
- **R84.** The cue page counts phrases from the start of each section instead of one grid
  for the whole track, shows each section's length in bars, and offers 32-bar phrases. A
  cue's check is now the length of the section before it: a whole number of 8-bar phrases,
  half a phrase over, or neither. Jason: "Usually it's 32 bars for dance music, but all
  sizes should be considered."
- **R85.** Real covers come from the playlist (`covers.py`, `trackprep covers`). Jason:
  "Get the cover art from you tube or somehow I don't care it's stupid it's missing."
  113 of 130 tracks had only the cover the tool draws, because the files came without art
  and the online lookup has no key. For a track that clearly is a playlist entry, the
  picture YouTube Music lists for it is fetched (an album picture at 600 px, or for a
  video the sharpest still, its middle square kept) and embedded. Only an image is
  fetched, only from YouTube's image servers, never audio. Only a cover the tool drew and
  that is still the file's one picture is replaced; the track's art source becomes
  "lookup", so the review page no longer redraws it. 108 covers were set on 2026-12-01.
  *Costs:* the energy number and mood colours that the drawn cover showed are gone from
  those tracks' covers; a video still can be a channel logo or a cropped title card; it
  needs the internet and is run by hand, so a track processed later keeps its drawn cover
  until the command is run again.
- **R86.** The review page lists each track's cues under its title: the pad letter (A to H,
  as Pioneer players name hot cues), the name, the time and the cue's color, in pad order.
  Tapping one plays from that cue in place, on the small preview so the time is exact.
  Jason: "Put the cues right under the song title in the primary list with letter names
  and color codes in order 8 max to quickly preview in place". The cue page uses the same
  letters. *Open:* pad order is not time order (A to D are the best four); he may want
  time order instead.
- **R87.** Low, mid and high levels are kept bar by bar (`Analysis.bar_bands`: 30 to 250 Hz,
  250 Hz to 4 kHz, above 4 kHz), and `energy.band_changes` finds the bars where one of them
  comes in or drops out (6 dB or more between the four bars before and the four after).
  Jason: "you might as well do a light wave form analysis with frequency ranges to estimate
  changes in the song". So far this is shown, not acted on: the cue page colors each bar
  by the three ranges, ticks the bars where one changes, and says under each cue what the
  ranges do there ("lows in +17 dB"). It does not yet move, add or confirm a cue. An older
  track is measured the first time its cue page is opened. *Next, not done:* use these
  changes as a third listener in the agreement check and to propose cues the section model
  missed. He stopped the last background runs and said to wait, so the library was not
  re-cued after this.
- **R88.** The review page shows every track on one page (no "older" and "newer" pages),
  and the mood words and energy buttons sit in a "Tags" drop-down that starts closed on a
  narrow screen and is always open on one 700 px or wider. Its closed line names what is
  set ("dirty, fresh, E3"). "Looks right" stays outside it. Jason: "tags could be hidden
  under a drop down for mobile, show all the songs on the list no older or newer". *Costs:*
  the page grows with the library; covers load only as they scroll into view.
- **R89.** The band changes (R87) now place and check cues; Jason: "yeah do the band
  change work". Three uses. (1) A section's start moves to the bar where the bands
  actually change when the section model put it one or two bars off; for a drop that is
  the lows coming in, for a breakdown or outro the lows going out, otherwise the biggest
  change. A start that already has a change on its bar stays, and a move never crosses a
  neighbouring start. (2) A band change at a cue's bar, or the bar either side, is a third
  vote in the agreement check, so a cue is marked "?" only when none of three listeners
  heard anything. (3) A band change that no section starts within four bars of gets a cue
  of its own (Lows in, Lows out, Mids in, Mids out, Highs in, Highs out), chosen after
  every section cue, so it only ever takes a pad that would have been empty. *If wrong:*
  a start is moved onto a fill or a riser a bar early; an extra cue marks a change that
  is not a phrase start. *Limits:* the 6 dB and two-bar numbers are judgment, not checked
  against Jason's ear; a slow fade never counts as a change.
- **R90.** Cues are shown by short code where there is no room for the name: S start, BI
  beat in, B breakdown, D drop, O outro, V verse, C chorus, BR bridge, BK break, I inst,
  SO solo, IN intro, L+ L- M+ M- H+ H- for band changes, with the number after it (D2) and
  "?" kept. The review page shows one line of colored codes per track, in time order; the
  name, time and pad are in the tooltip. Jason: "use like d for drop and similar
  abbreviations. So they can be in a single line, titles for the phrases won't be
  nessesary ... S, B D, D2". This replaces the pad letters A to H of R86, which were the
  wrong reading of "letter names". The names written into the files are still the full
  ones.
- **R91.** Cues are played through an exact player (`web/templates/_exact.js`), not an
  `<audio>` element. Jason: "I'll click a drop and hear just before, but if I click it
  again it's closer to the right space." An audio element starts a seek from wherever its
  decoder can, which can be a fraction of a second early and differs between the first
  seek on a file and later ones. The exact player fetches the small preview whole, decodes
  it once (Web Audio) and starts on the sample asked for, so the same tap always starts at
  the same spot. Both the cue codes on the review page and the whole cue page use it; the
  cue page has its own play button, clock and slider, and its beat click is now placed on
  the same clock as the track. A browser that cannot decode Ogg is sent a wav preview
  (`/preview/<id>?format=wav`). Checked here: the decoded length matches the track to
  0.02 ms, and three starts in a row began at the cue. *Costs:* a whole track is held in
  memory while its cues are checked (about 20 MB for four minutes), and the first tap on
  a track waits for the preview to be made and decoded. *Worth knowing:* Jason's earlier
  report that drop cues sat before the change (R83) may have been this player, not the
  cues. The measurements in R83 said most were already on the beat.
- **R92.** A drop is never moved earlier by a band change. Jason's example, Flight
  Facilities - Crave You (Adventure Club Remix): "the real drop is just after the cue you
  picked". The section model had the drop right at 68.63 s. R89 then moved it two bars
  early, to 65.21 s, because a bass riser in the build-up reads as "the lows coming in"
  and the model's own bar had no band change (a riser into a drop barely moves the 4-bar
  averages). The beat before the real drop is a silent gap. So R89 was wrong for drops in
  that direction: what precedes a drop is its build-up. Later moves are still allowed.
  *Still weak:* frequency bands cannot tell a riser from a kick; the drum stem can (R95).
- **R93.** Jason can move a cue on the review page, and it is saved into the file
  (`Corrections.move_cue`, `POST /tracks/<id>/cues/<pad>`). He asked for "the wave form in
  the track list with a way to drag adjust the cue and have it save". This is the one way
  the tool changes a cue that exists, and only on his say; the rule that it never
  overwrites a cue otherwise stands. A moved cue is marked `edited`, loses its "?", and
  `rewrite-cues --repick` leaves it exactly where it is, fitting new picks around it. The
  save is refused when the cues in the file are no longer the ones the tool wrote: then
  they were changed in the DJ software and those win. *If wrong:* a cue lands where he did
  not mean; he moves it again.
- **R94.** The review page draws each track as a small waveform under its cue codes: one
  bar per bar of music, as tall as it is loud, colored by lows, mids and highs, with a
  line at each cue and a playhead; tapping it plays from there. Tapping a cue code plays
  it and opens an editor under the track: the real waveform for eight bars around the
  cue (drawn in the browser from the decoded preview), a line on every beat, the cue line
  fixed in the middle. Dragging the waveform moves the cue; it snaps to the nearest beat
  unless "Snap to beat" is off; four buttons step by a beat or a bar; every move plays
  from the new spot; Save writes it and Cancel drops it. Nothing is written until Save.
- **R95.** The stems are measured and kept. The section model already separates every
  track into drums, bass, vocals and the rest (Demucs) and used to delete them unread. Now
  `AllInOneStructure` reads each stem's power every hundredth of a second before the
  temporary folder goes, and the analysis keeps `bar_stems` (each stem's level per bar)
  and `beat_drums` (the drums' level per beat). Only numbers are kept, never stem audio.
  `trackprep stems` fills them in for tracks processed before this: it runs the section
  model again for its stems only and keeps the track's own beats and bars. It takes about
  a minute and a half a track on Jason's PC (97 s measured on one), is safe to stop and
  run again, and touches no music file and no cue. *Not done:* nothing uses the stems
  yet. The plan is vocals in and out as cues, the kick apart from the bassline, and drop
  timing from the drums; the rules wait for the numbers from the whole library, as the
  bass rule did. *Seen on the one track tried (Crave You):* the drum stem ramps in over
  the two bars before the drop (a roll in the build-up), so drums alone do not mark the
  drop either; the bass stem does (9 to 11 dB under until the drop, then full), and the
  drums show the one silent beat just before it. *Also seen:* a second run of the section
  model moved beats by up to 0.02 s and changed a section or two, so it is not exactly
  repeatable; the stems are measured on the grid already stored.
- **R96.** The beat first coming in is not a drop when the model hears a verse there.
  Jason: on Man in the Mirror (Electro Remix) "it seems so obvious that the chorus/ drop is
  at about 1:47, so what is the systemic reason you missed that". The cue was there, on
  the exact beat (106.49 s), but as "Drop 2" on pad 7. The systemic reasons, all in R82's
  rule that any full section after a stripped one is a Drop:
  1. It made the beat coming in at 0:24, after the intro, "the Drop". A drop is a return:
     the track has been full, strips back, and comes back. The first entry is not that.
  2. Drops were ranked by time only, so the first one took the name and the pad. There
     was no idea of which drop is the main one.
  3. Loudness cannot rank them: on a modern master every full section sits within a
     decibel (0.0 against -0.2 dB here). Mids and highs differ by a couple of dB, which
     is not enough to rule on.
  4. The model's own labels were ignored once the bass rule fired, though here they were
     right: verse at 0:24, chorus at 1:46.
  5. The stripped intro was named Breakdown, so the first real breakdown was numbered 2.
  Now: stripped sections before the first full one keep the model's word, and the first
  full section is a Drop only when the model calls it a chorus or an instrumental. On Man
  in the Mirror that gives L+ 0:24, C 0:54, V2 1:16, B 1:31, D 1:46, B2 3:01, D2 3:16, with
  B and D on pads 1 to 4. 65 of 130 tracks change some cue name (mostly breakdowns
  renumbered). *Cost:* where the model wrongly hears a verse at a real first drop, that
  drop is now called Verse and the next one is "the Drop" (Gorgon City - Tell Me It's True
  looks like one; 3 tracks lose their only Drop). *Still missing:* a measure of how big a
  drop is. Ideas not built: how many parts come in at once (from the stems), the length
  of the build before it, and whether the same passage returns later.
- **R97.** The cue model has a version, and cues follow it in the background with the page
  up (`cues.MODEL_VERSION`, `recue.py`, the `cue_version` column). Jason, after the page had
  been taken down several times for batch re-cues: "I can't load it", "I'd like to see the
  page even if all the songs aren't recued. The model should just be a version and it
  should be rolling and apply to songs asynchronous from the player front end", "I stopped
  cause you didn't listen". Each track records the version that chose its cues. While
  `trackprep run` is up, a worker thread takes the tracks that are behind, newest first,
  one at a time: it chooses the cues (slow, not locked), then takes the same lock the
  review page's corrections use, reads the saved cues again, keeps any cue placed by hand,
  writes the file and the store, and records the version. So the file, the store and the
  page always agree, and no batch job stops the page. A file whose cues were changed in
  other software is left alone and marked done. A track that fails is skipped until the
  next start. New tracks go first: the worker waits while the pipeline is processing.
  The page shows "Cue model v1: 87 of 130 tracks updated", marks rows still behind as
  "older cues", and fetches a row again when the worker has updated it. **To change how
  cues are chosen: change the rules, raise `MODEL_VERSION` by one, restart the tool. Do
  not run `rewrite-cues --repick` over the library and do not stop the page for it.**
  `rewrite-cues` stays for the checklist and for repairs. *Also fixed here:* a record
  with a field the running code does not know no longer breaks the page (an older page
  process had died reading `bar_stems` written by a newer job).
- **R98.** The review page has a deck under whatever track is playing (it replaces R94's
  editor). Jason: "show the waveform zoomed while playing the track as well as full length
  and have a quantized method for snapping a cue point to the beat". The small waveform
  is the full length; the deck is the close-up, 2 to 32 bars wide, scrolling under a fixed
  line as the track plays, with a line on every beat and a marker with its code at every
  cue. Dragging it moves through the track. To move a cue: tap its code, bring the line to
  the spot (play to it, drag, or step by beat or bar), press "Set (cue) here". With "Snap
  to beat" on, the cue lands on the nearest beat; off, exactly where the line is. Save
  writes it (R93). The big play button plays the full-quality file and the deck follows
  it; cue codes, the small waveform and the step buttons play through the exact player.
- **R99.** Browsing the list. Jason: "Should like snap to the current song in the list I
  feel like I'm always scrolling down forever when browsing", "the play marker should
  advance the waveform when it goes off screen", "Do we even need that whole preview queue
  thing anymore?". (1) The page remembers the current song (the one last played or
  touched; kept in the browser), outlines it, opens on it after a reload, and shows a
  "Current song" button whenever it is out of sight; the button, and the name in the
  player bar, jump straight to it. (2) A "Find a song" box shows only the rows whose name
  has every word typed. (3) Rows are shorter: Edit name, key and Remove moved into the
  drop-down beside the mood words ("Tags and tools"), which is closed on a phone. A row
  went from about 330 px to about 245 on a phone. (4) A row refreshed by the cue worker
  no longer shifts what is on screen in a browser that does not hold the view still by
  itself. (5) The separate cue page is no longer linked as a button; it is a small
  "Phrase map" link inside the drop-down, and its beat click moved into the deck. The
  page itself still exists: deleting it is Jason's call (asked, not answered). On the
  deck the close-up waveform has scrolled under a fixed line since R98, so the play
  marker cannot leave the screen; the editor before it (R94) did let it run off, which is
  probably what he saw. *Not checked:* on his phone.
- **R100.** Stems can be switched on and off while a track plays. Jason: "Can we turn on
  and off stems while playing the track to preview?" The section model's four stems
  (drums, bass, vocals, other) are now also kept as small listening copies: mono Ogg at
  22.05 kHz under `stems/<file hash>/` beside the database, about 3 MB a track for all
  four (R95 kept only their levels). They are cut from the very audio the beats were found
  in, and that audio matches what the preview is made from to the sample (checked on six
  tracks: ffmpeg and libsndfile decode these mp3s with a lag of 0 samples), so the stems
  sit on the cue timeline exactly. The deck has four switches. The first tap on a track
  fetches and decodes its four stems, and from then the exact player plays the track as
  the four stems started at one moment on the audio clock, each through its own volume;
  a switch fades that volume in or out. A track whose stems have not been separated yet
  shows the switches greyed out. `trackprep stems` now also counts a track as to-do until
  its four listening copies exist. *Costs:* four decoded stems are held in memory while a
  track is on the deck (about 85 MB for four minutes), which may be too much for a long
  track on a phone; the sum of four lossy stems is a preview, not the master. *Not done:*
  solo, and removing a track's stems when the track is removed.
- **R101.** Every track's preview and waveform outline are made ahead of time, in the
  background (`preview.Preparer`). Jason: "You defiantly want to asynchronous preload and
  process the waveform for all the songs". Before, a preview was made the first time a
  track was tapped (about 3 seconds) and only the 40 most recent were kept. Now a worker
  thread in `trackprep run` and `trackprep page` goes through the library newest first,
  one track at a time, waiting while the pipeline is busy, and makes each track's Ogg
  preview and its "peaks": the lowest and highest sample of every 210 samples, as signed
  bytes, about 60 KB a track. All of them are kept (about 1.5 MB a track). The deck draws
  the close-up from the peaks at once and swaps to the real samples when the audio has
  been decoded. On load the page also fetches the current song's audio so its first tap
  is instant. The page shows "Waveforms ready: 87 of 129" while it works.
- **R102.** The grid the deck draws and snaps to is carried back to the start of the track
  and on to its end (`web.app.extended_grid`). Jason: "the grid should go all the way back
  to the beginning of the song and allow me to set the start wherever ... gordan city
  won't let me move the start earlier". The section model hears no beats in a beatless
  opening (the first 54 seconds of Gorgon City - Tell Me It's True), so with Snap on, "Set
  here" jumped to the first beat it had, and the step buttons had nothing earlier to step
  to. Beats are carried on at the tempo of the nearest sixteen beats heard, bar lines every
  fourth beat counted from the first and last heard, and drawn dimmer. This is the page's
  grid only: the analysis and the cue picker still use the beats as heard. *If wrong:* a
  tempo that drifts makes the carried-on lines drift from the music; they are a guide to
  snap to, and Snap can be switched off.
- **R103.** The search box stays at the top of the screen while the list scrolls, "/"
  jumps to it, and typing brings the top of what was found up under it. Jason: "we need a
  quick search at top of page" (R99 had put it at the top of the page, where it scrolled
  away).
- **R104.** The plumbing video ("NEVER SOLDER PIPE AGAIN ...") was taken out on Jason's
  word: "just delete the never solder pipe again that's not even supposed to be in there".
  Removed from the set through the page, then its Set Bucket file, the note beside it and
  its Originals copy were sent to the Windows Recycle Bin (not erased), and its preview
  and stems were cleared. 129 tracks.
- **R105.** A hand-placed cue stands in for exactly one pick, and a Save names the cue it
  means. An audit was run after Jason asked "so little adjustments I've saved won't get
  overwritten moving forward?": three reviewers each looked for ways a hand-placed cue
  could be lost (every writer, every way of using the page, timing and crashes), and a
  skeptic tried to refute each finding with a throwaway test. Seven survived. No path
  changed or lost his own cue, but two would have damaged what sits around it:
  1. (high) `with_edited` dropped EVERY pick within four bars of a hand-placed cue, not
     just the one he moved, and dealt the rest onto the free pads in order. At the next
     model update, cues near his would have vanished (Start among them on one track) and
     the pads renumbered. A cue moved more than four bars would also have got a twin at
     its old spot. Nothing had been damaged: every track was still on the model that chose
     its cues. Now each hand cue remembers its `origin`, the time of the tool's pick when
     he moved it, and at a re-pick it stands in for the pick nearest that origin (within
     four bars). It keeps his time, and takes the pad, name and color the model now gives
     that pick, so pads keep their layout and no name appears twice when the model
     renumbers. Every other pick keeps its own pad; none is dropped for being near his.
     With unchanged picks the track comes back exactly as saved and the worker writes
     nothing. The 22 cues he had already moved (15 tracks) were given their origins from
     the same-pad pick on 2026-12-01, all 22 matching by name, before any model change.
  2. (medium) The page moved a cue by pad number alone. A row drawn before the worker
     re-picked the track could move, and pin as his, whatever cue was on that pad by then.
     Save now sends the name and time of the cue the page was showing; the server checks
     them under the lock and refuses with nothing written if the cue there is a different
     one; the page then redraws the row from what is true and drops the move. A row the
     worker updated while it was on the deck or busy is redrawn as soon as it can be.
  *Not fixed, all low, need an unusual sequence:* a kill between writing the file and
  saving the store leaves the tool treating its own cues as changed elsewhere; a second
  trackprep command rewriting a file's tags in the same instant as a Save can put the old
  cue back; `rewrite-cues` beside a running page plans and writes minutes apart (do not
  run it beside the page; R97 already says the worker replaces it); a track removed and
  dropped in again starts fresh; a color changed in the DJ software is not noticed.
- **R106.** Cue model 2: the start is off the hot cues, one standard set of names, and the
  band-change shift is gone. Jason, 2026-12-01: "start should always just be a cue point
  for starting and not take up a hot cue slot right?", then "Well yeah take it off the hot
  cue and we need to standardize the set of cue names available. It's too many things."
  1. **Start is a marker, not a hot cue.** It is kept in the track's record as pad 0
     (`cues.START_PAD`) and is never written into the file; `cues.hot_cues` is what goes
     to the file, pads 1 to 8. The page shows it first (S) and it can be dragged like any
     cue; moving it saves the record only and does not touch the file. All four pads of
     the SB2 now hold real cues. *What it costs:* Serato has no saved start point apart
     from hot cues, so in Serato the start does nothing: a track loads at the top of the
     file, or at hot cue 1 with "play from first cue point" on, and hot cue 1 is now the
     first real cue (often the first drop), not the start. Leave that option off. The
     start marker is what a rekordbox memory cue would be made from later.
  2. **Eight names, no others** (`cues.NAMES`): Start, Beat in, Verse, Chorus, Drop,
     Breakdown, Outro, Cue. Drop and Breakdown are still measured from the bass (R82,
     R96). The section model's other words fold in: its bridge and break are a Breakdown,
     its inst and solo are a Verse, and an "intro" it hears later in a track gets no cue.
     With no sections to go on, the biggest rise in level is a Drop and the biggest fall
     after it a Breakdown (were "Energy up" and "Energy down"). "Cue" is a spot Jason
     marks that is none of the others; the tool never picks it. A name saved before this
     is shown under its new word (`cues.standard_name`) until the worker reaches the track.
     Codes: S, BI, V, C, D, B, O, Q. The model's bridge or break is a Breakdown only when
     the kick and bass are not measured in: with them in, nothing is stripped, and it reads
     as a Verse (so it cannot take the Breakdown name and a main pad from the real one). An
     instrumental or solo that is the very first thing in a track is its intro, so the
     verse after it is still "Verse". An Outro that is not the last section still gets a
     cue. *If wrong:* a bridge in a song with no breakdown reads as "Verse 3", which is
     plain but not what a musician would call it; there is no other word in the set.
  3. **Band changes no longer move a section start or get cues of their own** (R89, R92
     withdrawn). Evidence from Jason's own corrections: of the 7 band-shifted cues he
     moved, he put 5 back on the section model's bar and kept none where the shift had put
     them. The "Lows in", "Highs out" cues were the bulk of "too many things". A change in
     the bands is still one of the three listeners that vote on a section change.
  4. **Hand-placed cues through the change.** Each keeps the exact time he gave it and
     stands in for the same pick as before (R105), under that pick's new pad and name. A
     moved Start becomes the start marker. A band-change cue he had moved has no pick to
     stand in for: it is kept as "Cue" (numbered when there are two) and never takes over
     a section cue that happens to be near. A cue of his with no pick to stand in for
     takes a pad no pick is on (its own if that is one); with all eight in use it takes
     the last pad, so the pick it costs is the last of the second row and never one of
     the best four. This replaces R105's "on its own pad": the pads all moved down one
     when Start left, so his old pad number meant nothing. Dry run over the 129 tracks
     before the version was raised: 22 of 22 hand-placed cues at his exact time, no pad or
     name twice, every name in the set, no file left alone.
  5. **The Beat in cue is not dropped for being near the start marker.** The marker is on
     no pad, so with a beat that comes in 4 s to four bars in, Beat in is the only pad
     that starts the beat.
  **Review before rollout.** Four reviewers (hand cues, file against record, the page, the
  picking rules), each finding then put to a skeptic who had to reproduce it: 17 findings,
  all confirmed, nine distinct. None lost or moved a hand-placed cue (one reviewer ran
  200,000 random cases through `with_edited` looking for that). Fixed before the version
  was raised:
  - (medium) The row showed and sent the new word for an old name ("Breakdown" for a
    stored "Break") and the Save guard compared it with the stored word, so every Save on
    such a cue was refused until the worker reached the track. Both sides are now compared
    in the standard names; the time still says which cue is meant.
  - (medium) A bridge or break with the beat in was a Breakdown by name alone: it merged
    with a real breakdown after it and put the cue a section early, or took "Breakdown"
    and pad 2 while the real one became "Breakdown 2" on pad 6. See 2.
  - (low) An Outro that was not the last section got no cue; a track opening on an
    instrumental lost its first verse; Beat in was dropped near the start. See 2 and 5.
  - (low) A hand cue with no pick could land on pad 1 and push the first pick to the back
    or out. See 4.
  - (low) Hand cues were matched to picks in pad order, so one whose pick was gone could
    take its neighbour's pick. They are now matched nearest origin first, across all of
    them.
  - (low) The worker, finding a file that already holds exactly the cues it is about to
    write over a record that is still the old one (its own write, stopped before the
    record was saved), now saves the record instead of calling the cues someone else's.
    This closes the first of R105's "not fixed" items.
  - (low) A record with no hot cues over a file whose only cues are in Serato's older cue
    block could have had them replaced; such a file is now left alone.
  - (low) `rewrite-cues --repick --yes` without `--replace` filled empty pads with newly
    chosen cues and saved nothing, leaving file and record apart. It now refuses.
  - (low) The cue page showed the old stored names beside the new codes.
  *Left as it is:* until the worker reaches a track, its row can show two chips with the
  same word (a stored "Breakdown" and a stored "Bridge" both read Breakdown). It clears
  itself as the tracks are re-picked.
  Rolled out by the background worker with the page up (R97): 129 of 129 tracks, every
  file's hot cues equal to its record, 22 of 22 hand-placed cues at his exact time.
- **R107.** The start marker is also kept in the file, as a plain text tag. Jason,
  2026-12-01: "Start should definitely be a setable cue stored somewhere", then "yeah save
  start with the file so we can always add it back". The frame is `TXXX:TRACKPREP_START`,
  seconds from the top of the file as text ("12.345"). No DJ software reads it; it is
  there so the start travels with the file and can be put back on a pad or written out as
  a rekordbox memory cue later (`tags.read_start`). It is written by the pipeline with the
  other tags, by `serato.write_cues` in the same save as the hot cues, by the worker on
  every track it visits, and when Jason drags the Start on the page. Every one of these is
  an atomic save that changes that frame only; writing a value the file already holds
  writes nothing. Moving the Start is allowed even on a file whose hot cues were changed
  in the DJ software: the tag is the tool's own and those cues are not touched. A file
  the worker leaves alone for that reason does not get the tag from the worker.
  Checked before rollout on copies of 22 real tracks: audio bytes, hot cues and every
  other frame identical before and after. To reach the tracks already processed,
  `MODEL_VERSION` went to 3 with the picks unchanged, so the worker visits each once.
  A file that comes in already carrying the tag keeps that start, marked as placed by
  hand, the way a file that comes in with hot cues keeps them: so a track taken out and
  dropped in again, or brought to another computer, gets his start back.
  Reviewed before rollout by two reviewers with a skeptic on each finding: five findings,
  all low, all fixed. (1) The pipeline overwrote a start the incoming file carried; see
  above. (2) A file open elsewhere when the worker reached it (Windows will not swap it)
  was passed over until the next restart; it is now tried again after five minutes.
  (3) `rewrite-cues` without `--replace` put hot cues back but not the start tag; it does
  both now. (4) A Start move whose record could not be saved left the tag ahead of the
  record; the tag is put back. (5) `atomic.save_atomically`, on a failed save beside a
  read-only file, left its whole working copy behind, because Windows will not delete a
  read-only file; the cleanup clears the flag first. That one was there before and only
  became easier to reach.
  *Known and left:* while a track is open elsewhere, dragging its Start is refused with
  the same "may be open in your DJ software" message a hot cue gets. A file the worker
  leaves alone, because its hot cues were changed in the DJ software, gets the tag only
  when Jason moves its Start.
  *If wrong:* a tag nothing reads costs a few bytes; the record stays the working copy.
- **R108.** Saved loops, set by hand. Jason asked for "sample and loop markers that can get
  brought in to Serato"; he runs Serato DJ Lite, which has no saved loops, and wants them
  saved anyway ("we can still save them cause future hardware unlock gets us pro").
  Offered: mix-in and mix-out loops picked by the tool, loops he sets himself, or both.
  He chose: "Only ones I set". So the tool never picks a loop.
  - **On the deck:** a bar count (1, 2, 4, 8, 16) starts that many bars going round, from
    the cue being worked on, or from the line when no cue is chosen (on the nearest beat
    with Snap on). The length is that many bars of the track's own beats (four beats to
    the bar is assumed). It plays on the exact player, joined sample to sample, stems and
    beat click included. Save loop writes it; Stop loop lets the track play on. Saved
    loops are listed under it to play again or delete, and shaded on the close-up.
  - **Shifting a loop.** Jason: "once i create a loop, give me the beat shift forward or
    back controls". While a loop goes round, "beat" buttons move it one beat earlier or
    later, the same length, and it keeps going round. A saved loop of his that is shifted
    and saved again is moved in place: it keeps its slot (`serato.move_loop`, one save),
    and only while the file still holds that loop as he saved it.
  - **Stem names.** Same request: "use the same stem labels that the rx3 would use". The
    deck's stem buttons read VOCAL, INST, BASS, DRUMS, in that order, as rekordbox names
    its four stems (rekordbox FAQ, "stems 7"). INST is everything that is not vocal, bass
    or drums (the separator's "other"). Not checked on an XDJ-RX3 itself: what the unit
    shows when it runs rekordbox was not found in Pioneer's own documents.
  - **In the file:** a Serato saved loop (a LOOP entry in "Serato Markers2"), in the first
    slot free in both of Serato's cue frames, eight at most, named "8 bars". A slot that
    holds a loop is never written over. Hot cues, the start tag and the audio are not
    touched; choosing cues again keeps the loops.
  - **The older frame.** A file Serato has saved also carries "Serato Markers_", and the
    published format notes (Holzhaus serato-tags, Mixxx's reader) say Serato goes by that
    frame where the two differ. So when a file has it, a loop is set there too in the same
    save, and unset there when deleted, by editing that one entry's bytes and reading the
    result back. A file without the frame is not given one. None of the 129 files had it
    on 2026-12-01, so this path has only run on test files.
  - **Whose loop it is:** what the file holds is the truth and is what the page lists, so
    a loop made in the DJ software shows too and can be played. The record (`loops`
    table) only says which ones the tool wrote: only those can be deleted from the page,
    and only while the file still holds that very loop. One changed in the DJ software
    stays; the tool forgets its own.
  - **Samples:** Serato's sampler has no marker of its own in a track; it plays a slot
    from a track's cue or saved loop. So a saved loop is the "sample marker".
  - **A fault found on the way, in the cue writer itself:** serato-tools 2.4.0 pads the
    Markers2 frame to 470 bytes with zero bytes and finds the end of its text by the first
    one. A longer frame got none, and serato-tools could then not read back what it had
    written: seven cues and four loops made every cue in the file unreadable to the tool.
    Hot cues alone never reach 470 bytes, so no file was affected. `serato._Markers2` now
    ends a long frame with one zero byte, reads a frame that has none, and refuses to save
    a frame that does not read back as it was meant.
  **Review before it was switched on.** Three reviewers (the bytes in the file, the record
  and the lock, the page script), a skeptic on each finding: 14 findings, 12 distinct, none
  that damaged a file. Fixed: the older frame (above, the one that mattered); a damaged
  cue frame made opening a deck fail, now it lists no loops and says why a loop cannot be
  saved; the record is now saved before the file, so a failed write can never leave a
  loop in the file that the tool cannot delete; a file the tool refuses to rewrite (a
  Serato Flip in it) no longer says "close it in your DJ software"; opening a deck waits
  a quarter of a second at most for a write elsewhere; a loop from the top of a track came
  out short where the grid's first beat had been pulled in to 0:00; a loop kept going
  round with no way to stop it after the deck was closed or its row redrawn; the ordinary
  player and the loop; the beat click's first beat with stems on; a track with no beats.
  *Left, and worth a look in Serato:* serato-tools ends the frame's inner list with no,
  one or two zero bytes depending on its length, where the format notes show one. Mixxx's
  reader refuses the two-byte case. The cue writer has always done this, and Serato on the
  laptop showed the first batch's cues, so it was left as it is rather than changed
  untested; if a track's cues or loops ever fail to show in Serato, look here first.
  *Not checked, and cannot be on Lite:* that Serato DJ Pro shows these loops. The bytes
  follow the published description of the format and read back through serato-tools; no
  copy of Pro has opened one. Check the first time Pro is available.
  *Not done:* a file that comes in with loops already in it keeps them, but they are not
  the tool's to delete; loops are not put back by `rewrite-cues`; a loop cannot be moved
  or renamed, only deleted and set again.
- **R109.** The cue editor, and colors by name on a settings page. Jason asked "is there a
  way to add cue points, rearange them, or change colors?", then: "would be good to somehow
  show the time order in the cues if i rearange them, maybe a small time stamp at the bottom
  of the button, simple drag and drop would be nice. yeah all colors consistant to the names,
  which should be a little settings page, which you can put the mood tags."
  - **The row** shows the start marker and then pads 1 to 8 in pad order, as the controller
    has them, with a small gap after pad 4 (the SB2's four). Each code has its time under it
    (`1:47`), so the time order reads whatever order the pads are in. Empty pads (+) show
    while the track's deck is open.
  - **Drag** a code onto another pad to swap the two, or onto an empty pad to move it there.
    Pointer events, so it works with a finger; a vertical move is a scroll, not a drag.
  - **On the deck:** a chosen cue can be renamed (a menu of the seven hot-cue names) or
    deleted; an empty pad adds a new cue at the line, snapped to a beat with Snap on.
  - **A new rule for cues he touches.** Anything he moves, adds, renames or drags comes
    back from every new cue model exactly as he left it: time, pad and name (`with_edited`).
    Until now (R105) a moved cue kept its time but took the pad and name the model gave its
    pick, which would have undone any arranging. It still stands in for the one pick it came
    from, so that pick does not appear twice; a pick that wants its pad moves to a free one,
    and a pick that wants its name takes the next number.
  - **A deleted cue stays deleted.** Where its pick was is kept (`cue_removals`, saved in the
    same transaction as the cues) and a new model's pick within two bars of it is left out;
    when a model hears it a little elsewhere, the new place is noted, so it stays deleted
    however far it drifts. A cue he added, or a spot of his own named Cue, stands in for no
    pick, and deleting it records nothing. Renaming a pick to Cue makes it a spot of his own
    and records its pick as deleted, so the pick does not reappear beside it.
  - **Colors follow names, on every track** (`cues.palette`, `cues.paint`). The settings page
    (`/settings`) has Serato's eighteen cue colors for each of the seven names; a change is
    written into every file by the background worker a few tracks a second, with the page up.
    A file whose cues are not as the tool saved them, color included, is left alone: a cue
    recolored in Serato is never undone, by the worker or by a page edit. Cue's own color
    went from white (not one of Serato's) to orange: on restart the worker recolored the five
    Cue cues on four tracks. The rekordbox export will need its eight hot-cue colors mapped.
  - **The mood words** moved from the bottom of the review page to the settings page.
  Reviewed before it went live by three reviewers with a skeptic on each finding: nine
  distinct findings, none that damaged a file, all fixed: a pick renamed to Cue came back
  beside it, and deleting a spot of his own deleted a nearby pick; a deleted pick could take
  the section four bars away, and could come back after several small model shifts; a page
  edit could undo a color set in Serato; the removal was saved apart from the cues; a
  background redraw could drop an add or rename under way; a second finger left a chip stuck;
  Back from the settings page showed old mood words.
- **R110.** The review page from anywhere, over Tailscale. Jason: "would be good to expose
  this as a service i could access from my phone even if i'm not on the home network".
  Offered: Tailscale (a private network between his own devices) or a Cloudflare Tunnel with
  a login in front of the page; opening a port on the router was ruled out, because the page
  has no password and can rename files, write cues and remove tracks. He chose Tailscale.
  The page already answered at any IP address, so the Tailscale address (100.x.y.z) worked
  as it was. `tailnet.py` asks the Tailscale app for this computer's own MagicDNS name
  (`desktop.tailXXXX.ts.net` and `desktop`) and the page answers at those too; every other
  name, other ts.net names included, is still refused (DNS rebinding), and changes from
  another origin are still refused. The name is read when first needed and again at most
  once a minute when an unknown name comes in, off the page's own thread, so installing or
  signing in to Tailscale after the page started needs no restart. Windows Firewall needs a
  rule letting in port 8765 from Tailscale's addresses only (100.64.0.0/10); it is added
  only on Jason's word. *Cost:* the PC must be on and awake. Playing music never depends on
  it. *Not checked:* from the phone over mobile data.
- **R111.** Lyrics, timed word by word, to help pick cues and loops. Jason said yes to the
  download (OpenAI's Whisper "small", 927 MB from huggingface.co, kept in the local model
  cache like the others, run on this computer's processor): "yeah download and the goal is
  to use it to help select loop and cue points". Then "lets highlight the word as it is
  said", and yes to checking against published lyrics ("yeah we can do both").
  - **Where the voice is** comes from the stem levels already measured for every track
    (`Analysis.bar_stems`, R95), not from the vocals stem's loudness alone: on the dense
    remixes synths bleed into the stem, which then reads as voice nearly everywhere. Each
    bar is judged against the track's usual vocal level, taken from the bars over an
    absolute floor of -40 dB; a bar 15 dB or more under it, or under the floor, is clean.
    On the library, the two tracks with no singing never reach -40 dB, and every track
    with singing peaks between -33 and -15 dB. Vocal-heavy remixes have a voice in 80 to
    97% of their bars; Kerala Dust - Kylie has one in a third.
  - **Whisper** hears only the bars with a voice, 28 s at a time, with a time for each word.
    It makes things up over music without a voice ("Thank you for watching" again and
    again) and gets stuck on a word ("hey, hey, hey, ..." for a whole line), so: lines
    that are only filler, that start in a clean bar, or that are one letter held are
    dropped; a word said more than four times running, or a short phrase more than three,
    is cut there; a line said a fourth time in a row is dropped.
  - **Checked against published lyrics** from LRCLIB (lrclib.net), free, no account; it is
    sent the artist and the title without "(feat. ...)", nothing else, and up to five
    published versions come back. A remix chops and reorders the vocal, so each heard line
    is matched on its own against the published line (or two run together) closest to it;
    in a line that matches, published spellings are used and a word heard where one
    published word stands is put right. Whisper's timing is always kept: it is timed to
    this file. The share of lines that matched is kept and shown on the deck; the published
    lyrics are not stored. Offline, or not found, the lines stay as heard. Off with
    `lyrics_check = false` in the config file.
  - **On the deck:** the line being sung under the close-up with the word being sung lit;
    every line listed, tap one to put the deck's line there (then Set here, Add cue here
    or a bar count); a strip along the top of the close-up, pink where there is a voice and
    green where there is none (clean for a loop). The tool places no cue or loop from it.
  - **In the record only** (`lyrics` table), never in the music file. A background worker
    (`lyrics.Lyricist`) does every track whose stems are kept, newest first, one at a time,
    when nothing is being processed. On this computer a track takes about 2 to 8 minutes,
    so the library takes the best part of a day the first time, with the page up.
  - **Quality,** from trial runs on four tracks: clear vocals come out mostly right
    ("Now you're just somebody that I used to know", "I walked into the room dripping in
    gold"); a rough vocal over a dense remix comes out partly wrong, with the timing right.
  Reviewed before rollout (two reviewers, a skeptic on each finding): the voice was judged
  against the track alone, so an instrumental or a short vocal hook read as voice in every
  bar (fixed with the floor above); a held letter lost its case and numbers lost digits; a
  deck opened before a track's lyrics were ready never showed them until a reload. Fixed.
  *Left:* the progress count's total includes tracks that will never have stems.
- **R112.** Loops: change one while it plays, In and Out, half a bar. Jason: "when i change a
  number of bars for a loop, it should jsut continue to play and extand the loop or cut it
  back if it hasn't gone that far so i can experiment, you can also just put an in, out and
  1/2 bar button". A bar count while a loop goes round keeps its start and changes its
  length without stopping; past the new end, it carries on from the start. In marks where a
  loop starts and Out where it ends (both on a beat with Snap on), and it starts going
  round; Out again moves the end. Half a bar joins the counts. A loop set by In and Out is
  named by its length in bars when that is a whole number of half bars, else "Loop". A
  saved loop made longer or shorter is moved in place when saved again (R108).
- **R113.** The key at the front of the title tag, and two-way saving with Serato. Jason:
  "add the key to front of title tag, not file name like you suggest, and have two way
  saving for adjustments, you already have a convention to flag cues that i manualy set,
  you could do the same for serato".
  - **Key in the title:** the title tag reads "8A - Song (Remix)", so the key shows wherever
    Serato shows the title and the list sorts by key. The file name and the record are
    unchanged (renaming files would break Serato's links to them). A new track gets it when
    it is tagged; a key corrected on the page changes it; the background worker puts it on
    tracks done before, one at a time with the page up. A title changed in the DJ software
    is never touched: only a title that is still the tool's own (with any key, or none) is
    rewritten. A title read back has the key taken off, so a track dropped in again does not
    become "8A - 8A - Song". Serato may need its own rescan of the tags to show the change.
  - **Two-way:** what Serato does to a file's hot cues comes back into the record
    (`twoway.adopt`), where it used to be only left alone. A cue moved, renamed or recolored
    there is his (`edited`, `by = "serato"`) and keeps standing in for the pick it did; one
    added there stands in for none; one taken off is gone, and the tool's pick is
    remembered as deleted. A Serato color is kept: colors by name never paint over it. The
    worker looks over the files for this, ten at a time whenever it has nothing else to do,
    so every file every few minutes; the page also takes Serato's changes in before any edit
    instead of refusing it. Only the record changes; the file is never written for this.
    The start marker is the tool's own and is never touched. On the row, a cue set in
    Serato has an orange line under it ("set by you in Serato"), where a cue placed on the
    page has a white one.
  - **An older copy is not an edit.** A file can come back with cues the tool wrote before
    (a Google Drive sync conflict, or Serato writing back what it remembered from an
    earlier load). Taken as his edits, that would pin old picks as his and delete newer
    ones. So the record keeps every hot cue a track has had (`cue_writes`; seeded from the
    records as they were on 2026-12-01, when every file matched its record), and names
    from cue models before R106 ("Start" on a pad, "Bridge", "Highs in") count as the
    tool's own too. A file with nothing new in it and cues the record no longer has is an
    older copy: the worker puts the current cues back, and a page edit goes ahead over it.
    Only taking cues off, with the rest as the record has them, counts as his removal. In a
    file with both his edit and an old cue, only his edit is taken.
  Reviewed before it went live (two reviewers, a skeptic on each finding): ten findings,
  none that damaged a file, all fixed: the older copy above (the one that mattered); a file
  with cues only in Serato's older cue block was edited over (it is refused again); a cue
  from Serato renamed on the page kept its Serato color (it now takes the name's); a cue's
  "?" from before it was his kept the track flagged; times off a whole millisecond read as
  a change on every pass; the title step could write an old key back after a key was set
  on the page; a page edit could write older flags over the second opinions; a key set by
  ear was still disputed by the second listener, and the "(or 3B?)" hint stayed after it.
  *Not two-way yet:* a title or a key changed in Serato is left alone but not taken into
  the record.
- **R114.** Second opinions on the key and the beat grid (`checks.py`), from the stems. Jason:
  "do the second key checker for verification, beat grid check".
  - **Key:** the first key is from the whole mix with the Krumhansl profiles; the second
    listens to the bass and "other" stems only (no drums, no voice) and matches Temperley's
    profiles. Measured on the library: the same key on 64 of 131 tracks, a fifth apart on
    21, relative major and minor on 8 (those all mix), clearly different on 35, and 3 where
    only the second found one. A clear difference flags the track with both keys ("2A or
    3B") and shows "(or 3B?)" beside the key on the row; agreement takes away a weak-key
    flag; setting the key on the page clears both. The key itself is never changed by it.
  - **Beat grid:** a second tracker listens to the drums stem alone; the share of its beats
    within 50 ms of the grid (after its own steady lag) is kept, and under half flags the
    track to listen with Beat click. It agreed on 101 of 131 tracks; where it does not, it
    is mostly sparse organic tracks where it follows the hi-hats. A bar-line check (where
    the bass changes) was tried and dropped: it did not predict any of Jason's own 1 to 3
    beat cue corrections. No half or double tempo error turned up in the grids.
  Done by the background worker for every track with its stems kept, once per version of
  the checks, with the page up.

- **R115.** trackprep starts at logon on Jason's PC, from a Task Scheduler task. Jason: "yes"
  to it starting on its own. The page had been down from 2026-12-01 18:52 to 12-03: started
  from the Claude desktop app's session, it stopped when the app restarted.
  - **Why it could not simply be a task:** the Claude desktop app is a packaged Windows app,
    and Windows keeps that app's writes under `AppData` private to it. uv installed the
    venv's Python (`AppData\Roaming\uv\python\cpython-3.11.18...`) from inside the app on
    11-30, so the file existed only inside the app: started by Task Scheduler, the venv
    said "No Python at ..." though the path looked right. The database, the model cache
    and the venv itself are outside `AppData` and were never affected.
  - **The fix:** that Python was copied to `~\.trackprep\python-3.11.18` (a real folder)
    and `.venv\pyvenv.cfg` points there (the old file kept as `pyvenv.cfg.before-R115`).
    Nothing was reinstalled.
  - `scripts/register_startup_windows.ps1` registers the task "TrackPrep" (no administrator
    needed; `-Uninstall` removes it). It runs `scripts/start_windows.ps1` hidden at logon,
    which does nothing if the page's port already answers, waits on the tool, and passes on
    its exit code so the task restarts it (3 times, a minute apart) after a crash. Logs as
    before: `run-output.log` and `run-errors.log` beside the database.
  - To restart after a code change: `Stop-ScheduledTask TrackPrep` (stopping the tool's
    processes if any remain), then `Start-ScheduledTask TrackPrep`.
  *If wrong:* a `uv sync` run from inside the Claude app may install a Python under
  `AppData` again and point the venv back at it; set `UV_PYTHON_INSTALL_DIR` to a folder
  outside `AppData`, or fix `pyvenv.cfg` again. Not yet tried: an actual logoff and logon.
- **R116 (2026-12-05): date added, and the review page sorts and filters by mood.** Jason
  asked to sort the songs by key, BPM, time added and tag, on the review page with the
  previews.
  - Each track now keeps when it was added (`tracks.added`, local time). New tracks get
    the time they are saved. Older ones are filled in once at start-up, on a background
    thread, from the creation date of their copy in `Originals`, matched by content hash:
    that copy is made when the song comes in and never written again. The `Set Bucket`
    file is no good for this, because every tag save makes it anew; it is only the fallback
    when no original matches. On the real library: 129 on 30 Nov, the rest since.
  - Sort: Newest (the default, as before), Oldest, BPM (slowest first), Key (round the
    Camelot wheel, 1A, 1B, 2A ... then BPM), Energy (highest first), Name (artist). Mood
    filter: one word at a time, with counts. Both are in the page's address, so a link or
    a home-screen shortcut keeps them. Each row shows "added 5 Dec 2026".
  - Not in this: genres (waiting on a Discogs test; MusicBrainz gave the original artist's
    genre for remixes), mix pairs on the page (Jason keeps them in
    `DJ Music\mix-pairs.txt` for now), a key filter.
  *If wrong:* a creation date Google Drive reset (a re-download of the whole Drive) would
  put every older song on that day; the order among them would still follow processing.
- **R117 (2026-12-05): key at the end of the title, jobs for pads 1 to 3, breakdown length,
  name cleanup.** Jason: "we want the key code in the title after not before cause it's
  impossible to sort", and re-cue every track he has not set by hand with pad 1 "at the
  first major beat / kick drum", pad 2 the first breakdown, pad 3 the first drop, pad 4 "the
  next whatever we defaulted to before", and "make sure the breakdown to drop is a standard
  length of 32 bars, if not it needs to be highlighted".
  - Title tag: "Song (Remix) - 8A" (was "8A - Song (Remix)", R113). The background worker
    moves the key on every title that is still the tool's own; a title changed in Serato
    is left alone, as before. Reading a title takes the key off either end.
  - Cue model 4. Pad 1 Beat in on every track: the first bar of the first run of four bars
    with the kick and bass in (bass less than 8 dB under the track's full bass, the same
    measure as R82). Without bar levels, the first bar (after a beatless opening, the
    first bar with a beat). Pad 2 the first Breakdown. Pad 3 the Drop out of it: the first
    drop after the first breakdown, so a drop before any breakdown (a stripped intro, then
    the kick) does not take it. Pad 4 the most useful of the rest, picked as pads 1 to 4
    were before: normally the way out. Pads 5 to 8 the rest, in time order.
  - My calls: a pad whose job nothing fills (no breakdown, no drop) takes the next most
    useful cue rather than standing empty, since on the 4-pad DDJ-SB2 an empty pad is a
    lost one; the track's cue names show what is there. Where the kick first comes in on
    a drop (stripped intro), that bar is pad 1's Beat in and gets no second cue. A pad's
    job keeps an unsure pick (marked "?").
  - Breakdown length: the bars from the first Breakdown cue to the first Drop cue after it,
    whoever placed them. Anything more than a bar off 32 is flagged with the count. Measured
    on the library before the re-cue (without the second listeners): of 124 tracks with
    such a pair, 46 are 8 bars, 20 are 16, 9 are 32, the rest scattered. A strict 32 flags
    about 115 tracks; Jason was asked whether 8 and 16 should pass too, and chose "8, 16 or
  32 bars" (2026-12-07). The flag now reads "not 8, 16 or 32". The worker brings
    every track's cue flags up to the current rule once a run from the cues it has
    (`Recuer._flag_one`), so changing the rule needs only a restart. A confirmed track
    keeps its flags.
  - Names: a "(192k)" bracket and "(Music Video)" are junk; a title's last " - X" goes when
    X is the artist or an uploader ("... Records", "... Music"); an uploader as the artist
    ("Defected Records" / "Fatboy Slim 'Praise You'") gives way to the artist in the title.
    On the library this changes exactly the six names that came through with these, and no
    other. Applies to new tracks; the six (and three named by hand) are renamed through the
    review page's own rename.
  *If wrong:* the kick measure is the bass band, so a bassline that comes in before the kick
  puts Beat in early. The 32-bar flag could swamp the flagged list.
- **R118 (2026-12-07): a countdown to the next cue, and the duplicates out.** Jason: "include
  a beat/bar countdown to the next cue point".
  - On the review page's deck, beside the time: "D in 28", the beats left on the track's
    beat grid, bright in the last bar. First built as bars and beats; Jason: "should just
    be beats total ... next to the time not bouncing around everywhere cause of line
    breaks", so it is beats only, short, and held on the time's line at a fixed width. It reads the cues
    off the row's pads, so a cue he has just moved counts at once. Without a beat grid it
    counts seconds. Not in Serato: the tool cannot add to Serato's own display.
  - Duplicates: seven songs were in twice ("(2)"). Each pair was checked to be the same
    recording (the audio matches at 99% or more at 30, 90 and 150 seconds), and none had a
    cue of his. The lower bit rate copy of each went to `Needs attention` through the
    page's Remove; the copy kept lost its "(2)".
  - Loops were not changed (Jason asked why they had been): a loop of any length is In then
    Out, with Snap to beat off for one that is not on a beat (R112).
- **R119 (2026-12-07): a counted loop starts from the line.** Jason: "loop from drop or
  whatever cue seems new that should just be from wherever". Since R108 a bar count started
  the loop at the cue selected on the deck, and the deck opens on a cue when one is tapped,
  so the loop jumped there. Now it starts where the line is (on the nearest beat with Snap
  on), cue selected or not. A loop going round still keeps its start when the count changes.

Not done yet, agreed or proposed in the same session:

- Using the stems for cues (R95).
- Running `trackprep covers` by itself when a new track is filed.
- Moving, adding or deleting a cue from the cue page. It would write cues into the file
  from the review page, which the "never overwrite a cue" rule does not allow today; ask
  Jason before building it.
- A "Build" cue for the last bars before a drop.
- A second beat tracker to cross-check the tempo and beat grid (offered, not answered).

- `Originals` kept only until Jason confirms a track (he was offered this; not answered).
- The cover the tool draws does not show the Camelot code.
- Reading Serato cues back out of the files into a rekordbox XML at upgrade time. Until then
  Serato cue tags stay the only cue format, so the file remains the source of truth.
- The install script still writes `Music/TrackPrep` as the root.
- The new code has only been run on plain Windows (Python 3.11 through `uv`). It has not run
  under WSL. Six older tests fail on plain Windows and did before this work: four for the
  install script (it needs Linux), one TOML test that writes a Windows path with
  backslashes, and one loudness test with a file name Windows does not allow.
- Processing first ran on Jason's real tracks on 2026-11-30, on plain Windows with both
  models. Nothing has been loaded in Serato yet, so the cues, tags and leveling are still
  unheard and unseen in DJ software.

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
