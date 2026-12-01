"""Review flags: plain sentences a track carries for the owner to look at on its row."""

FLAG_NO_NAME = "No artist or title could be found. Check the name."
FLAG_NAME_GUESSED = "The name came from the file name only. Check artist and title."
FLAG_NO_MOODS = "No mood words were guessed. Tap the ones that fit."
FLAG_NO_KEY = "No key was found."
FLAG_WEAK_KEY = "The key ({code}) is a weak guess. Check it by ear."
WEAK_KEY_START = "The key ("  # how every weak-key flag begins, whatever the code
FLAG_NO_TEMPO = "No tempo was found, so it has only a start cue."
FLAG_UNSURE_CUES = "Cues marked ? are a guess; nothing else heard a change there: {names}."
UNSURE_CUES_START = "Cues marked ?"  # how every unsure-cues flag begins
FLAG_LONG = "A long one ({minutes} minutes): cue placement is rougher."
FLAG_SHORT = "Very short ({seconds} seconds). Is it a whole song?"
FLAG_NOT_LEVELED = "Not leveled: {note}."
