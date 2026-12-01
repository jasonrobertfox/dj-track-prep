import importlib.util
import logging
import sys
import types
from pathlib import Path

import pytest

from trackprep.models import Section
from trackprep.structure import AllInOneStructure, EnergyStructure, get_structure_model


def _fake_allin1(monkeypatch, module_name: str, result) -> list:
    """Install a fake all-in-one package under `module_name`; returns the list of analyze calls."""
    calls = []

    def analyze(paths, **kwargs):
        calls.append((paths, kwargs))
        return result

    module = types.ModuleType(module_name)
    module.analyze = analyze
    monkeypatch.setitem(sys.modules, module_name, module)
    return calls


def _result(bpm, beats, downbeats, segments):
    seg = [types.SimpleNamespace(start=s, end=e, label=label) for s, e, label in segments]
    return types.SimpleNamespace(bpm=bpm, beats=beats, downbeats=downbeats, segments=seg)


def _hide(monkeypatch, *module_names):
    """Make `module_names` impossible to import, whether or not they are installed."""
    for name in module_names:
        monkeypatch.setitem(sys.modules, name, None)


def test_energy_structure_finds_a_6db_step(make_step_mp3):
    bpm, beats, downbeats, sections = EnergyStructure().run(make_step_mp3(step_at=64.0, db=6))
    assert any(abs(s.start - 64.0) <= 2.0 for s in sections)


def test_energy_structure_grid_and_labels(make_step_mp3):
    bpm, beats, downbeats, sections = EnergyStructure().run(make_step_mp3(step_at=64.0, db=6))
    assert bpm > 0
    assert beats == sorted(beats) and len(beats) > 8
    assert downbeats == beats[::4]
    assert {s.label for s in sections} == {"inst"}
    assert sections[0].start == 0.0
    assert all(a.end == b.start for a, b in zip(sections, sections[1:]))


def test_energy_structure_on_a_flat_track_is_one_section(make_mp3):
    path = make_mp3(seconds=20, kind="clicks")
    bpm, beats, downbeats, sections = EnergyStructure().run(path)
    assert len(sections) == 1 and sections[0].start == 0.0
    assert abs(sections[0].end - 20.0) < 0.2


def test_all_in_one_labels_are_lowercased_and_silence_sections_dropped(monkeypatch, make_mp3):
    result = _result(
        bpm=128,
        beats=[0.5, 1.0, 1.5, 2.0, 2.5],
        downbeats=[0.5, 2.5],
        segments=[(0.0, 0.5, "start"), (0.5, 30.0, "Intro"), (30.0, 60.0, "CHORUS"),
                  (60.0, 90.0, "break"), (90.0, 120.0, "bridge"), (120.0, 150.0, "inst"),
                  (150.0, 180.0, "solo"), (180.0, 200.0, "verse"), (200.0, 230.0, "outro"),
                  (230.0, 232.0, "end")],
    )
    calls = _fake_allin1(monkeypatch, "allin1_infer", result)
    bpm, beats, downbeats, sections = AllInOneStructure("all-in-one-infer").run(make_mp3(seconds=2))
    assert bpm == 128.0 and isinstance(bpm, float)
    assert beats == [0.5, 1.0, 1.5, 2.0, 2.5] and downbeats == [0.5, 2.5]
    assert [s.label for s in sections] == [
        "intro", "chorus", "break", "bridge", "inst", "solo", "verse", "outro"]
    assert sections[0] == Section(0.5, 30.0, "intro")
    assert Path(calls[0][0]).name == "input.wav"  # a wav decoded from the mp3


def test_all_in_one_byproducts_go_to_a_temporary_directory(monkeypatch, make_mp3):
    calls = _fake_allin1(monkeypatch, "allin1", _result(120, [0.5, 1.0], [0.5], []))
    AllInOneStructure("allin1").run(make_mp3(seconds=2))
    kwargs = calls[0][1]
    assert kwargs["keep_byproducts"] is True  # kept until the temporary folder goes, for the stems
    assert kwargs["out_dir"] is None
    assert Path(kwargs["demix_dir"]).is_absolute() and Path(kwargs["spec_dir"]).is_absolute()


def test_all_in_one_missing_package_raises_a_clear_error(monkeypatch, tmp_path):
    _hide(monkeypatch, "allin1_infer")
    with pytest.raises(RuntimeError, match=r"all-in-one-infer.*scripts/install_wsl\.sh again"):
        AllInOneStructure("all-in-one-infer").run(tmp_path / "x.mp3")


def test_all_in_one_rejects_an_unknown_package():
    with pytest.raises(ValueError, match="nope"):
        AllInOneStructure("nope")


def test_get_structure_model_fallback_setting(settings):
    settings.structure_package = "fallback"
    assert isinstance(get_structure_model(settings), EnergyStructure)


def test_get_structure_model_uses_the_package_when_it_imports(settings, monkeypatch):
    _fake_allin1(monkeypatch, "allin1_infer", None)
    settings.structure_package = "all-in-one-infer"
    model = get_structure_model(settings)
    assert isinstance(model, AllInOneStructure) and model.package == "all-in-one-infer"


def test_get_structure_model_falls_back_when_the_package_will_not_import(settings, monkeypatch, caplog):
    _hide(monkeypatch, "allin1_infer", "allin1")
    for package in ("all-in-one-infer", "allin1"):
        caplog.clear()
        settings.structure_package = package
        with caplog.at_level(logging.WARNING, logger="trackprep.structure"):
            model = get_structure_model(settings)
        assert isinstance(model, EnergyStructure)
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1 and package in warnings[0].getMessage()


def test_get_structure_model_rejects_an_unknown_setting(settings):
    settings.structure_package = "madeup"
    with pytest.raises(ValueError, match="madeup"):
        get_structure_model(settings)


@pytest.mark.slow
@pytest.mark.skipif(importlib.util.find_spec("allin1_infer") is None,
                    reason="all-in-one-infer not installed (models extra)")
def test_all_in_one_structure_on_real_audio(make_step_mp3):
    bpm, beats, downbeats, sections = AllInOneStructure("all-in-one-infer").run(make_step_mp3())
    assert bpm > 0 and beats == sorted(beats)
    assert all(s.label == s.label.lower() and s.label not in ("start", "end") for s in sections)


def test_allin1_missing_package_says_to_install_allin1_not_the_extra(monkeypatch, tmp_path):
    _hide(monkeypatch, "allin1")
    with pytest.raises(RuntimeError) as err:
        AllInOneStructure("allin1").run(tmp_path / "x.mp3")
    message = str(err.value)
    assert "pip install allin1" in message
    assert "models" not in message and "all-in-one-infer" not in message


def test_fallback_warning_for_allin1_names_allin1(settings, monkeypatch, caplog):
    _hide(monkeypatch, "allin1")
    settings.structure_package = "allin1"
    with caplog.at_level(logging.WARNING, logger="trackprep.structure"):
        get_structure_model(settings)
    message = caplog.records[-1].getMessage()
    assert "pip install allin1" in message and "models" not in message


def _broken_import(monkeypatch, error):
    """Importing either section-model package fails with `error`, as a broken torch or numpy
    install can make it do; anything else imports as usual."""
    from trackprep import structure

    real = structure.importlib.import_module

    def import_module(name, *args, **kwargs):
        if name in ("allin1_infer", "allin1"):
            raise error
        return real(name, *args, **kwargs)

    monkeypatch.setattr(structure.importlib, "import_module", import_module)


@pytest.mark.parametrize("error", [
    RuntimeError("Numpy is not available"),
    AttributeError("module 'numpy' has no attribute 'float'"),
    ValueError("numpy.dtype size changed, may indicate binary incompatibility"),
])
def test_a_package_that_breaks_on_import_falls_back_with_one_warning(settings, monkeypatch,
                                                                     caplog, error):
    _broken_import(monkeypatch, error)
    settings.structure_package = "all-in-one-infer"
    with caplog.at_level(logging.WARNING, logger="trackprep.structure"):
        model = get_structure_model(settings)
    assert isinstance(model, EnergyStructure)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert str(error) in message  # the real cause, not a guess about the setting
    assert "scripts/install_wsl.sh again" in message
    assert "pip install" not in message


def test_allin1_that_breaks_on_import_keeps_its_own_install_hint(settings, monkeypatch, caplog):
    _broken_import(monkeypatch, RuntimeError("Numpy is not available"))
    settings.structure_package = "allin1"
    with caplog.at_level(logging.WARNING, logger="trackprep.structure"):
        assert isinstance(get_structure_model(settings), EnergyStructure)
    assert "pip install allin1" in caplog.records[-1].getMessage()


def test_the_section_model_is_handed_a_wav_never_the_mp3(monkeypatch, make_mp3):
    import soundfile as sf
    seen = {}
    calls = _fake_allin1(monkeypatch, "allin1_infer", _result(120, [0.5, 1.0], [0.5], []))
    src = make_mp3(seconds=3)
    before = src.read_bytes()

    def look(path, **kwargs):
        info = sf.info(path)
        seen.update(suffix=Path(path).suffix, frames=info.frames, rate=info.samplerate)
    monkeypatch.setattr(sys.modules["allin1_infer"], "analyze",
                        lambda path, **kw: (look(path, **kw), calls.append(((path,), kw)),
                                            _result(120, [0.5, 1.0], [0.5], []))[-1])
    AllInOneStructure("all-in-one-infer").run(src)
    assert seen["suffix"] == ".wav" and seen["rate"] == 44100
    assert abs(seen["frames"] / 44100 - 3.0) < 0.2
    assert src.read_bytes() == before  # the track itself is untouched


def test_a_wav_goes_to_the_section_model_as_it_is(monkeypatch, tmp_path):
    calls = _fake_allin1(monkeypatch, "allin1_infer", _result(120, [0.5, 1.0], [0.5], []))
    AllInOneStructure("all-in-one-infer").run(tmp_path / "x.wav")
    assert calls[0][0] == str(tmp_path / "x.wav")


def test_an_undecodable_file_is_a_clear_error(monkeypatch, tmp_path):
    _fake_allin1(monkeypatch, "allin1_infer", _result(120, [0.5, 1.0], [0.5], []))
    bad = tmp_path / "bad.mp3"
    bad.write_bytes(b"not audio")
    with pytest.raises(RuntimeError, match="ffmpeg could not decode bad.mp3"):
        AllInOneStructure("all-in-one-infer").run(bad)
