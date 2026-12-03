from pathlib import Path

from trackprep.config import DEFAULT_MOOD_PROMPTS, Settings, load_settings


def test_ensure_folders_creates_the_four_folders(settings):
    settings.ensure_folders()
    assert {p.name for p in settings.root.iterdir()} == {
        "Inbox", "Set Bucket", "Originals", "Needs attention"}


def test_ensure_folders_is_idempotent(settings):
    settings.ensure_folders()
    settings.ensure_folders()
    assert settings.inbox.is_dir()


def test_folder_properties_live_under_root(tmp_path):
    s = Settings(root=tmp_path)
    assert s.inbox == tmp_path / "Inbox"
    assert s.set_bucket == tmp_path / "Set Bucket"
    assert s.originals == tmp_path / "Originals"
    assert s.needs_attention == tmp_path / "Needs attention"


def test_missing_file_gives_defaults(tmp_path):
    s = load_settings(tmp_path / "nope.toml")
    assert s.root == Path("~/Music/TrackPrep").expanduser()
    assert s.db_path == Path("~/.trackprep/trackprep.db").expanduser()
    assert s.lookup_enabled is True
    assert s.setbucket_mode == "folder"
    assert s.structure_package == "all-in-one-infer"
    assert s.mood_prompts == DEFAULT_MOOD_PROMPTS
    assert list(s.mood_prompts)[0] == "dirty"


def test_toml_values_override_defaults(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'root = "{tmp_path / "music"}"\n'
        "lookup_enabled = false\n"
        'setbucket_mode = "crate"\n'
        "[mood_prompts]\n"
        'chill = "very relaxed"\n'
    )
    s = load_settings(cfg)
    assert s.root == tmp_path / "music"
    assert s.lookup_enabled is False
    assert s.setbucket_mode == "crate"
    assert s.mood_prompts == {"chill": "very relaxed"}
    assert s.structure_package == "all-in-one-infer"


def test_toml_paths_expand_user(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('db_path = "~/x/t.db"\n')
    assert load_settings(cfg).db_path == Path("~/x/t.db").expanduser()


def test_acoustid_key_defaults_to_none(tmp_path):
    assert load_settings(tmp_path / "nope.toml").acoustid_key is None
    assert Settings().acoustid_key is None


def test_acoustid_key_read_from_toml(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('acoustid_key = "abc123"\n')
    assert load_settings(cfg).acoustid_key == "abc123"


def test_folders_lists_the_four_music_folders(tmp_path):
    s = Settings(root=tmp_path)
    assert s.folders == (s.inbox, s.set_bucket, s.originals, s.needs_attention)


def test_leveling_is_on_at_minus_14_by_default(tmp_path):
    s = load_settings(tmp_path / "nope.toml")
    assert s.level_audio is True
    assert s.target_lufs == -14.0


def test_leveling_settings_read_from_toml(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text("level_audio = false\ntarget_lufs = -12\n")
    s = load_settings(cfg)
    assert s.level_audio is False
    assert s.target_lufs == -12.0 and isinstance(s.target_lufs, float)


def test_the_intake_folder_can_be_renamed(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('inbox_name = "intake"\n')
    s = load_settings(cfg)
    s.root = tmp_path / "DJ Music"
    assert s.inbox == tmp_path / "DJ Music" / "intake"
    s.ensure_folders()
    assert {p.name for p in s.root.iterdir()} == {
        "intake", "Set Bucket", "Originals", "Needs attention"}
    assert s.folders[0] == s.inbox


def test_inbox_name_and_playlist_defaults(tmp_path):
    s = load_settings(tmp_path / "nope.toml")
    assert s.inbox_name == "Inbox"
    assert s.playlist is None


def test_playlist_read_from_toml(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('playlist = "https://music.youtube.com/playlist?list=PLabc"\n')
    assert load_settings(cfg).playlist == "https://music.youtube.com/playlist?list=PLabc"
