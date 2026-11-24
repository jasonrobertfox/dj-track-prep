import numpy as np

from trackprep.energy import energy_curve, energy_score, rms_dbfs

SR = 44100


def sine(db: float, seconds: float = 5.0, freq: float = 440.0, sr: int = SR) -> np.ndarray:
    """A steady sine whose RMS level is `db` dBFS."""
    t = np.arange(int(seconds * sr)) / sr
    peak = np.sqrt(2) * 10 ** (db / 20)
    return (peak * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def noise_bursts(rate_hz: float, db: float, seconds: float = 5.0, sr: int = SR) -> np.ndarray:
    """White noise switched on for the first half of every 1/rate_hz period.

    `db` is the RMS level of the noise while it sounds; the whole signal is 3 dB lower.
    """
    t = np.arange(int(seconds * sr)) / sr
    gate = (np.mod(t * rate_hz, 1.0) < 0.5).astype(np.float32)
    noise = np.random.default_rng(1).standard_normal(t.size).astype(np.float32)
    return noise * gate * np.float32(10 ** (db / 20))


def test_rms_dbfs_of_a_known_level():
    assert abs(rms_dbfs(sine(db=-20)) - -20.0) < 0.05


def test_rms_dbfs_of_silence_is_minus_120():
    assert rms_dbfs(np.zeros(SR, dtype=np.float32)) == -120.0
    assert rms_dbfs(np.zeros(0, dtype=np.float32)) == -120.0


def test_quiet_sine_scores_one():
    assert energy_score(sine(db=-30), SR) == 1


def test_silence_scores_one():
    assert energy_score(np.zeros(SR * 2, dtype=np.float32), SR) == 1


def test_loud_fast_clicks_score_nine_or_more():
    assert energy_score(noise_bursts(rate_hz=8, db=-6), SR) >= 9


def test_score_rises_with_loudness():
    scores = [energy_score(noise_bursts(rate_hz=4, db=db), SR) for db in (-24, -16, -8)]
    assert scores == sorted(scores)
    assert scores[0] < scores[-1]


def test_score_is_always_between_one_and_ten():
    loud = np.clip(np.random.default_rng(2).standard_normal(SR * 3) * 4, -1, 1).astype(np.float32)
    assert 1 <= energy_score(loud, SR) <= 10


def test_energy_curve_has_a_block_every_eighth_downbeat():
    # 120 bpm: a downbeat every 2 s, so a block every 16 s. Second half is 6 dB louder.
    sr = 8000
    samples = np.concatenate([sine(-20, 32, sr=sr), sine(-14, 32, sr=sr)])
    downbeats = [i * 2.0 for i in range(32)]
    curve = energy_curve(samples, sr, downbeats)
    assert [start for start, _ in curve] == [0.0, 16.0, 32.0, 48.0]
    dbs = [db for _, db in curve]
    assert np.allclose(dbs, [-20, -20, -14, -14], atol=0.1)


def test_energy_curve_last_block_runs_to_the_end_of_the_track():
    sr = 8000
    samples = np.concatenate([sine(-20, 20, sr=sr), sine(-10, 20, sr=sr)])
    # Downbeats stop at 18 s, but the block from 16 s takes in everything after it.
    curve = energy_curve(samples, sr, [i * 2.0 for i in range(10)])
    assert [start for start, _ in curve] == [0.0, 16.0]
    assert curve[1][1] > -20 + 3


def test_energy_curve_respects_bars_per_block():
    sr = 8000
    curve = energy_curve(sine(-20, 32, sr=sr), sr, [i * 2.0 for i in range(16)], bars_per_block=4)
    assert [start for start, _ in curve] == [0.0, 8.0, 16.0, 24.0]


def test_energy_curve_without_downbeats_is_empty():
    assert energy_curve(sine(-20, 4), SR, []) == []


def test_energy_curve_of_silence_is_minus_120():
    sr = 8000
    curve = energy_curve(np.zeros(sr * 32, dtype=np.float32), sr, [i * 2.0 for i in range(16)])
    assert curve == [(0.0, -120.0), (16.0, -120.0)]
