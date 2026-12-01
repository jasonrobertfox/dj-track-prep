"""Lyrics, timed to the track, from its vocals stem (R111).

Jason wants them "to help select loop and cue points". So this module finds two things in
each track and keeps them in the record (never in the music file):

- how much voice each bar has: the vocals stem's level in that bar against the track's
  usual vocal level (from the stem levels measured for every track, R95). A bar 15 dB or
  more under it has no voice to speak of: a clean place for a loop. The stem's loudness
  alone does not say where a voice is in a dense remix, because synths bleed into it, so
  the level is judged against the track's own;
- the words: OpenAI's Whisper ("small", run on this computer from the local model cache)
  listens to each vocal stretch and writes down what is sung, with times.

The review page's deck shows the line being sung, lists every line to jump to, and marks
on the close-up where vocals are and the stretches with none: clean places for a loop. The
tool never places a cue or a loop from this; Jason does.

Whisper makes things up over music with no voice in it ("Thank you for watching") and can
get stuck repeating a word, so it only hears the bars with a voice, and lines that are only
filler, lines that fall in clean bars, and runs of one word are dropped or cut short.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass

import numpy as np

from trackprep.store import Store
from trackprep.structure import stems_folder

log = logging.getLogger(__name__)

VERSION = 2  # raise it when the way lyrics are made changes: every track is done again
#   2  each word timed, so the deck can light the word being sung
MODEL_ID = "openai/whisper-small"
WHISPER_SR = 16000
PIECE_SECONDS = 28.0  # Whisper hears 30 s at a time
CLEAN_UNDER_DB = 15.0  # a bar this far under the track's usual vocal level has no voice
USUAL_PERCENTILE = 85  # the track's usual vocal level: its sung bars' 85th percentile
# A bar whose vocals stem is under this has no voice, whatever the rest of the track does:
# on the library, the two tracks with no singing never reach it, and every track with
# singing peaks between -33 and -15 dB.
VOICE_FLOOR_DB = -40.0
LEVEL_FLOOR_DB = -40.0  # how far down a bar's level is shown
NEW_LINE_GAP = 0.6  # seconds between two words that start a new line
LONG_LINE = 60  # characters: a line is ended at a comma past this, and for good at 70
HARD_LINE = 70
PAUSE_SECONDS = 1.0
IDLE_SECONDS = 30.0
RECHECK_SECONDS = 3600.0  # how often a track whose check could not reach the site is tried
# Lines Whisper is known to make up over music; a line that is only one of these is dropped.
_FILLER = re.compile(r"^\W*(thank(s| you)( (so|very) much)?( for watching| for listening)?|"
                     r"(please )?subscribe.*|you|bye|music|\(?music\)?|♪+|\.+)\W*$", re.I)


@dataclass(frozen=True)
class Line:
    start: float
    end: float
    text: str
    words: tuple = ()  # ((start, end, word), ...), in order: the line's text is these joined


def vocal_bars(a) -> list[tuple[float, float, float]]:
    """(start, end, level) for each bar: the vocals stem's level in that bar against the
    track's usual vocal level, in dB (0 is usual, -15 or lower is clean). The usual level
    is taken from the bars that have a voice at all (over `VOICE_FLOOR_DB`), so a track with
    a short vocal hook, or none, does not count its quiet bars as usual. Empty when the
    track's stems were never measured."""
    bars = sorted(a.bar_stems or [], key=lambda b: b[0])
    if len(bars) < 4:
        return []
    voice = np.array([b[3] for b in bars], dtype=float)
    sung = voice[np.isfinite(voice) & (voice > VOICE_FLOOR_DB)]
    usual = float(np.percentile(sung, USUAL_PERCENTILE)) if sung.size else None
    if usual is not None:
        usual = max(usual, float(sung.max()) - CLEAN_UNDER_DB)
    out = []
    for i, b in enumerate(bars):
        if i + 1 < len(bars):
            end = bars[i + 1][0]
        else:
            end = min(a.duration, b[0] + (b[0] - bars[i - 1][0]))
        if usual is None or not np.isfinite(b[3]) or b[3] <= VOICE_FLOOR_DB:
            level = LEVEL_FLOOR_DB
        else:
            level = max(LEVEL_FLOOR_DB, min(6.0, b[3] - usual))
        out.append((round(b[0], 3), round(end, 3), round(level, 1)))
    return out


def voiced_pieces(levels: list[tuple[float, float, float]]) -> list[tuple[float, float]]:
    """The stretches of bars with a voice, each cut to what Whisper hears at once."""
    runs: list[list[float]] = []
    for start, end, level in levels:
        if level <= -CLEAN_UNDER_DB:
            continue
        if runs and abs(start - runs[-1][1]) < 0.05:
            runs[-1][1] = end
        else:
            runs.append([start, end])
    pieces = []
    for a, b in runs:
        x = a
        while x < b - 0.5:
            pieces.append((round(x, 2), round(min(b, x + PIECE_SECONDS), 2)))
            x += PIECE_SECONDS
    return pieces


_WORD = re.compile(r"\w[\w']*")
_DRAWN = re.compile(r"([^\W\d_])\1{3,}")  # one letter held: "Rrrrrrr", "Sooooo" (case kept)


def lines_from_words(words: list[tuple[float, float, str]]) -> list[Line]:
    """Words, each timed, put into lines: a new line after a pause, after a full stop, at a
    comma once the line is long, and always before it is too long to read."""
    lines: list[Line] = []
    current: list[tuple[float, float, str]] = []

    def close():
        if current:
            text = " ".join(w for _, _, w in current)
            lines.append(Line(current[0][0], current[-1][1], text, tuple(current)))
            current.clear()

    for w in words:
        text = w[2].strip()
        if not text:
            continue
        word = (round(w[0], 2), round(w[1], 2), text)
        if current:
            length = len(" ".join(x for _, _, x in current))
            last = current[-1][2]
            if (word[0] - current[-1][1] > NEW_LINE_GAP or last[-1] in ".!?"
                    or (last[-1] == "," and length > LONG_LINE) or length + 1 + len(text) > HARD_LINE):
                close()
        current.append(word)
    close()
    return lines


def clean_lines(lines: list[Line], levels: list[tuple[float, float, float]] = ()) -> list[Line]:
    """Drop the lines Whisper makes up: filler, lines that start in a clean bar, one letter
    held for a whole line, and a line said a fourth time in a row; cut a word said more than
    four times running, or a short phrase more than three, as it gets stuck; shorten a held
    letter. In time order, no line twice. The words and their times follow the text."""
    def clean_at(t: float) -> bool:
        return any(a <= t < b and level <= -CLEAN_UNDER_DB for a, b, level in levels)

    kept: list[Line] = []
    heard: list[str] = []
    seen = set()
    for line in sorted(lines, key=lambda l: l.start):
        words = list(line.words) or [(line.start, line.end, t) for t in line.text.split()]
        words = _cut_runs(words)
        words = [(a, b, _DRAWN.sub(lambda m: m.group(1) * 3, w)) for a, b, w in words]
        text = " ".join(w for _, _, w in words)
        letters = re.sub(r"\W", "", line.text.lower())
        if len(letters) > 6 and max(letters.count(ch) for ch in set(letters)) > 0.8 * len(letters):
            continue  # one letter held for the whole line: Whisper stuck, not words
        if not text or _FILLER.match(text) or clean_at(line.start) or (line.start, text) in seen:
            continue
        seen.add((line.start, text))
        low = text.lower()
        # Whisper going round: a line (or a long line it split in two) a fourth time. Judged
        # on every line heard, dropped ones too, so a dropped half does not hide the other.
        going_round = any(len(heard) >= 3 * n and heard[-n] == low and heard[-3 * n:] == heard[-n:] * 3
                          for n in (1, 2))
        heard.append(low)
        if going_round:
            continue
        timed = tuple(words) if line.words else ()
        kept.extend(_split_long(Line(line.start, words[-1][1] if line.words else line.end, text, timed)))
    return kept


def _plain(word: str) -> str:
    return "".join(_WORD.findall(word.lower()))


def _cut_runs(words: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """Cut where Whisper gets stuck: one word said more than four times running is cut after
    the fourth, a phrase of two to four words said more than three times after the third.
    The last word kept gets "..."."""
    low = [_plain(w) for _, _, w in words]
    for i in range(len(low)):
        if not low[i]:
            continue
        for n, keep in ((1, 4), (2, 3), (3, 3), (4, 3)):
            phrase = low[i:i + n]
            if len(phrase) < n:
                break
            times = 1
            while low[i + times * n:i + (times + 1) * n] == phrase:
                times += 1
            if times > keep:
                cut = words[:i + keep * n]
                a, b, w = cut[-1]
                return cut[:-1] + [(a, b, w.rstrip(",.!?") + "...")]
    return words


def _split_long(line: Line) -> list[Line]:
    """`line`, or its parts where it pauses (after a comma or a full stop) when it is too
    long to read under the waveform. With its words timed, each part keeps its own words;
    without, each part is timed by where it falls in the line."""
    if len(line.text) <= HARD_LINE:
        return [line]
    if line.words:
        return lines_from_words(list(line.words))
    parts, current = [], ""
    for piece in re.split(r"(?<=[,.!?])\s+", line.text):
        if current and len(current) + 1 + len(piece) > HARD_LINE:
            parts.append(current)
            current = piece
        else:
            current = f"{current} {piece}".strip()
    if current:
        parts.append(current)
    if len(parts) == 1:
        return [line]
    total = sum(len(p) for p in parts)
    span = max(0.0, line.end - line.start)
    out, done = [], 0
    for part in parts:
        start = line.start + span * done / total
        done += len(part)
        out.append(Line(round(start, 2), round(line.start + span * done / total, 2), part.rstrip(",")))
    return out


class Transcriber:
    """Whisper, loaded from the local model cache only, the first time it is needed."""

    def __init__(self) -> None:
        self._asr = None
        self._lock = threading.Lock()

    def _load(self):
        if self._asr is None:
            from transformers import WhisperForConditionalGeneration, WhisperProcessor, pipeline
            model = WhisperForConditionalGeneration.from_pretrained(MODEL_ID, local_files_only=True).eval()
            proc = WhisperProcessor.from_pretrained(MODEL_ID, local_files_only=True)
            self._asr = pipeline("automatic-speech-recognition", model=model, tokenizer=proc.tokenizer,
                                 feature_extractor=proc.feature_extractor, device="cpu")
        return self._asr

    def lines(self, y: np.ndarray, stretches: list[tuple[float, float]]) -> list[Line]:
        """The words sung in each stretch of `y` (16 kHz, each 30 s at most), each timed, in
        lines. A word Whisper times past the end of its stretch is dropped."""
        with self._lock:
            asr = self._load()
            found: list[Line] = []
            for x, e in stretches:
                piece = y[int(x * WHISPER_SR):int(e * WHISPER_SR)]
                if len(piece) < WHISPER_SR * 0.8:
                    continue
                out = asr(piece, return_timestamps="word",
                          generate_kwargs={"language": "en", "task": "transcribe"})
                words = []
                for c in out.get("chunks") or []:
                    s0, s1 = c.get("timestamp") or (None, None)
                    start = x + (s0 or 0.0)
                    if start >= e:
                        continue
                    end = min(e, x + s1) if s1 is not None else min(e, start + 0.5)
                    words.append((start, max(start, end), c.get("text", "")))
                found.extend(lines_from_words(words))
            return found


def read_vocals(path) -> np.ndarray:
    """A vocals stem as mono 16 kHz samples."""
    import librosa
    import soundfile as sf
    y, sr = sf.read(path, dtype="float32")
    if y.ndim > 1:
        y = y.mean(axis=1)
    return librosa.resample(y, orig_sr=sr, target_sr=WHISPER_SR) if sr != WHISPER_SR else y


class Lyricist:
    """The background worker: lyrics for every track whose stems are kept, newest first, one
    at a time, while nothing is being processed. `busy()` says whether the pipeline is
    working on a new track; new tracks go first."""

    def __init__(self, store: Store, settings, transcriber=None, busy=lambda: False,
                 published=None) -> None:
        self.store = store
        self.settings = settings
        self.transcriber = transcriber or Transcriber()
        # How to get a song's published lyrics, for the check; None leaves Whisper's words.
        if published is None and getattr(settings, "lyrics_check", False):
            from trackprep.lyrics_check import published as from_lrclib
            published = from_lrclib
        self.published = published
        self.busy = busy
        self.doing: str | None = None
        self._skip: set[int] = set()
        self.off: str | None = None  # why it stopped, when the model cannot be loaded
        self._asked: dict[int, float] = {}  # when each unchecked track was last checked again

    def start(self, stop: threading.Event) -> threading.Thread:
        thread = threading.Thread(target=self.run_forever, args=(stop,),
                                  name="trackprep-lyrics", daemon=True)
        thread.start()
        return thread

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                worked = (not self.busy()) and self.step()
            except Exception:
                log.exception("the lyrics worker hit an unexpected error")
                worked = False
            stop.wait(PAUSE_SECONDS if worked else IDLE_SECONDS)

    def snapshot(self) -> dict:
        done, total = self.store.lyrics_counts(VERSION)
        return {"ready": done, "total": total, "doing": self.doing, "off": self.off}

    def _check(self, track: dict, lines: list[Line]):
        """(lines put right, {"source", "agreed"}) from the song's published lyrics, or None
        when there is nothing to check or the site was not reached (then the lines are kept
        as heard, unchecked, and checked again later: `_check_again`)."""
        if not lines or self.published is None:
            return None
        from trackprep.lyrics_check import best_of
        name = track["name"]
        found = self.published(name.artist, name.title)
        if found is None:
            return None
        got = best_of(lines, found) if found else None
        if got is None:
            return lines, {"source": "LRCLIB", "agreed": None}
        fixed, agreed = got
        return fixed, {"source": "LRCLIB", "agreed": agreed}

    def _check_again(self) -> bool:
        """Check one track whose lines were kept unchecked because the site was not
        reached, from the lines saved (no listening again). At most once an hour a track."""
        if self.published is None:
            return False
        now = time.monotonic()
        for track_id in self.store.unchecked_lyrics():
            if now - self._asked.get(track_id, -RECHECK_SECONDS) < RECHECK_SECONDS:
                continue
            self._asked[track_id] = now
            saved = self.store.get_lyrics(track_id)
            track = self.store.get_track(track_id)
            lines = [Line(a, b, text, tuple(tuple(w) for w in (words or ())))
                     for a, b, text, *rest in saved["lines"] for words in [rest[0] if rest else ()]]
            got = self._check(track, lines)
            if got is None:
                return False  # still not reached; the others would not be either
            self.store.save_lyrics(track_id, VERSION, [tuple(v) for v in saved["vocals"]], *got)
            return True
        return False

    def step(self) -> bool:
        """Lyrics for one track. False when every track that can have them has them."""
        if self.off:
            return False
        for track in self.store.recent_tracks(limit=-1):
            if track["id"] in self._skip or self.store.lyrics_version(track["id"]) >= VERSION:
                continue
            stem = stems_folder(self.settings, track["file_hash"]) / "vocals.ogg"
            if not stem.is_file():
                continue  # its stems are not kept yet; the stems job comes first
            self.doing = track["path"].name
            try:
                levels = vocal_bars(track["analysis"])
                if not levels:
                    continue  # stems not measured yet
                pieces = voiced_pieces(levels)
                y = read_vocals(stem)
                lines = clean_lines(self.transcriber.lines(y, pieces), levels) if pieces else []
                checked = self._check(track, lines)
                if checked is not None:
                    lines, checked = checked
                self.store.save_lyrics(track["id"], VERSION, pieces, lines, checked)
                log.info("%s: %d lines", track["path"].name, len(lines))
            except OSError as e:
                if "local" in str(e).lower() or "cache" in str(e).lower() or "not found" in str(e).lower():
                    self.off = f"The speech model is not in the local cache: {e}"
                    log.warning("lyrics are off: %s", self.off)
                    return False
                log.exception("%s: could not make its lyrics", track["path"].name)
                self._skip.add(track["id"])
            except Exception:
                log.exception("%s: could not make its lyrics", track["path"].name)
                self._skip.add(track["id"])
            finally:
                self.doing = None
            return True
        return self._check_again()
