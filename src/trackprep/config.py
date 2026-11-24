"""Paths, vocabulary defaults and settings loaded from ~/.trackprep/config.toml."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("~/.trackprep/config.toml").expanduser()
DEFAULT_ROOT = Path("~/Music/TrackPrep").expanduser()
DEFAULT_DB_PATH = Path("~/.trackprep/trackprep.db").expanduser()

DEFAULT_MOOD_PROMPTS: dict[str, str] = {
    "dirty": "gritty, distorted, bass-heavy dance music",
    "filthy": "extremely heavy, aggressive, distorted bass music",
    "chill": "relaxed, mellow, laid-back music",
    "cool down": "calm, slow music for winding down after a peak",
    "exotic": "music with unfamiliar scales and instruments from far away",
    "erotic": "sensual, sultry, slow-burning music",
    "fresh": "clean, bright, crisp, exciting music",
}

# The seven starting mood words, in display order.
DEFAULT_VOCABULARY: list[str] = list(DEFAULT_MOOD_PROMPTS)


@dataclass
class Settings:
    root: Path = DEFAULT_ROOT
    db_path: Path = DEFAULT_DB_PATH
    lookup_enabled: bool = True
    acoustid_key: str | None = None
    setbucket_mode: str = "folder"
    structure_package: str = "all-in-one-infer"
    mood_prompts: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_MOOD_PROMPTS))

    @property
    def inbox(self) -> Path:
        return self.root / "Inbox"

    @property
    def set_bucket(self) -> Path:
        return self.root / "Set Bucket"

    @property
    def originals(self) -> Path:
        return self.root / "Originals"

    @property
    def needs_attention(self) -> Path:
        return self.root / "Needs attention"

    def ensure_folders(self) -> None:
        for folder in (self.inbox, self.set_bucket, self.originals, self.needs_attention):
            folder.mkdir(parents=True, exist_ok=True)


def load_settings(path: Path | None = None) -> Settings:
    """Read settings from a TOML file; missing file or missing keys fall back to defaults."""
    path = DEFAULT_CONFIG_PATH if path is None else path
    if not path.exists():
        return Settings()
    with path.open("rb") as f:
        data = tomllib.load(f)
    settings = Settings()
    for key in ("root", "db_path"):
        if key in data:
            setattr(settings, key, Path(data[key]).expanduser())
    for key in ("lookup_enabled", "acoustid_key", "setbucket_mode", "structure_package"):
        if key in data:
            setattr(settings, key, data[key])
    if "mood_prompts" in data:
        settings.mood_prompts = dict(data["mood_prompts"])
    return settings
