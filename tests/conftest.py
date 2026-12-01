import io
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, PictureType
from PIL import Image

from trackprep.config import Settings
from trackprep.models import Analysis, Section

_SOURCES = {
    "sine": "sine=frequency=440:sample_rate=44100",
    # 2 ms 1 kHz blips every half second (120 BPM) on silence.
    "clicks": "aevalsrc='if(lt(mod(t,0.5),0.002),sin(2*PI*1000*t),0)':s=44100",
    "silence": "anullsrc=r=44100:cl=mono",
}


@pytest.fixture
def no_network(monkeypatch):
    """Fail the test if anything tries a real connection or a DNS lookup, from any thread."""

    def _refuse(*args, **kwargs):
        pytest.fail(f"a test tried to use the network: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse)
    monkeypatch.setattr(socket, "getaddrinfo", _refuse)
    monkeypatch.setattr(socket, "create_connection", _refuse)


@pytest.fixture
def make_mp3(tmp_path):
    """Build a real mp3 with ffmpeg. Returns a factory: make_mp3(seconds, kind, name)."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not on PATH")

    def _make(seconds: float = 30, kind: str = "sine", name: str = "x.mp3") -> Path:
        if kind not in _SOURCES:
            raise ValueError(f"unknown kind {kind!r}")
        out = tmp_path / name
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", _SOURCES[kind], "-t", str(seconds),
             "-ac", "1", "-c:a", "libmp3lame", "-b:a", "128k", str(out)],
            check=True,
        )
        return out

    return _make


# Real encodes in every mp3 variant the frame-gain code handles: name -> (encoder args, source).
# The stereo source has a different tone in each channel. The joint source is mostly the same
# in both channels, with a small difference, so LAME codes it as mid/side. Every tone peaks
# at about -20 dBFS, so raising it a few steps cannot clip.
_TONE_MONO = "aevalsrc='0.1*sin(2*PI*440*t)':s=44100"
_TONE_STEREO = "aevalsrc='0.1*sin(2*PI*440*t)|0.1*sin(2*PI*660*t)':s=44100"
_TONE_JOINT = ("aevalsrc='0.1*sin(2*PI*440*t)+0.01*sin(2*PI*660*t)"
               "|0.1*sin(2*PI*440*t)-0.01*sin(2*PI*660*t)':s=44100")
ENCODES = {
    "cbr_stereo_44k": (["-ar", "44100", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k",
                        "-joint_stereo", "0"], _TONE_STEREO),
    "vbr_stereo_44k": (["-ar", "44100", "-ac", "2", "-c:a", "libmp3lame", "-q:a", "4",
                        "-joint_stereo", "0"], _TONE_STEREO),
    "cbr_mono_44k": (["-ar", "44100", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "128k"],
                     _TONE_MONO),
    "cbr_stereo_22k": (["-ar", "22050", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "64k",
                        "-joint_stereo", "0"], _TONE_STEREO),
    "cbr_mono_22k": (["-ar", "22050", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "32k"],
                     _TONE_MONO),
    "cbr_mono_11k": (["-ar", "11025", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "32k"],
                     _TONE_MONO),
    "cbr_joint_11k": (["-ar", "11025", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "32k",
                       "-joint_stereo", "1"], _TONE_JOINT),
    "cbr_joint_48k": (["-ar", "48000", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k",
                       "-joint_stereo", "1"], _TONE_JOINT),
    # A second, unrelated encoder (shine), so the code is not proven against LAME alone.
    "shine_stereo_44k": (["-ar", "44100", "-ac", "2", "-c:a", "libshine", "-b:a", "128k"],
                         _TONE_STEREO),
}
ENCODE_SECONDS = 3


@pytest.fixture(scope="session")
def _encode_cache(tmp_path_factory):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not on PATH")
    return tmp_path_factory.mktemp("encodes")


@pytest.fixture
def make_encoded(_encode_cache, tmp_path):
    """A fresh copy of a real ffmpeg encode from `ENCODES`, made once per test session.

    make_encoded(encode, name=None) -> path in this test's tmp_path.
    """

    def _make(encode: str, name: str | None = None) -> Path:
        cached = _encode_cache / f"{encode}.mp3"
        if not cached.exists():
            args, source = ENCODES[encode]
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                 "-i", source, "-t", str(ENCODE_SECONDS), *args, str(cached)],
                check=True,
            )
        out = tmp_path / (name or f"{encode}.mp3")
        shutil.copyfile(cached, out)
        return out

    return _make


@pytest.fixture
def make_tone(tmp_path):
    """make_tone(peak_dbfs, name, kind="sine", seconds=4) -> a mono 1 kHz mp3 peaking at
    `peak_dbfs`.

    kind="bursts" gives 20 ms bursts of the tone twice a second: the same peak, much less
    loudness, so raising it is limited by its peak. kind="gap" is the tone with digital
    silence for all but the first and last fifth.
    """
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not on PATH")

    def _make(peak_dbfs: float, name: str, kind: str = "sine", seconds: float = 4) -> Path:
        amp = 10 ** (peak_dbfs / 20)
        expr = f"{amp}*sin(2*PI*1000*t)"
        if kind == "bursts":
            expr = f"if(lt(mod(t,0.5),0.02),{expr},0)"
        elif kind == "gap":
            expr = f"if(between(t,{seconds * 0.2},{seconds * 0.8}),0,{expr})"
        out = tmp_path / name
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", f"aevalsrc='{expr}':s=44100", "-t", str(seconds), "-ac", "1",
             "-c:a", "libmp3lame", "-b:a", "128k", str(out)],
            check=True,
        )
        return out

    return _make


@pytest.fixture
def make_clipped(tmp_path):
    """make_clipped(name, seconds=20) -> a hard-clipped stereo master as mp3: pink noise
    driven about 7.7 dB past full scale, clipped to 16 bit, then encoded at 320k. Its
    decoded peak passes full scale in every one-second block."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not on PATH")

    def _make(name: str, seconds: float = 20) -> Path:
        out = tmp_path / name
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", "anoisesrc=color=pink:amplitude=0.5:seed=7:sample_rate=44100",
             "-t", str(seconds),
             "-af", "volume=15dB,aformat=sample_fmts=s16:channel_layouts=stereo",
             "-c:a", "libmp3lame", "-b:a", "320k", str(out)],
            check=True,
        )
        return out

    return _make


@pytest.fixture
def make_mp3_with_art(make_mp3):
    """Like make_mp3, but the file carries a small generated JPEG as its front cover."""

    def _make(seconds: float = 30, kind: str = "sine", name: str = "x.mp3") -> Path:
        path = make_mp3(seconds, kind, name)
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), (200, 40, 40)).save(buf, "JPEG")
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.COVER_FRONT,
                      desc="", data=buf.getvalue()))
        tags.save(path, v2_version=4)
        return path

    return _make


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(root=tmp_path / "TrackPrep", db_path=tmp_path / "db" / "trackprep.db")


@pytest.fixture
def sample_analysis() -> Analysis:
    return Analysis(
        duration=240.0, bpm=128.0, key="8A",
        beats=[0.5, 0.97, 1.44], downbeats=[0.5],
        sections=[Section(0.0, 30.0, "intro"), Section(30.0, 240.0, "drop")],
        energy=7,
        energy_curve=[(0.0, -18.5), (15.0, -9.25)],
    )


@pytest.fixture
def labelled_analysis() -> Analysis:
    """A 224 s track on a 120 bpm grid (downbeat every 2.0 s) with every section label cues use."""
    duration = 224.0
    labels = ["intro", "verse", "chorus", "break", "chorus", "bridge", "outro"]
    sections = [Section(i * 32.0, (i + 1) * 32.0, label) for i, label in enumerate(labels)]
    return Analysis(
        duration=duration, bpm=120.0, key="8A",
        beats=[i * 0.5 for i in range(int(duration / 0.5))],
        downbeats=[i * 2.0 for i in range(int(duration / 2.0))],
        sections=sections,
        energy=7,
        energy_curve=[(i * 16.0, -12.0) for i in range(int(duration / 16.0))],
    )


@pytest.fixture
def make_step_mp3(tmp_path):
    """An mp3 of 120 bpm noise bursts whose level jumps by `db` dB at `step_at` seconds.

    Returns a factory: make_step_mp3(step_at, db, seconds). Runs 32 s past the step by default.
    """
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not on PATH")
    import numpy as np
    import soundfile as sf

    def _make(step_at: float = 64.0, db: float = 6.0, seconds: float | None = None) -> Path:
        sr = 22050
        seconds = step_at + 32.0 if seconds is None else seconds
        t = np.arange(int(seconds * sr)) / sr
        rng = np.random.default_rng(0)
        envelope = np.exp(-np.mod(t, 0.5) / 0.03)  # a sharp hit every half second
        y = rng.standard_normal(t.size) * envelope * 0.1
        y[t >= step_at] *= 10 ** (db / 20)
        wav = tmp_path / "step.wav"
        out = tmp_path / "step.mp3"
        sf.write(wav, y.astype(np.float32), sr)
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav),
             "-ac", "1", "-c:a", "libmp3lame", "-b:a", "128k", str(out)],
            check=True,
        )
        return out

    return _make


class FakeStructure:
    """A StructureModel that returns fixed values and never looks at the audio."""

    def __init__(self) -> None:
        self.bpm = 120.0
        self.beats = [i * 0.5 for i in range(120)]
        self.downbeats = self.beats[::4]
        self.sections = [Section(0.0, 20.0, "intro"), Section(20.0, 40.0, "chorus"),
                         Section(40.0, 60.0, "outro")]
        self.paths: list[Path] = []

    def run(self, path: Path):
        self.paths.append(path)
        return self.bpm, list(self.beats), list(self.downbeats), list(self.sections)


@pytest.fixture
def fake_structure() -> FakeStructure:
    return FakeStructure()


class FakeEmbedder:
    """An Embedder whose text vectors are one-hot: one axis per prompted word, one for "music".

    Two spare axes, "x" and "y", sit at right angles to every prompt, so audio near them
    has no first guess at all.
    """

    def __init__(self, prompts: dict[str, str]) -> None:
        import numpy as np

        self._np = np
        self.axes = list(prompts) + ["music", "x", "y"]
        self._word_for_prompt = {text: word for word, text in prompts.items()}
        self._word_for_prompt["music"] = "music"
        self.text_calls: list[str] = []
        self.audio_vec = None  # when set, audio() returns it for every file

    def axis(self, name: str):
        v = self._np.zeros(len(self.axes), dtype=self._np.float32)
        v[self.axes.index(name)] = 1.0
        return v

    def mix(self, weights: dict[str, float]):
        v = sum(w * self.axis(name) for name, w in weights.items())
        return (v / self._np.linalg.norm(v)).astype(self._np.float32)

    def vec_near(self, name: str):
        return self.axis(name)

    def vec_between(self, a: str, b: str, lean: float):
        """Unit vector `lean` of the way from `a` towards `b`."""
        return self.mix({a: 1.0 - lean, b: lean})

    def audio(self, path: Path):
        if self.audio_vec is not None:
            return self.audio_vec
        return self.vec_near(Path(path).stem)

    def text(self, prompt: str):
        self.text_calls.append(prompt)
        return self.axis(self._word_for_prompt[prompt])


@pytest.fixture
def prompts() -> dict[str, str]:
    from trackprep.config import DEFAULT_MOOD_PROMPTS

    return dict(DEFAULT_MOOD_PROMPTS)


@pytest.fixture
def fake_embedder(prompts) -> FakeEmbedder:
    return FakeEmbedder(prompts)


@pytest.fixture
def store(settings):
    from trackprep.store import Store

    return Store(settings.db_path)


@pytest.fixture
def make_pipeline(settings, store, fake_structure, fake_embedder):
    """Factory for a Pipeline on the fakes; audio always sounds "chill". Accepts `identify`."""
    from trackprep.moods import MoodModel
    from trackprep.pipeline import Pipeline

    settings.ensure_folders()
    fake_embedder.audio_vec = fake_embedder.vec_near("chill")

    def _make(identify=None):
        return Pipeline(settings, store, fake_structure, fake_embedder, MoodModel(), identify)

    return _make


@pytest.fixture
def pipeline(make_pipeline):
    return make_pipeline()


@pytest.fixture
def processed_track(make_pipeline, settings, make_mp3, fake_structure, labelled_analysis):
    """A track with all eight cues, taken through the pipeline into Set Bucket.

    Returns (track_id, final path). Leveling is off here: measuring a track this long twice
    would slow every test that uses it, and the pipeline tests cover leveling with cues.
    """
    settings.level_audio = False
    fake_structure.beats = list(labelled_analysis.beats)
    fake_structure.downbeats = list(labelled_analysis.downbeats)
    # Eight sections of 28 s (14 bars), each a different cue: one for every pad.
    labels = ["intro", "verse", "chorus", "break", "chorus", "bridge", "verse", "outro"]
    fake_structure.sections = [Section(i * 28.0, (i + 1) * 28.0, label)
                               for i, label in enumerate(labels)]
    src = make_mp3(seconds=labelled_analysis.duration, name="a - b.mp3")
    inbox_file = Path(shutil.move(src, settings.inbox / src.name))
    result = make_pipeline().process(inbox_file)
    assert result.ok, result.reason
    return result.track_id, result.final_path


@pytest.fixture
def make_stored_track(settings, store, make_mp3, make_mp3_with_art, sample_analysis):
    """A finished track in Set Bucket with its record in the store, as the pipeline leaves it.

    make_stored_track(artist, title, version=None, words=(), energy=5, art="generated",
    confirmed=False) -> the stored track dict. `art` is the art source: "generated" embeds
    the generated cover, "file" a small JPEG of the file's own, "lookup" another JPEG.
    """
    import hashlib

    import numpy as np

    from trackprep.artwork import generate_cover
    from trackprep.models import TrackName
    from trackprep.tags import write_tags

    settings.ensure_folders()
    counter = iter(range(1, 10_000))

    def _make(artist="Artist", title="Title", version=None, words=(), energy=5,
              art="generated", confirmed=False) -> dict:
        n = next(counter)
        maker = make_mp3_with_art if art == "file" else make_mp3
        src = maker(seconds=2, name=f"stored-{n}.mp3")
        name = TrackName(artist, title, version)
        path = settings.set_bucket / f"Stored Track {n}.mp3"
        shutil.move(src, path)
        moods = [w for w in store.vocabulary() if w in set(words)]
        cover = None
        if art == "generated":
            cover = generate_cover(name, sample_analysis.energy_curve, moods, energy)
        elif art == "lookup":
            buf = io.BytesIO()
            Image.new("RGB", (16, 16), (40, 40, 200)).save(buf, "JPEG")
            cover = buf.getvalue()
        write_tags(path, name, moods, energy, sample_analysis.bpm, sample_analysis.key,
                   artwork=cover)
        track_id = store.add_track(f"hash-{n}", path, name, sample_analysis)
        store.save_embedding(track_id, np.full(4, float(n), dtype=np.float32))
        store.set_tags(track_id, set(words), energy, confirmed)
        # As the pipeline does: a cover the tool drew is recorded by its hash.
        store.set_art_source(track_id, art,
                             hashlib.sha256(cover).hexdigest() if art == "generated" else None)
        return store.get_track(track_id)

    return _make
