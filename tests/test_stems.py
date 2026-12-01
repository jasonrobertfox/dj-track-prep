"""The four stems the section model separates a track into, kept as levels bar by bar."""
import numpy as np
import soundfile as sf

from trackprep import cli
from trackprep.structure import STEM_NAMES, AllInOneStructure, _read_stems

SR = 44100


def write_stems(folder, seconds=8.0, loud=None):
    """Four stem files as the section model lays them out. `loud` maps a stem name to the
    (start, end) seconds it plays in; the rest of the time it is silent."""
    loud = loud or {}
    target = folder / "htdemucs" / "input"
    target.mkdir(parents=True)
    t = np.arange(int(seconds * SR)) / SR
    for name in STEM_NAMES:
        start, end = loud.get(name, (0.0, 0.0))
        on = ((t >= start) & (t < end)).astype(np.float32)
        stereo = np.stack([0.5 * np.sin(2 * np.pi * 220 * t) * on] * 2, axis=1).astype(np.float32)
        sf.write(target / f"{name}.wav", stereo, SR)
    return folder


def test_stems_are_read_as_power_every_hundredth_of_a_second(tmp_path):
    stems = _read_stems(write_stems(tmp_path, loud={"drums": (4.0, 8.0)}))
    assert set(stems) == set(STEM_NAMES)
    assert all(len(power) == 800 for power in stems.values())
    assert stems["drums"][:390].max() < 1e-9 and stems["drums"][410:].min() > 0.05
    assert stems["vocals"].max() < 1e-9


def test_missing_or_broken_stems_are_not_an_error(tmp_path):
    assert _read_stems(tmp_path) is None
    (tmp_path / "htdemucs" / "input").mkdir(parents=True)
    (tmp_path / "htdemucs" / "input" / "drums.wav").write_bytes(b"not audio")
    assert _read_stems(tmp_path) is None


def test_levels_per_bar_and_per_beat_for_the_track_last_run(tmp_path):
    model = AllInOneStructure()
    model._stems = _read_stems(write_stems(tmp_path, loud={"drums": (4.0, 8.0), "vocals": (0.0, 2.0)}))
    beats = [i * 0.5 for i in range(16)]
    bar_stems, beat_drums = model.stem_levels(beats, [0.0, 2.0, 4.0, 6.0])
    assert [bar[0] for bar in bar_stems] == [0.0, 2.0, 4.0, 6.0]
    drums, vocals = [bar[1] for bar in bar_stems], [bar[3] for bar in bar_stems]
    assert drums[0] < -100 and drums[1] < -100 and drums[2] > -15 and drums[3] > -15
    assert vocals[0] > -15 and vocals[1] < -100
    assert len(beat_drums) == 16 and beat_drums[7] < -100 and beat_drums[8] > -15
    assert model.stem_levels(beats, [0.0, 2.0]) == (None, None)  # they were let go of


def test_the_stems_command_fills_in_a_track_that_has_none(settings, store, processed_track,
                                                        monkeypatch, tmp_path):
    track_id, path = processed_track
    assert store.get_track(track_id)["analysis"].bar_stems is None

    class Model:
        def run(self, path):
            self.ran = path

        def stem_levels(self, beats, downbeats):
            return [(d, -10.0, -12.0, -30.0, -20.0) for d in downbeats], [-9.0] * len(beats)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(cli, "get_structure_model", lambda settings: Model())
    assert cli.main(["stems"]) == 0
    a = store.get_track(track_id)["analysis"]
    assert len(a.bar_stems) == len(a.downbeats) and a.bar_stems[0][1:] == (-10.0, -12.0, -30.0, -20.0)
    assert a.beat_drums == [-9.0] * len(a.beats)
    assert cli.main(["stems"]) == 0  # nothing left to do
