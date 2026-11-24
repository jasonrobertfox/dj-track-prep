"""The laptop checklist's helper scripts in scripts/check/."""
import importlib.util
import sys
from pathlib import Path

import pytest
from mutagen.mp3 import MP3

from trackprep.models import Cue
from trackprep.serato import has_cues, read_cues, write_cues

CHECK_DIR = Path(__file__).resolve().parents[1] / "scripts" / "check"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"check_{name}", CHECK_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


write_test_cues = _load("write_test_cues")
read_cues_script = _load("read_cues")
dump_frames = _load("dump_serato_frames")


@pytest.fixture
def long_mp3(make_mp3):
    return make_mp3(seconds=240, name="Known Track.mp3")


@pytest.fixture
def not_an_mp3(tmp_path):
    path = tmp_path / "notes.mp3"
    path.write_bytes(b"this is not audio at all " * 100)
    return path


# -- write_test_cues -----------------------------------------------------------------------

def test_write_test_cues_writes_eight_named_cues_into_a_copy(long_mp3, tmp_path, capsys):
    out_dir = tmp_path / "Cue Test"
    assert write_test_cues.main([str(long_mp3), str(out_dir)]) == 0

    copy = out_dir / long_mp3.name
    cues = read_cues(copy)
    assert [c.pad for c in cues] == list(range(1, 9))
    assert [c.name for c in cues] == [f"C{n}" for n in range(1, 9)]
    expected = [5, 30, 60, 90, 120, 150, 180, MP3(str(copy)).info.length - 10]
    assert [c.seconds for c in cues] == pytest.approx(expected, abs=0.001)
    assert not has_cues(long_mp3), "the original must not be touched"
    assert str(copy) in capsys.readouterr().out


def test_write_test_cues_creates_the_output_folder(long_mp3, tmp_path):
    out_dir = tmp_path / "a" / "b"
    assert write_test_cues.main([str(long_mp3), str(out_dir)]) == 0
    assert (out_dir / long_mp3.name).is_file()


def test_write_test_cues_refuses_a_copy_that_already_has_cues(long_mp3, tmp_path, capsys):
    out_dir = tmp_path / "Cue Test"
    assert write_test_cues.main([str(long_mp3), str(out_dir)]) == 0
    before = read_cues(out_dir / long_mp3.name)
    capsys.readouterr()

    assert write_test_cues.main([str(long_mp3), str(out_dir)]) == 1
    out = capsys.readouterr().out
    assert "already has cues" in out
    assert "Traceback" not in out
    assert read_cues(out_dir / long_mp3.name) == before


def test_write_test_cues_refuses_a_track_whose_own_cues_would_be_copied(long_mp3, tmp_path, capsys):
    write_cues(long_mp3, [Cue(1, 1.0, "mine", "#CC0000")])
    out_dir = tmp_path / "Cue Test"
    assert write_test_cues.main([str(long_mp3), str(out_dir)]) == 1
    assert "already has cues" in capsys.readouterr().out
    assert not (out_dir / long_mp3.name).exists(), "a copy it made only to refuse is removed"


def test_write_test_cues_refuses_a_short_track(make_mp3, tmp_path, capsys):
    short = make_mp3(seconds=60, name="Short.mp3")
    out_dir = tmp_path / "Cue Test"
    assert write_test_cues.main([str(short), str(out_dir)]) == 1
    out = capsys.readouterr().out
    assert "200 seconds" in out
    assert not (out_dir / short.name).exists()


def test_write_test_cues_refuses_to_write_into_the_tracks_own_folder(long_mp3, capsys):
    assert write_test_cues.main([str(long_mp3), str(long_mp3.parent)]) == 1
    assert "different folder" in capsys.readouterr().out
    assert not has_cues(long_mp3)


def test_write_test_cues_missing_file(tmp_path, capsys):
    assert write_test_cues.main([str(tmp_path / "nope.mp3"), str(tmp_path / "out")]) == 1
    out = capsys.readouterr().out
    assert "No such file" in out and "Traceback" not in out


def test_write_test_cues_not_an_mp3(not_an_mp3, tmp_path, capsys):
    assert write_test_cues.main([str(not_an_mp3), str(tmp_path / "out")]) == 1
    assert "not an mp3" in capsys.readouterr().out


def test_write_test_cues_refuses_an_out_dir_that_is_a_file(long_mp3, tmp_path, capsys):
    target = tmp_path / "a file"
    target.write_bytes(b"x")
    assert write_test_cues.main([str(long_mp3), str(target)]) == 1
    out = capsys.readouterr().out
    assert "is a file" in out and "Traceback" not in out
    assert target.read_bytes() == b"x"


@pytest.mark.parametrize("error", [
    ValueError("Serato Markers2 holds entries that cannot be rewritten safely"),
    OSError(28, "No space left on device"),
    __import__("mutagen").MutagenError("can't sync to MPEG frame"),
])
def test_write_test_cues_failure_is_one_plain_line(long_mp3, tmp_path, capsys, monkeypatch,
                                                    error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(write_test_cues, "write_cues", fail)
    out_dir = tmp_path / "out"
    assert write_test_cues.main([str(long_mp3), str(out_dir)]) == 1
    out = capsys.readouterr().out.strip()
    assert len(out.splitlines()) == 1 and "Traceback" not in out
    assert str(error) in out
    assert list(out_dir.iterdir()) == []  # the half-made copy is cleaned up
    assert not has_cues(long_mp3)


def test_write_test_cues_reports_a_file_that_already_has_cues(long_mp3, tmp_path, capsys,
                                                               monkeypatch):
    monkeypatch.setattr(write_test_cues, "write_cues", lambda *a, **k: False)
    assert write_test_cues.main([str(long_mp3), str(tmp_path / "out")]) == 1
    out = capsys.readouterr().out
    assert "the file already has cues" in out and "Wrote" not in out


def test_write_test_cues_wrong_arguments(capsys):
    assert write_test_cues.main([]) == 2
    assert "usage" in capsys.readouterr().out.lower()


# -- read_cues -----------------------------------------------------------------------------

def test_read_cues_prints_every_cue(long_mp3, capsys):
    write_cues(long_mp3, [Cue(1, 5.0, "C1", "#CC0000"), Cue(4, 65.5, "Outro", "#0000CC")])
    assert read_cues_script.main([str(long_mp3)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(l.split() == ["1", "C1", "0:05.000", "#CC0000"] for l in lines)
    assert any(l.split() == ["4", "Outro", "1:05.500", "#0000CC"] for l in lines)


def test_read_cues_says_when_there_are_none(long_mp3, capsys):
    assert read_cues_script.main([str(long_mp3)]) == 0
    assert "no cues" in capsys.readouterr().out.lower()


def test_read_cues_missing_file_and_not_an_mp3(tmp_path, not_an_mp3, capsys):
    assert read_cues_script.main([str(tmp_path / "gone.mp3")]) == 1
    assert "No such file" in capsys.readouterr().out
    assert read_cues_script.main([str(not_an_mp3)]) == 1
    out = capsys.readouterr().out
    assert "not an mp3" in out and "Traceback" not in out


def test_format_time():
    assert read_cues_script.format_time(0) == "0:00.000"
    assert read_cues_script.format_time(65.5) == "1:05.500"
    assert read_cues_script.format_time(600.0004) == "10:00.000"


# -- dump_serato_frames --------------------------------------------------------------------

def test_dump_prints_each_serato_frame_with_length_and_hex(long_mp3, capsys):
    write_cues(long_mp3, [Cue(1, 5.0, "C1", "#CC0000")])
    assert dump_frames.main([str(long_mp3)]) == 0
    out = capsys.readouterr().out

    from mutagen.id3 import ID3
    frame = next(f for f in ID3(long_mp3).getall("GEOB") if f.desc == "Serato Markers2")
    assert "Serato Markers2" in out
    lines = out.splitlines()
    start = lines.index(f"Serato Markers2  ({len(frame.data)} bytes)") + 1
    dumped = []
    for line in lines[start:]:
        if not line.startswith("  "):
            break
        offset, *byte_pairs = line.split()
        assert int(offset, 16) == len(dumped)
        dumped += byte_pairs
    assert bytes.fromhex("".join(dumped)) == frame.data


def test_dump_decodes_the_markers2_payload(long_mp3, capsys):
    write_cues(long_mp3, [Cue(1, 5.0, "C1", "#CC0000")])
    assert dump_frames.main([str(long_mp3)]) == 0
    out = capsys.readouterr().out
    assert "decoded" in out.lower()
    # The decoded payload starts with the version bytes 01 01 and holds the "CUE" entry name.
    assert "0101" + b"CUE".hex() in "".join(out.split())


def test_dump_says_when_there_are_no_serato_frames(long_mp3, capsys):
    assert dump_frames.main([str(long_mp3)]) == 0
    assert "no serato frames" in capsys.readouterr().out.lower()


def test_dump_missing_file_and_not_an_mp3(tmp_path, not_an_mp3, capsys):
    assert dump_frames.main([str(tmp_path / "gone.mp3")]) == 1
    assert "No such file" in capsys.readouterr().out
    assert dump_frames.main([str(not_an_mp3)]) == 1
    out = capsys.readouterr().out
    assert "not an mp3" in out and "Traceback" not in out


def test_scripts_run_as_commands(long_mp3, tmp_path):
    """`python scripts/check/<name>.py ...` works, as the checklist runs them."""
    import subprocess

    out_dir = tmp_path / "Cue Test"
    for args in (["write_test_cues.py", str(long_mp3), str(out_dir)],
                 ["read_cues.py", str(out_dir / long_mp3.name)],
                 ["dump_serato_frames.py", str(out_dir / long_mp3.name)]):
        done = subprocess.run([sys.executable, str(CHECK_DIR / args[0]), *args[1:]],
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
        assert done.stderr == ""
