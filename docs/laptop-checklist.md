# Laptop checklist

Work through this once, on the laptop, in order. Some answers change a line in
`~/.trackprep/config.toml`; each item says which. Tick each box and write what you saw on
its `Observed:` line, even when it passed: the notes are what tells us what to fix.

**Allow** about 3 to 4 hours, much of it waiting on downloads and on the models. You can stop
between sections.

**Have to hand**

- The DDJ-SB2 plugged in, and Serato DJ Lite installed.
- One track you know well, longer than about three and a half minutes, with no cues set in
  Serato. Called the *known track* below.
- A second track, also with no cues. Called the *second track*.
- Five more tracks you have not used for anything else, at least one a well-known commercial
  release (for the optional lookup in item 18).
- A large mp3 (100 MB or more if you have one) on a USB stick.
- One obviously loud track and one obviously quiet track, also not used for anything else
  (for item 19).
- Your phone, on the same wifi as the laptop.

## Before you start: a few commands to reuse

Every command below is typed in the Ubuntu window unless it says PowerShell. Start each
session with these lines (they set short names used below, and are lost when the window
closes; replace the two Windows paths with your own):

    cd ~/dj-track-prep
    TP="$(uv run python -c 'from trackprep.config import load_settings; print(load_settings().root)')"
    TEST="$(dirname "$TP")/TrackPrep Cue Test"
    KNOWN="$(wslpath 'C:\Users\<you>\Music\<known track>.mp3')"
    SECOND="$(wslpath 'C:\Users\<you>\Music\<second track>.mp3')"

`echo "$TP"` should print your `TrackPrep` folder as `/mnt/c/...`. `TrackPrep Cue Test` sits
next to it in your Music folder, outside the tool's own folders.

## 0. Install

1. Follow "Install" in [README.md](../README.md): the Ubuntu command, then the PowerShell one.
   Keep the Ubuntu window's last lines; item 9 needs them.
2. In PowerShell: `wsl --shutdown`, then open Ubuntu again. This turns on the networking the
   phone needs, and makes sure trackprep is not running yet: until section 4 you run it by
   hand.

## 1. Cues in Serato

- [ ] **1. Pads 1 to 4 jump to the cues the tool wrote.**
  Do: `uv run python scripts/check/write_test_cues.py "$KNOWN" "$TEST"`, then, before Serato
  sees the copy, save its frames for items 4 and 5:
  `uv run python scripts/check/dump_serato_frames.py "$TEST/$(basename "$KNOWN")" > ~/cues-tool.txt`.
  In Serato DJ Lite drag the `TrackPrep Cue Test` folder from Explorer onto the crates panel,
  load the copy on deck 1, put the pads in Hot Cue mode and press pads 1 to 4.
  Pass: they jump to 0:05, 0:30, 1:00 and 1:30, and the cues are named C1 to C4.
  If not: carry on with 2, then do 6.
  Observed:

- [ ] **2. Cues 5 to 8 survive Serato saving the file.**
  Do: leave the copy loaded until Serato has analyzed it (the waveform is drawn), then close
  Serato. Run `uv run python scripts/check/read_cues.py "$TEST/$(basename "$KNOWN")"` and
  `uv run python scripts/check/dump_serato_frames.py "$TEST/$(basename "$KNOWN")" | grep '^Serato'`.
  Pass: the dump lists frames Serato added (such as `Serato Analysis` or `Serato Overview`),
  which shows Serato saved the file, and read_cues still lists C1 to C8 at 0:05, 0:30, 1:00,
  1:30, 2:00, 2:30, 3:00 and ten seconds before the end.
  Also: note whether the dump lists a frame described exactly `Serato Autotags`. The tool
  uses that frame to recognize a track Serato has already analyzed and leave its level alone.
  If cues 5 to 8 are gone: note it. Pads 5 to 8 can be put back later with
  `trackprep rewrite-cues` (README, "Moving to an 8-pad controller"); also do 6.
  If no Serato frames were added: Serato did not save; load the copy again, let it analyze,
  close Serato, and repeat.
  Observed:

- [ ] **3. Serato shows the tool's cues when the file also has Serato's older cue block.**
  Do: `cp "$SECOND" "$TEST/"`, load that copy in Serato, let it analyze, close Serato.
  `uv run python scripts/check/dump_serato_frames.py "$TEST/$(basename "$SECOND")" | grep '^Serato'`
  should now list `Serato Markers_` (the older block, with empty slots). Then
  `uv run python scripts/check/write_test_cues.py "$TEST/$(basename "$SECOND")" "$TEST/old block"`,
  drag the `old block` folder into Serato, load that copy and press pads 1 to 4.
  Pass: they jump to 0:05, 0:30, 1:00 and 1:30.
  If not: note it; the tool's handling of the older block needs changing (tell Claude).
  If Serato did not add `Serato Markers_`: write "not testable, Serato wrote no older block".
  Observed:

- [ ] **4. Serato accepts the tool's cue block without a track color.**
  Do: open `~/cues-tool.txt` (`less ~/cues-tool.txt`, `q` to quit) and find the
  `Serato Markers2, decoded payload` lines.
  Pass: the payload starts `01 01 43 55 45` (version, then `CUE`), not `01 01 43 4f 4c 4f 52`
  (`COLOR`), so the file Serato read in item 1 had no track color; if item 1 passed, this
  passes too.
  If the payload starts with `COLOR` (`01 01 43 4f 4c 4f 52`): that track was loaded in
  Serato at some point before, and the color is Serato's own track color, not something the
  tool wrote, so this check tells us nothing. Repeat items 1 and 4 with a track that has
  never been loaded in Serato (point `KNOWN` at it first).
  If item 1 failed: this may be why; tell Claude (the tool would need to write a color entry).
  Observed:

- [ ] **5. Byte comparison with a cue Serato wrote itself.**
  Do: `cp "$KNOWN" "$TEST/By hand.mp3"`, load `By hand` in Serato, set one hot cue on pad 1 at
  about 0:05, close Serato. Then
  `uv run python scripts/check/read_cues.py "$TEST/By hand.mp3"` and
  `uv run python scripts/check/dump_serato_frames.py "$TEST/By hand.mp3" > ~/cues-serato.txt`.
  Compare the `Serato Markers2, decoded payload` sections of `~/cues-tool.txt` and
  `~/cues-serato.txt` (`diff ~/cues-tool.txt ~/cues-serato.txt` shows every difference).
  Look for: does Serato's payload end with a `00` byte straight after its last entry (the
  tool's does not)? Does Serato add `COLOR` or `BPMLOCK` entries? Is each `CUE` entry laid out
  the same way?
  Pass: no difference other than cue positions, names, colors and the extra entries.
  Either way: copy both files to Windows (`cp ~/cues-*.txt "$TEST/"`) and give them to Claude
  to compare.
  Observed:

- [ ] **6. Only if 1 or 2 failed: the same in Mixxx.**
  Do: install Mixxx 2.4 or later. Add the `TrackPrep Cue Test` folder to its library,
  right-click the first copy, Metadata, Import From File Tags. Load it and use hot cues 1 to 8.
  Pass: hot cues 1 to 4 jump to 0:05, 0:30, 1:00, 1:30, and 5 to 8 are there.
  If Mixxx works and Serato does not: Mixxx becomes the DJ software; tell Claude. No settings
  change.
  Observed:

## 2. Set Bucket in Serato

- [ ] **7. Serato picks up new tracks in the `Set Bucket` folder by itself.**
  Do: drag the `Set Bucket` folder (in `TrackPrep`) from Explorer onto Serato's crates panel.
  Close Serato. In Explorer copy `TrackPrep Cue Test\old block\<second track>` into
  `Set Bucket`. Open Serato and look in the Set Bucket entry.
  Pass: the track is there without dragging the folder again.
  If it passes: leave `setbucket_mode = "folder"` in `~/.trackprep/config.toml`. Do 8 anyway;
  its answer is worth having.
  Observed:

- [ ] **8. The tool can add a track to a Serato crate.**
  Do: in Explorer check that `_Serato_\Subcrates` is in your Music folder, next to `TrackPrep`.
  If it is not there: stop here, write down where your `_Serato_` folder is (or that you
  cannot find one), and do not run the command below; it would create a stray folder that
  Serato never reads. Tell Claude.
  Close Serato, then write the crate the way the tool would:
  `uv run python -c 'import sys; from pathlib import Path; from trackprep.config import load_settings; from trackprep.serato import add_to_set_bucket_crate; s = load_settings(); s.setbucket_mode = "crate"; add_to_set_bucket_crate(Path(sys.argv[1]), s)' "$TP/Set Bucket/$(basename "$SECOND")"`
  Open Serato and open the crate named `Set Bucket`.
  Pass: the track is in the crate and plays (the path format written from WSL is right).
  If 7 failed and this passed: set `setbucket_mode = "crate"` in `~/.trackprep/config.toml`
  (`nano ~/.trackprep/config.toml`). If both failed: leave `folder`, drag the folder into
  Serato again whenever new tracks are missing, and tell Claude.
  Afterwards: delete the test file from `Set Bucket` in Explorer.
  Observed:

## 3. The models

Items 9 and 12 run the tool by hand with `trackprep process`. If you have logged off and on
to Windows (or restarted) since installing, the startup task has already started trackprep
in the background, and the command would race it for the same file. Stop it first, in
Ubuntu: `pkill -INT -f "trackprep run"`, and wait a few seconds. Do this again after any
later logon until you reach section 4.

- [ ] **9. The section model installed, and how long one track takes.**
  Do: read the last lines the install printed: `Section model: all-in-one-infer` or
  `Section model: fallback`, and check the same value on the `structure_package` line of
  `~/.trackprep/config.toml`. Then copy the second track into `Inbox` with Explorer and run
  `time trackprep process "$TP/Inbox/$(basename "$SECOND")"`.
  Pass: it prints `filed in Set Bucket as ...`; note the `real` time in minutes.
  If the install said `fallback`: the tool works without the section model (cues come from
  energy changes only); leave `structure_package = "fallback"` and tell Claude what the
  install printed above that line. If a track takes too long to live with (say over ten
  minutes), setting `structure_package = "fallback"` makes it much faster.
  Observed:

- [ ] **10. The two slow tests pass with the real models.**
  Do: `uv run pytest -m slow -v -rs`
  Pass: `2 passed` and nothing skipped. (If `structure_package` is `fallback`, the section
  model test is skipped; that is expected.)
  If a test is skipped or fails: copy the output for Claude.
  Observed:

- [ ] **11. The mood model's settings.**
  Do:
  `uv run python -c 'from transformers import ClapConfig, ClapProcessor as P; m = "laion/larger_clap_music"; print("truncation =", P.from_pretrained(m, local_files_only=True).feature_extractor.truncation); print("enable_fusion =", ClapConfig.from_pretrained(m, local_files_only=True).audio_config.enable_fusion)'`
  Pass: nothing to pass or fail; write down both values. If they are `fusion` and `True`, mood
  guesses can vary very slightly from run to run on short tracks; tell Claude.
  Observed:

- [ ] **12. Prep works with no internet.**
  Do: turn on airplane mode. Copy the known track into `Inbox` with Explorer and run
  `trackprep process "$TP/Inbox/$(basename "$KNOWN")"`.
  Pass: it prints `filed in Set Bucket as ...`.
  If not: copy the end of `~/.trackprep/trackprep.log` for Claude.
  Afterwards: turn airplane mode off.
  Observed:

## 4. The whole tool

Start the tool the way it runs every day: in PowerShell, `Start-ScheduledTask -TaskName TrackPrep`.
After a minute `http://localhost:8765` should show the review page.

- [ ] **13. Three tracks go all the way through.**
  Do: drop three of the unused tracks into `Inbox` with Explorer. Wait (item 9's time, per
  track).
  Pass, for each: it is in `Set Bucket` under a cleaned `Artist - Title (Version).mp3` name;
  in Serato pads 1 to 4 have cues, the genre column shows mood words, comments show `E1` to
  `E10`, and there is a cover image; it is on the review page.
  If one lands in `Needs attention`: the `.txt` beside it says why (README, "Needs attention").
  Note: the tool always saves its finished files with ID3 version 2.4 tags, while the cue
  checks in section 1 used a copy at the track's own tag version. So if the pads are empty
  here although item 1 passed, the version 2.4 conversion is the likely cause; tell Claude.
  Also: press pad 2 on one of them and note whether it lands right on the beat, or slightly
  early or late. Different mp3 decoders can disagree by tens of milliseconds.
  Observed:

- [ ] **14. A slow copy is not picked up half-finished.**
  Do: copy the large mp3 from the USB stick straight into `Inbox` with Explorer.
  Pass: it ends up in `Set Bucket` (not `Needs attention`), and plays to its end in Serato at
  the right length.
  If not: tell Claude, with the `.txt` reason and the end of `~/.trackprep/trackprep.log`.
  Also: `find "$TP/Set Bucket" -name '*.mp3' -size 0` lists any empty `.mp3` there (an
  interrupted filing can leave one on a drive without hard links); note any it prints.
  Observed:

- [ ] **15. A track open in Serato is not changed under it.**
  Do: load one of item 13's tracks in Serato and play it. On the review page, tap one of its
  mood words.
  Pass: the row shows "Could not update the file -- it may be open in your DJ software. Close
  it there and try again." and the word does not change. Eject the track in Serato, tap again:
  it changes.
  If instead the change went through while Serato had the track loaded: note that, and note
  whether playback glitched. Then, in Serato, check that the track still plays from start to
  end and still shows its cues on pads 1 to 4. Tell Claude either way.
  Also: run item 14's `find` line again and note any empty `.mp3` it prints.
  Observed:

- [ ] **16. Tapping words while a track plays on the review page does not disturb playback.**
  Do: on the review page press play on a track, then tap its own mood words on and off
  several times while it plays.
  Pass: playback carries on without stopping, skipping or restarting.
  If not: note what happened; tell Claude.
  Observed:

- [ ] **17. Correcting a track from the phone.**
  Do: find the laptop's address with `ipconfig` in PowerShell (IPv4 Address under the Wi-Fi
  adapter). On the phone open `http://<that address>:8765` and switch one word on a track.
  In Serato right-click that track, "Rescan ID3 Tags".
  Pass: the page opens on the phone, and the genre column in Serato shows the change.
  If the page does not open: in Windows Settings, Network, set the wifi to Private; check
  `%UserProfile%\.wslconfig` has `networkingMode=mirrored` under `[wsl2]` and that you ran
  `wsl --shutdown` after the PowerShell script. If the script said the Hyper-V rule was not
  added, tell Claude.
  Observed:

- [ ] **18. Optional: the online lookup.**
  Only if you want it. Do: get a free AcoustID key (README, "Optional online lookup") and add
  `acoustid_key = "<key>"` to `~/.trackprep/config.toml`. Restart the tool:
  `pkill -INT -f "trackprep run"`, wait for it to stop, then `Start-ScheduledTask -TaskName TrackPrep`.
  Check `fpcalc -version` prints a version. Drop the well-known track into `Inbox`.
  Pass: its artist, title and year are right and the cover is the real artwork, not a drawn
  one.
  If not: copy the lookup lines from `~/.trackprep/trackprep.log` for Claude.
  Observed:

- [ ] **19. A loud track and a quiet one play at about the same level.**
  Do: drop the loud track and the quiet track into `Inbox` with Explorer and wait for both to
  reach `Set Bucket`. In Serato load one on each deck, set both channel faders and gain knobs
  the same, and play them back to back without touching the gain knobs. Note whether Serato's
  Auto Gain is on. Then `grep leveled ~/.trackprep/trackprep.log | tail -2` shows what the
  tool did to each; copy those two lines.
  Pass: they sit at about the same level, and neither has any click, dropout or distortion.
  A very dynamic quiet track may stay a little quieter: the tool will not raise it so far
  that its peaks clip.
  If not: note which is louder and by roughly how much, or where the click or distortion is,
  and tell Claude.
  Observed:

- [ ] **20. Everything starts by itself after a restart.**
  Do: restart Windows and log in. Do not open Ubuntu or anything else. Drop the last unused
  track into `Inbox`.
  Pass: it appears in `Set Bucket` and on the review page.
  If not: in PowerShell, `Get-ScheduledTaskInfo -TaskName TrackPrep` shows the last run time
  and result; tell Claude what it says.
  Observed:

## When you are done

Delete the `TrackPrep Cue Test` folder and `~/cues-*.txt` if you like. Send the filled-in
checklist (and the two cue dumps from item 5) to Claude.

## Loops (needs Serato DJ Pro; DJ Lite cannot show saved loops)

- Save a loop on a track's deck on the review page. In Serato DJ Pro, load the track: the
  loop is in its saved loops, at the same bars, and plays round cleanly.
- Let Serato save the track (set a cue there), then check on the review page that the loop
  is still listed as saved, and that deleting it there removes it in Serato too.
- If a loop or a cue does not show, see R108 in `docs/decisions.md` ("Left, and worth a
  look in Serato").
