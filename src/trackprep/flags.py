"""Review flags: plain sentences a track carries for the owner to look at on its row."""

FLAG_NO_NAME = "No artist or title could be found. Check the name."
FLAG_NAME_GUESSED = "The name came from the file name only. Check artist and title."
FLAG_NO_MOODS = "No mood words were guessed. Tap the ones that fit."
FLAG_NO_KEY = "No key was found."
FLAG_WEAK_KEY = "The key ({code}) is a weak guess. Check it by ear."
WEAK_KEY_START = "The key ("  # how every weak-key flag begins, whatever the code
FLAG_NO_TEMPO = "No tempo was found, so it has only a start cue."
# Second opinions (R114). Each begins the same way, so it can be found and replaced.
FLAG_KEYS_DIFFER = "Two key listeners differ: {mine} or {theirs}. Check it by ear and set the key."
KEYS_DIFFER_START = "Two key listeners differ"
FLAG_KEY_SUGGESTED = "No key was found at first; a second listener hears {theirs}. Check it by ear and set the key."
KEY_SUGGESTED_START = "No key was found at first"
FLAG_GRID_DOUBT = ("A second beat tracker agrees with the beat grid on only {share}% of the beats. "
                   "Listen with Beat click on the deck.")
GRID_DOUBT_START = "A second beat tracker"


def check_flags(flags: list[str], result: dict, first_key: str | None) -> list[str]:
    """`flags` brought up to date with a second opinion (`checks.check`): a clear key
    disagreement, a key where there was none, or a beat grid the second tracker mostly does
    not agree with. Where both key listeners agree, a weak-key flag goes."""
    from trackprep.checks import GRID_DOUBT
    kept = [f for f in flags if not f.startswith((KEYS_DIFFER_START, KEY_SUGGESTED_START, GRID_DOUBT_START))]
    relation, theirs = result.get("key_relation"), result.get("key")
    if relation == "same":
        kept = [f for f in kept if not f.startswith(WEAK_KEY_START)]
    elif relation == "other":
        kept.append(FLAG_KEYS_DIFFER.format(mine=first_key, theirs=theirs))
    elif relation == "none" and not first_key and theirs:
        kept.append(FLAG_KEY_SUGGESTED.format(theirs=theirs))
    share = result.get("beats")
    if share is not None and share < GRID_DOUBT:
        kept.append(FLAG_GRID_DOUBT.format(share=round(share * 100)))
    return kept
FLAG_UNSURE_CUES = "Cues marked ? are a guess; nothing else heard a change there: {names}."
UNSURE_CUES_START = "Cues marked ?"  # how every unsure-cues flag begins
# The first breakdown to the drop out of it is normally 32 bars (R117).
FLAG_BREAKDOWN_BARS = "Breakdown to drop is {bars} bars, not the standard 32. Listen to it."
BREAKDOWN_BARS_START = "Breakdown to drop is"
CUE_FLAG_STARTS = (UNSURE_CUES_START, BREAKDOWN_BARS_START)  # the flags that follow the cues
FLAG_LONG = "A long one ({minutes} minutes): cue placement is rougher."
FLAG_SHORT = "Very short ({seconds} seconds). Is it a whole song?"
FLAG_NOT_LEVELED = "Not leveled: {note}."
