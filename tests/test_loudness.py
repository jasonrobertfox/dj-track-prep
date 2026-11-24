"""Measuring loudness with ffmpeg, choosing the steps, and leveling with a checked result."""
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from conftest import ENCODES
from trackprep import loudness as loudness_module
from trackprep.framegain import FrameGainError, apply_gain
from trackprep.loudness import PEAK_CEILING_DB, Loudness, level, measure, steps_for
from trackprep.models import Leveling

TARGET = -14.0


@pytest.fixture
def folders(tmp_path):
    """Stand-ins for the four music folders, none of which the test files are in."""
    return [tmp_path / "TP" / n for n in ("Inbox", "Set Bucket", "Originals", "Needs attention")]


def _leftovers(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.iterdir() if p != path)


# --- steps_for -------------------------------------------------------------------------

def test_steps_for():
    assert steps_for(Loudness(-8.0, -0.5), -14.0) == -4
    assert steps_for(Loudness(-14.4, -3.0), -14.0) == 0
    assert steps_for(Loudness(-20.0, -10.0), -14.0) == 4
    assert steps_for(Loudness(-20.0, -2.0), -14.0) == 0      # raising would clip: headroom is under one step
    assert steps_for(Loudness(-20.0, -4.2), -14.0) == 2      # capped by headroom
    assert steps_for(Loudness(-60.0, -40.0), 0.0) == 12      # upper bound, when headroom allows
    assert steps_for(Loudness(10.0, 0.0), -30.0) == -20      # lower bound


def test_steps_for_never_raises_a_track_already_over_the_ceiling():
    assert steps_for(Loudness(-20.0, 0.5), -14.0) == 0


# --- measure -------------------------------------------------------------------------------

def test_measure_reads_ffmpeg_loudness(make_tone):
    # A mono 1 kHz sine measures 3.01 dB below its peak in LUFS.
    m = measure(make_tone(-20.0, "t.mp3"))
    assert m is not None
    assert m.lufs == pytest.approx(-23.0, abs=1.5)
    assert m.true_peak_db == pytest.approx(-20.0, abs=0.5)


def test_measure_returns_none_for_silence_and_for_a_non_audio_file(make_mp3, tmp_path):
    assert measure(make_mp3(seconds=3, kind="silence")) is None
    text = tmp_path / "notes.mp3"
    text.write_text("not audio at all\n" * 50)
    assert measure(text) is None
    assert measure(tmp_path / "missing.mp3") is None


def test_measure_handles_a_name_ffmpeg_could_mistake_for_a_protocol(make_tone, tmp_path,
                                                                    monkeypatch):
    p = make_tone(-20.0, "x.mp3").rename(tmp_path / "http:odd -i name.mp3")
    monkeypatch.chdir(tmp_path)
    assert measure(Path(p.name)) is not None


# --- level ---------------------------------------------------------------------------------

def test_level_brings_a_loud_track_to_within_one_step_of_target(make_tone, folders):
    loud = make_tone(-6.0, "loud.mp3")
    quiet = make_tone(-26.0, "quiet.mp3")
    a = level(loud, TARGET, protected_folders=folders)
    b = level(quiet, TARGET, protected_folders=folders)
    assert a.applied and a.steps < 0 and a.note is None
    assert b.applied and b.steps > 0 and b.note is None
    after_loud, after_quiet = measure(loud), measure(quiet)
    assert after_loud.lufs == pytest.approx(TARGET, abs=1.5)
    assert abs(after_loud.lufs - after_quiet.lufs) < 1.5
    assert after_quiet.true_peak_db <= PEAK_CEILING_DB + 0.2


def test_level_raises_a_quiet_track_only_as_far_as_its_peak_allows(make_tone, folders):
    p = make_tone(-6.0, "bursts.mp3", kind="bursts")
    before = measure(p)
    assert before.lufs < TARGET - 6  # it would want more than four steps
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied
    assert result.steps == steps_for(before, TARGET) == 3  # (-1 - -6) / 1.5, rounded down
    after = measure(p)
    assert after.true_peak_db <= PEAK_CEILING_DB + 0.2
    assert after.lufs - before.lufs == pytest.approx(4.5, abs=0.6)


def test_level_records_what_it_measured_and_did(make_tone, folders):
    p = make_tone(-6.0, "loud.mp3")
    before = measure(p)
    result = level(p, TARGET, protected_folders=folders)
    assert result == Leveling(before.lufs, steps_for(before, TARGET), True, None)


def test_a_track_already_at_target_is_not_touched(make_tone, folders):
    p = make_tone(-11.0, "ok.mp3")  # about -14 LUFS
    data = p.read_bytes()
    result = level(p, TARGET, protected_folders=folders)
    assert result.steps == 0 and result.applied is False and result.note is None
    assert result.measured_lufs == pytest.approx(TARGET, abs=0.75)
    assert p.read_bytes() == data


def test_a_track_that_cannot_be_measured_is_not_touched(make_mp3, folders):
    p = make_mp3(seconds=3, kind="silence")
    data = p.read_bytes()
    assert level(p, TARGET, protected_folders=folders) == Leveling(
        None, 0, False, "Could not measure loudness")
    assert p.read_bytes() == data


def test_failed_check_restores_the_original_bytes(make_tone, folders, monkeypatch):
    p = make_tone(-6.0, "loud.mp3")
    data = p.read_bytes()
    monkeypatch.setattr(loudness_module, "apply_gain",
                        lambda path, steps: apply_gain(path, steps + 2))  # the wrong amount
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied is False and result.steps == 0
    assert result.measured_lufs is not None
    assert result.note and result.note.endswith(".") and "\n" not in result.note
    assert p.read_bytes() == data
    assert _leftovers(p) == []


def test_a_changed_length_of_audio_fails_the_check(make_tone, folders, monkeypatch):
    p = make_tone(-6.0, "loud.mp3")
    data = p.read_bytes()

    def apply_and_cut(path, steps):
        n = apply_gain(path, steps)
        path.write_bytes(path.read_bytes()[: len(data) // 2])  # half the audio gone
        return n

    monkeypatch.setattr(loudness_module, "apply_gain", apply_and_cut)
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied is False and result.note
    assert p.read_bytes() == data
    assert _leftovers(p) == []


@pytest.mark.parametrize("error", [FrameGainError("the frame at byte 9 cannot be read"),
                                   OSError("disk full")])
def test_apply_error_restores_the_original_bytes(make_tone, folders, monkeypatch, error):
    p = make_tone(-6.0, "loud.mp3")
    data = p.read_bytes()

    def half_written(path, steps):
        path.write_bytes(b"\x00" * 100)  # a write cut off part way
        raise error

    monkeypatch.setattr(loudness_module, "apply_gain", half_written)
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied is False and result.steps == 0 and result.note
    assert p.read_bytes() == data
    assert _leftovers(p) == []


def test_an_interrupt_during_apply_still_restores_the_original_bytes(make_tone, folders,
                                                                     monkeypatch):
    p = make_tone(-6.0, "loud.mp3")
    data = p.read_bytes()

    def interrupted(path, steps):
        path.write_bytes(b"\x00" * 100)
        raise KeyboardInterrupt

    monkeypatch.setattr(loudness_module, "apply_gain", interrupted)
    with pytest.raises(KeyboardInterrupt):
        level(p, TARGET, protected_folders=folders)
    assert p.read_bytes() == data
    assert _leftovers(p) == []


def test_no_backup_copy_is_left_behind(make_tone, folders):
    p = make_tone(-6.0, "loud.mp3")
    assert level(p, TARGET, protected_folders=folders).applied
    assert _leftovers(p) == []


def test_level_refuses_a_file_in_any_music_folder(make_tone, settings):
    src = make_tone(-6.0, "loud.mp3")
    settings.ensure_folders()
    for folder in settings.folders:
        for inside in (folder / "loud.mp3", folder / "sub" / "loud.mp3"):
            inside.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, inside)
            data = inside.read_bytes()
            with pytest.raises(ValueError):
                level(inside, TARGET, protected_folders=settings.folders)
            assert inside.read_bytes() == data


def test_level_refuses_a_music_folder_spelled_in_another_case(make_tone, settings):
    # Windows drives under WSL ignore case, so `inbox` is the same folder as `Inbox`.
    settings.ensure_folders()
    p = settings.root / "inbox" / "loud.mp3"
    if not p.parent.exists():
        p.parent.mkdir()
    shutil.copyfile(make_tone(-6.0, "loud.mp3"), p)
    with pytest.raises(ValueError):
        level(p, TARGET, protected_folders=settings.folders)


def _add_serato_autotags(path: Path) -> None:
    """The frame Serato writes once it has analyzed a track: bpm, auto gain, gain."""
    from mutagen.id3 import GEOB, ID3, ID3NoHeaderError

    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    tags.add(GEOB(encoding=0, mime="application/octet-stream", desc="Serato Autotags",
                  data=b"\x01\x01" + b"120.00\x00" + b"-3.257\x00" + b"0.000\x00"))
    tags.save(path, v2_version=4)


def test_a_track_serato_has_analyzed_is_left_at_its_own_level(make_tone, folders):
    p = make_tone(-6.0, "loud.mp3")
    _add_serato_autotags(p)
    data = p.read_bytes()
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied is False and result.steps == 0
    assert result.measured_lufs == pytest.approx(-9.0, abs=1.0)
    assert result.note == "Already analyzed by Serato, so its level was left alone"
    assert p.read_bytes() == data
    assert _leftovers(p) == []


# --- the decoded-audio checks -----------------------------------------------------------

def _gain_left_unshifted_in(fraction: float):
    """An apply_gain that shifts the file, then puts back the original bytes of a stretch
    of frames in the middle, `fraction` of the file long: their gain is left unshifted."""
    from trackprep.framegain import _frames

    def apply(path, steps):
        original = path.read_bytes()
        frames = _frames(original)
        n = apply_gain(path, steps)
        first = int(len(frames) * (0.5 - fraction / 2))
        last = first + int(len(frames) * fraction)
        a, b = frames[first].offset, frames[last].offset
        data = bytearray(path.read_bytes())
        data[a:b] = original[a:b]
        path.write_bytes(bytes(data))
        return n

    return apply


def test_a_stretch_left_unshifted_is_rejected_and_restored(make_tone, folders, monkeypatch):
    p = make_tone(-6.0, "loud.mp3", seconds=20)
    data = p.read_bytes()
    monkeypatch.setattr(loudness_module, "apply_gain", _gain_left_unshifted_in(0.10))
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied is False and result.steps == 0 and result.note
    assert p.read_bytes() == data
    assert _leftovers(p) == []


def test_a_stretch_too_short_to_move_the_loudness_is_still_caught(make_tone, folders,
                                                                  monkeypatch):
    # 5 percent unshifted moves the whole track's loudness by under the 0.6 dB tolerance;
    # the block-by-block comparison is what catches it.
    p = make_tone(-6.0, "loud.mp3", seconds=20)
    data = p.read_bytes()
    monkeypatch.setattr(loudness_module, "apply_gain", _gain_left_unshifted_in(0.05))
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied is False and "parts of the adjusted audio" in result.note
    assert p.read_bytes() == data


def test_a_decode_that_hangs_is_stopped_and_counts_as_failed(make_tone, monkeypatch):
    p = make_tone(-6.0, "x.mp3")
    real_popen = subprocess.Popen

    def hanging(args, **kwargs):  # an ffmpeg that never finishes
        return real_popen([sys.executable, "-c", "import time; time.sleep(20)"], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", hanging)
    monkeypatch.setattr(loudness_module, "MEASURE_TIMEOUT_SECONDS", 0.5)
    started = time.monotonic()
    assert loudness_module._decode(p) is None
    assert time.monotonic() - started < 10


def _block_peaks(path: Path) -> np.ndarray:
    """Each one-second block's peak per channel, decoded to float by ffmpeg directly."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-c:a", "mp3float", "-i", str(path),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    samples = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
    whole = len(samples) // 44100 * 44100
    return np.abs(samples[:whole]).reshape(-1, 44100, 2).max(axis=1)


def test_a_correct_leveling_of_a_clipped_master_passes_the_checks(make_clipped, folders):
    p = make_clipped("clipped.mp3")
    assert (_block_peaks(p) > 1.0).all()  # over full scale in every block and channel
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied, result.note
    assert result.steps < 0


def test_a_stretch_left_unshifted_in_a_clipped_master_is_rejected(make_clipped, folders,
                                                                   monkeypatch):
    # Every block of a clipped master decodes past full scale, so the block check must
    # compare those blocks too; 3 percent unshifted is inside the loudness tolerance.
    p = make_clipped("clipped.mp3")
    data = p.read_bytes()
    monkeypatch.setattr(loudness_module, "apply_gain", _gain_left_unshifted_in(0.03))
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied is False and "parts of the adjusted audio" in result.note
    assert p.read_bytes() == data
    assert _leftovers(p) == []


def test_frames_corrupted_in_the_middle_are_rejected_and_restored(make_tone, folders,
                                                                  monkeypatch):
    from trackprep.framegain import _frames

    p = make_tone(-6.0, "loud.mp3", seconds=20)
    data = p.read_bytes()

    def apply_then_damage(path, steps):
        n = apply_gain(path, steps)
        d = bytearray(path.read_bytes())
        frames = _frames(bytes(d))
        for f in frames[len(frames) // 2:len(frames) // 2 + 3]:
            start = f.side_info + f.side_len + 20  # inside the main data
            d[start:start + 150] = b"\xff" * 150
        path.write_bytes(bytes(d))
        return n

    monkeypatch.setattr(loudness_module, "apply_gain", apply_then_damage)
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied is False and result.note
    assert p.read_bytes() == data
    assert _leftovers(p) == []


def test_a_track_with_junk_mid_stream_is_left_at_its_own_level(make_tone, folders):
    # The frame before the junk could not be shifted. In a long track that one frame is
    # inside the block check's allowance, so framegain itself has to refuse the file.
    from trackprep.framegain import _frames

    p = make_tone(-6.0, "junk.mp3", seconds=60)
    d0 = p.read_bytes()
    frames = _frames(d0)
    cut = frames[len(frames) // 2].offset
    p.write_bytes(d0[:cut] + b"junk in the middle " * 4 + d0[cut:])
    data = p.read_bytes()

    result = level(p, TARGET, protected_folders=folders)

    assert result.applied is False and result.steps == 0
    assert "could not be adjusted" in result.note
    assert p.read_bytes() == data
    assert _leftovers(p) == []


@pytest.mark.parametrize("encode", list(ENCODES))
def test_a_correct_leveling_of_every_variant_passes_the_checks(make_encoded, folders, encode):
    p = make_encoded(encode)
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied, result.note
    assert result.steps > 0


def test_a_track_with_a_long_silent_passage_passes_the_checks(make_tone, folders):
    p = make_tone(-6.0, "gap.mp3", kind="gap", seconds=20)
    result = level(p, TARGET, protected_folders=folders)
    assert result.applied, result.note
