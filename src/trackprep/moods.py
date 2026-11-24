"""Mood tagging: a first guess from text prompts, then a small learned model per word."""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

import numpy as np
from sklearn.linear_model import LogisticRegression

from trackprep.analysis import load_audio

NEUTRAL_PROMPT = "music"
TEMPERATURE = 0.07
GUESS_THRESHOLD = 0.20
MAX_WORDS = 3
MIN_EXAMPLES = 10  # confirmed tracks with the word, and again without it, before it is learned
LEARNED_THRESHOLD = 0.5

CLAP_MODEL = "laion/larger_clap_music"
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
                groups: list[list[str]]) -> set[str]:
        """The track's words: at most MAX_WORDS, then at most one per scale group.

        `prompts` and `groups` are read from the caller's store at each call; the model keeps
        no copy of them.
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
        for word, p in _guess_scores(vec, embedder, guess_prompts).items():
            if p >= GUESS_THRESHOLD:
                candidates[word] = p

        order = vocabulary if vocabulary is not None else list(prompts)
        return _choose(candidates, order, groups)


def clap_windows(samples: np.ndarray, sr: int) -> list[np.ndarray]:
    """Three WINDOW_SECONDS windows centred at 25%, 50% and 75%, kept inside the track.

    A track shorter than one window is used whole, once.
    """
    size = int(round(WINDOW_SECONDS * sr))
    n = len(samples)
    if n <= size:
        return [samples]
    windows = []
    for centre in WINDOW_CENTRES:
        start = int(round(centre * n)) - size // 2
        start = min(max(start, 0), n - size)
        windows.append(samples[start:start + size])
    return windows


def _feature_array(out) -> np.ndarray:
    """Features from `get_audio_features` / `get_text_features` as a numpy array.

    transformers v4 returns the tensor itself; v5 returns an output object with the
    projected features in `.pooler_output`. Duck-typed so it works on both.
    """
    pooled = getattr(out, "pooler_output", None)
    tensor = pooled if pooled is not None else out
    return np.asarray(tensor.cpu().numpy())


class ClapEmbedder:
    """Audio and text embeddings from the CLAP music model. Needs the `models` extra.

    Loads the model from the local Hugging Face cache only; it never downloads.
    """

    def __init__(self, model_id: str = CLAP_MODEL) -> None:
        try:
            import torch
            from transformers import ClapModel, ClapProcessor
        except (ImportError, OSError) as e:  # OSError: a torch build whose native libraries fail
            raise RuntimeError(
                f"mood tagging needs torch and transformers ({e}); "
                "install the `models` extra: pip install 'trackprep[models]'"
            ) from e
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
        samples = load_audio(path, sr=CLAP_SR)
        windows = clap_windows(samples, CLAP_SR)
        inputs = self._processor.feature_extractor(
            windows, sampling_rate=CLAP_SR, return_tensors="pt")
        with self._torch.no_grad():
            feats = _feature_array(self._model.get_audio_features(**inputs))
        return _unit(np.mean([_unit(f) for f in feats], axis=0)).astype(np.float32)

    def text(self, prompt: str) -> np.ndarray:
        if prompt not in self._text_cache:
            inputs = self._processor.tokenizer([prompt], padding=True, return_tensors="pt")
            with self._torch.no_grad():
                feats = _feature_array(self._model.get_text_features(**inputs))
            self._text_cache[prompt] = _unit(feats[0]).astype(np.float32)
        return self._text_cache[prompt]
