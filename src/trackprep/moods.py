"""Mood tagging: a first guess from text prompts, then a small learned model per word."""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

import librosa
import numpy as np
import soundfile as sf
from sklearn.linear_model import LogisticRegression


NEUTRAL_PROMPT = "music"
TEMPERATURE = 0.07
GUESS_THRESHOLD = 0.20
MAX_WORDS = 3
MIN_EXAMPLES = 10  # confirmed tracks with the word, and again without it, before it is learned
LEARNED_THRESHOLD = 0.5

# Not "laion/larger_clap_music": as published, that checkpoint's weights are untrained (every
# normalisation weight is exactly 1.0), so every prompt and every track score the same.
CLAP_MODEL = "laion/larger_clap_general"

# Guessing against the library: a word fits a track when the track sits closer to the word's
# prompt than the library's tracks usually do. This takes out each prompt's own bias (one
# prompt can sit close to all dance music) which a fixed threshold cannot.
MIN_BASELINE_TRACKS = 20  # fewer embeddings than this and the fixed-threshold guess is used
STRONG_Z = 0.8  # standard deviations above the library's mean for a word to be guessed
WEAK_Z = 0.3  # when no word is that strong, the single best word is still guessed above this
MAX_GUESSED = 2

Baseline = dict[str, tuple[float, float]]  # word -> (mean, std) of similarity across the library
CLAP_SR = 48000
WINDOW_SECONDS = 10.0
WINDOW_CENTRES = (0.25, 0.50, 0.75)


class Embedder(Protocol):
    def audio(self, path: Path) -> np.ndarray: ...  # L2-normalized
    def text(self, prompt: str) -> np.ndarray: ...  # L2-normalized


def _unit(vec: np.ndarray) -> np.ndarray:
    vec = np.asarray(vec, dtype=np.float64).ravel()
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec


def _guess_scores(vec: np.ndarray, embedder: Embedder, prompts: dict[str, str]) -> dict[str, float]:
    """Softmax probability of each prompted word against the others and the neutral prompt."""
    if not prompts:
        return {}
    words = list(prompts)
    audio = _unit(vec)
    sims = np.array([audio @ _unit(embedder.text(prompts[w])) for w in words]
                    + [audio @ _unit(embedder.text(NEUTRAL_PROMPT))])
    logits = sims / TEMPERATURE
    exp = np.exp(logits - logits.max())
    probs = exp / exp.sum()
    return {w: float(p) for w, p in zip(words, probs)}


def baseline_from(vectors: list[np.ndarray], embedder: Embedder,
                  prompts: dict[str, str]) -> Baseline | None:
    """How close the library's tracks usually sit to each word's prompt, or None when there
    are too few tracks to say."""
    if len(vectors) < MIN_BASELINE_TRACKS or not prompts:
        return None
    audio = np.stack([_unit(v) for v in vectors])
    baseline: Baseline = {}
    for word, prompt in prompts.items():
        sims = audio @ _unit(embedder.text(prompt))
        baseline[word] = (float(sims.mean()), float(sims.std()))
    return baseline


def _relative_scores(vec: np.ndarray, embedder: Embedder, prompts: dict[str, str],
                     baseline: Baseline) -> dict[str, float]:
    """Each word's similarity to the audio in standard deviations above the library's mean.
    A word the baseline does not know, or one every track scores the same on, is left out."""
    audio = _unit(vec)
    scores = {}
    for word, prompt in prompts.items():
        mean, std = baseline.get(word, (0.0, 0.0))
        if std > 1e-6:
            scores[word] = float((audio @ _unit(embedder.text(prompt)) - mean) / std)
    return scores


def _relative_candidates(scores: dict[str, float]) -> dict[str, float]:
    """The words that stand out for this track: up to MAX_GUESSED strong ones, or failing
    that the single best one if it is at least a little above the library's usual."""
    ranked = sorted(scores.items(), key=lambda item: -item[1])
    strong = dict(ranked[:MAX_GUESSED])
    strong = {w: z for w, z in strong.items() if z >= STRONG_Z}
    if strong:
        return strong
    if ranked and ranked[0][1] >= WEAK_Z:
        return dict(ranked[:1])
    return {}


def _choose(candidates: dict[str, float], order: list[str],
            groups: list[list[str]]) -> set[str]:
    """The MAX_WORDS highest-scoring candidates, then the scale rule. Ties go to `order`."""
    rank = {w: i for i, w in enumerate(order)}
    top = sorted(candidates, key=lambda w: (-candidates[w], rank.get(w, len(rank))))[:MAX_WORDS]
    return apply_scale_rule(set(top), candidates, groups)


def apply_scale_rule(words: set[str], scores: dict[str, float],
                     groups: list[list[str]]) -> set[str]:
    """Among the words that share a scale, at most one is kept.

    `groups` holds one list per scale, lowest rank first. Within each group the word with the
    highest score is kept; a tie keeps the higher rank (later in the list).
    """
    words = set(words)
    for group in groups:
        present = [(scores.get(w, 0.0), rank, w) for rank, w in enumerate(group) if w in words]
        if len(present) > 1:
            keep = max(present)[2]
            words -= {w for _, _, w in present if w != keep}
    return words


def first_guess(vec: np.ndarray, embedder: Embedder, prompts: dict[str, str],
                groups: list[list[str]]) -> set[str]:
    """Words whose prompt sits closest to the audio, before any confirmed examples exist."""
    scores = _guess_scores(vec, embedder, prompts)
    candidates = {w: p for w, p in scores.items() if p >= GUESS_THRESHOLD}
    return _choose(candidates, list(prompts), groups)


class MoodModel:
    """First guess for every word, replaced per word by a classifier once it has enough examples.

    `fit` may run on one thread while `predict` runs on another: the new state is built in
    full and then swapped in with one assignment, and readers take one snapshot of it.
    """

    def __init__(self) -> None:
        # (vocabulary, per-word classifiers). Vocabulary None until fit: every prompt is guessed.
        self._state: tuple[list[str] | None, dict[str, LogisticRegression]] = (None, {})

    def fit(self, examples: list[tuple[np.ndarray, set[str]]], vocabulary: list[str]) -> None:
        vocabulary = list(vocabulary)
        models: dict[str, LogisticRegression] = {}
        if examples:
            X = np.stack([_unit(vec) for vec, _ in examples])
            for word in vocabulary:
                y = np.array([word in words for _, words in examples], dtype=int)
                n_with = int(y.sum())
                if n_with < MIN_EXAMPLES or len(y) - n_with < MIN_EXAMPLES:
                    continue
                model = LogisticRegression(class_weight="balanced", max_iter=1000)
                model.fit(X, y)
                models[word] = model
        self._state = (vocabulary, models)

    def learned_words(self) -> set[str]:
        return set(self._state[1])

    def predict(self, vec: np.ndarray, embedder: Embedder, prompts: dict[str, str],
                groups: list[list[str]], baseline: Baseline | None = None) -> set[str]:
        """The track's words: at most MAX_WORDS, then at most one per scale group.

        `prompts` and `groups` are read from the caller's store at each call; the model keeps
        no copy of them. With a `baseline` (see `baseline_from`), words not yet learned are
        guessed relative to the library instead of against a fixed threshold.
        """
        vocabulary, models = self._state
        audio = _unit(vec).reshape(1, -1)
        candidates: dict[str, float] = {}
        for word, model in models.items():
            p = float(model.predict_proba(audio)[0, 1])
            if p >= LEARNED_THRESHOLD:
                candidates[word] = p

        allowed = prompts.keys() if vocabulary is None else set(vocabulary)
        guess_prompts = {w: t for w, t in prompts.items()
                         if w in allowed and w not in models}
        if baseline is not None:
            relative = _relative_candidates(
                _relative_scores(vec, embedder, guess_prompts, baseline))
            # Learned words keep their probabilities (0.5 to 1); a guessed word ranks below
            # them, in the order of how far it stands out.
            top = max(relative.values(), default=1.0)
            for word, z in relative.items():
                candidates[word] = 0.49 * z / top if top > 0 else 0.0
        else:
            for word, p in _guess_scores(vec, embedder, guess_prompts).items():
                if p >= GUESS_THRESHOLD:
                    candidates[word] = p

        order = vocabulary if vocabulary is not None else list(prompts)
        return _choose(candidates, order, groups)


def _window_spans(n: int, size: int) -> list[tuple[int, int]]:
    """(start, stop) of three `size` windows centred at 25%, 50% and 75% of `n` samples,
    kept inside the track; the whole track once when it is no longer than one window."""
    if n <= size:
        return [(0, n)]
    spans = []
    for centre in WINDOW_CENTRES:
        start = int(round(centre * n)) - size // 2
        start = min(max(start, 0), n - size)
        spans.append((start, start + size))
    return spans


def clap_windows(samples: np.ndarray, sr: int) -> list[np.ndarray]:
    """Three WINDOW_SECONDS windows centred at 25%, 50% and 75%, kept inside the track.

    A track shorter than one window is used whole, once.
    """
    size = int(round(WINDOW_SECONDS * sr))
    return [samples[start:stop] for start, stop in _window_spans(len(samples), size)]


def read_clap_windows(path: Path, sr: int = CLAP_SR) -> list[np.ndarray]:
    """The same windows as `clap_windows`, read straight from the file as mono float32 at
    `sr`: only the three windows are decoded (at most 30 seconds), never the whole track,
    so a long mix costs no more than a short one."""
    info = sf.info(str(path))
    size = int(round(WINDOW_SECONDS * info.samplerate))
    windows = []
    for start, stop in _window_spans(info.frames, size):
        data, file_sr = sf.read(str(path), start=start, stop=stop, dtype="float32",
                                always_2d=True)
        mono = data.mean(axis=1)
        if file_sr != sr:
            length = int(round(len(mono) * sr / file_sr))  # resample may round up by one
            mono = librosa.util.fix_length(
                librosa.resample(mono, orig_sr=file_sr, target_sr=sr), size=length)
        windows.append(np.ascontiguousarray(mono, dtype=np.float32))
    return windows


def _feature_array(out) -> np.ndarray:
    """Features from `get_audio_features` / `get_text_features` as a numpy array.

    transformers v4 returns the tensor itself; v5 returns an output object with the
    projected features in `.pooler_output`. Duck-typed so it works on both.
    """
    pooled = getattr(out, "pooler_output", None)
    tensor = pooled if pooled is not None else out
    return np.asarray(tensor.cpu().numpy())


class ModelsUnavailable(RuntimeError):
    """torch or transformers would not load. The message names the real cause in one line."""

    def __init__(self, error: Exception) -> None:
        self.cause = f"{type(error).__name__}: {' '.join(str(error).split())}"
        super().__init__(f"Mood tagging cannot start: torch or transformers did not load "
                         f"({self.cause}). Run scripts/install_wsl.sh again.")


class ClapEmbedder:
    """Audio and text embeddings from the CLAP music model. Needs the `models` extra.

    Loads the model from the local Hugging Face cache only; it never downloads.
    """

    def __init__(self, model_id: str = CLAP_MODEL) -> None:
        try:
            import torch
            from transformers import ClapModel, ClapProcessor
        except Exception as e:  # not installed, or a broken torch, numpy or transformers
            raise ModelsUnavailable(e) from e
        try:
            self._model = ClapModel.from_pretrained(model_id, local_files_only=True).eval()
            self._processor = ClapProcessor.from_pretrained(model_id, local_files_only=True)
        except OSError as e:
            raise RuntimeError(
                f"CLAP model {model_id!r} is not in the local Hugging Face cache ({e})"
            ) from e
        self._torch = torch
        self._text_cache: dict[str, np.ndarray] = {}

    def audio(self, path: Path) -> np.ndarray:
        windows = read_clap_windows(path, CLAP_SR)
        inputs = self._processor.feature_extractor(
            windows, sampling_rate=CLAP_SR, return_tensors="pt")
        with self._torch.no_grad():
            feats = _feature_array(self._model.get_audio_features(**inputs))
        return _unit(np.mean([_unit(f) for f in feats], axis=0)).astype(np.float32)

    def clips(self, clips: list[np.ndarray], batch: int = 8) -> np.ndarray:
        """One L2-normalized embedding per clip of mono audio at CLAP_SR (each at most
        WINDOW_SECONDS long). What `agreement` compares before and after a cue."""
        rows = []
        for i in range(0, len(clips), batch):
            inputs = self._processor.feature_extractor(
                list(clips[i:i + batch]), sampling_rate=CLAP_SR, return_tensors="pt")
            with self._torch.no_grad():
                feats = _feature_array(self._model.get_audio_features(**inputs))
            rows += [_unit(f).astype(np.float32) for f in feats]
        return np.array(rows)

    def text(self, prompt: str) -> np.ndarray:
        if prompt not in self._text_cache:
            inputs = self._processor.tokenizer([prompt], padding=True, return_tensors="pt")
            with self._torch.no_grad():
                feats = _feature_array(self._model.get_text_features(**inputs))
            self._text_cache[prompt] = _unit(feats[0]).astype(np.float32)
        return self._text_cache[prompt]
