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

# Starting scales: word -> (scale, rank). Among a track's words that share a scale, at most
# one is kept; on a tie the higher rank wins. These seed a new database only: after that the
# scale belongs to the word in the store, so it survives a rename.
DEFAULT_SCALES: dict[str, tuple[str, int]] = {"dirty": ("grit", 1), "filthy": ("grit", 2)}

# Cover colors for the starting words. Any other word gets a color from its text.
DEFAULT_MOOD_COLORS: dict[str, tuple[int, int, int]] = {
    "dirty": (0x8B, 0x5A, 0x2B),
    "filthy": (0x5C, 0x1A, 0x1A),
    "chill": (0x4A, 0x90, 0xA4),
    "cool down": (0x6C, 0x7A, 0x99),
    "exotic": (0xD9, 0x8E, 0x04),
    "erotic": (0xA8, 0x32, 0x5E),
    "fresh": (0x3D, 0xBE, 0x7A),
}


@dataclass
class Settings:
    root: Path = DEFAULT_ROOT
    inbox_name: str = "Inbox"  # the intake folder's name under `root`
    db_path: Path = DEFAULT_DB_PATH
    lookup_enabled: bool = True
    acoustid_key: str | None = None
    setbucket_mode: str = "folder"
    structure_package: str = "all-in-one-infer"
    level_audio: bool = True  # bring every track to `target_lufs`, losslessly
    target_lufs: float = -14.0
    playlist: str | None = None  # a YouTube Music playlist link or id to check the library against
    lyrics_check: bool = True  # check Whisper's words against LRCLIB's published lyrics (R111)
    mood_prompts: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_MOOD_PROMPTS))

    @property
    def inbox(self) -> Path:
        return self.root / self.inbox_name

    @property
    def set_bucket(self) -> Path:
        return self.root / "Set Bucket"

    @property
    def originals(self) -> Path:
        return self.root / "Originals"

    @property
    def needs_attention(self) -> Path:
        return self.root / "Needs attention"

    @property
    def folders(self) -> tuple[Path, Path, Path, Path]:
        """The four music folders: the intake folder, Set Bucket, Originals and Needs attention."""
        return (self.inbox, self.set_bucket, self.originals, self.needs_attention)

    def ensure_folders(self) -> None:
        for folder in self.folders:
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
    for key in ("lookup_enabled", "acoustid_key", "setbucket_mode", "structure_package",
                "level_audio", "inbox_name", "playlist", "lyrics_check"):
        if key in data:
            setattr(settings, key, data[key])
    if "target_lufs" in data:
        settings.target_lufs = float(data["target_lufs"])
    if "mood_prompts" in data:
        settings.mood_prompts = dict(data["mood_prompts"])
    return settings
