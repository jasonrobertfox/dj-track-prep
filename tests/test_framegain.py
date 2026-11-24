"""Lossless gain on real mp3s: every variant is a real ffmpeg encode, checked by decoding.

The helpers here read frame headers with their own small walker, written apart from
framegain.py, so a fixture's claimed variant and the bytes outside the frames are checked
without trusting the code under test.
"""
import io
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mutagen.apev2 import APEv2
from mutagen.id3 import APIC, ID3, TIT2, PictureType
from PIL import Image

from conftest import ENCODES
from trackprep.framegain import FrameGainError, apply_gain, global_gains

# --- an independent little frame walker, for clean ffmpeg output ----------------------

_BR1 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
_BR2 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]
_SR = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}
_VERSION_NAME = {3: "mpeg1", 2: "mpeg2", 0: "mpeg2.5"}
_MODE_NAME = {0: "stereo", 1: "joint", 2: "dual", 3: "mono"}


def _id3v2_end(d: bytes) -> int:
    if d[:3] != b"ID3":
        return 0
    return 10 + ((d[6] << 21) | (d[7] << 14) | (d[8] << 7) | d[9])


def _frames(d: bytes, start: int | None = None) -> list[tuple[int, int]]:
    """(offset, length) of each Layer III frame from `start` until the first non-frame."""
    i = _id3v2_end(d) if start is None else start
    out = []
    while i + 4 <= len(d) and d[i] == 0xFF and d[i + 1] & 0xE0 == 0xE0:
        v = (d[i + 1] >> 3) & 3
        br = (_BR1 if v == 3 else _BR2)[d[i + 2] >> 4]
        sr = _SR[v][(d[i + 2] >> 2) & 3]
        length = (144 if v == 3 else 72) * br * 1000 // sr + ((d[i + 2] >> 1) & 1)
        out.append((i, length))
        i += length
    return out


def _side_len(d: bytes, i: int) -> int:
    mpeg1 = (d[i + 1] >> 3) & 3 == 3
    mono = d[i + 3] >> 6 == 3
    return {(True, True): 17, (True, False): 32, (False, True): 9, (False, False): 17}[(mpeg1, mono)]


def _bits(buf: bytes, offset: int, n: int) -> int:
    v = int.from_bytes(buf, "big")
    return (v >> (len(buf) * 8 - offset - n)) & ((1 << n) - 1)


def _crc16(data: bytes) -> int:
    """MPEG audio CRC-16 (polynomial 0x8005, start 0xFFFF), bit by bit."""
    crc = 0xFFFF
    for byte in data:
        for i in range(7, -1, -1):
            top = (crc >> 15) & 1
            crc = (crc << 1) & 0xFFFF
            if top ^ ((byte >> i) & 1):
                crc ^= 0x8005
    return crc


def rms_db(path: Path) -> float:
    data, _ = sf.read(str(path), dtype="float64", always_2d=True)
    return 20 * math.log10(float(np.sqrt(np.mean(data ** 2))))


def _ffmpeg_errors(path: Path, *extra: str) -> str:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-v", "warning", *extra, "-i", str(path),
                        "-f", "null", "-"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stderr


# --- the fixtures are what they claim to be ------------------------------------------

EXPECTED = {
    "cbr_stereo_44k": ("mpeg1", "stereo"),
    "vbr_stereo_44k": ("mpeg1", "stereo"),
    "cbr_mono_44k": ("mpeg1", "mono"),
    "cbr_stereo_22k": ("mpeg2", "stereo"),
    "cbr_mono_22k": ("mpeg2", "mono"),
    "cbr_mono_11k": ("mpeg2.5", "mono"),
    "cbr_joint_11k": ("mpeg2.5", "joint"),
    "cbr_joint_48k": ("mpeg1", "joint"),
    "shine_stereo_44k": ("mpeg1", None),  # shine picks its own stereo mode
}


def test_every_encode_is_checked():
    assert set(EXPECTED) == set(ENCODES)


@pytest.mark.parametrize("encode", list(ENCODES))
def test_fixture_encodes_are_the_variants_they_claim(make_encoded, encode):
    d = make_encoded(encode).read_bytes()
    frames = _frames(d)
    assert len(frames) > 20
    version, mode = EXPECTED[encode]
    audio = frames[1:]  # the first frame is LAME's or shine's Info frame
    assert not any(d[frames[0][0] + 4:frames[0][0] + 4 + _side_len(d, frames[0][0])])
    for i, _ in frames:
        assert _VERSION_NAME[(d[i + 1] >> 3) & 3] == version
        assert (d[i + 1] >> 1) & 3 == 1  # Layer III
        assert d[i + 1] & 1 == 1  # no CRC
    if mode is not None:
        assert {_MODE_NAME[d[i + 3] >> 6] for i, _ in audio} == {mode}
    if mode == "joint":  # mid/side really used, in most frames
        assert sum(1 for i, _ in audio if (d[i + 3] >> 4) & 2) > len(audio) // 2
    assert frames[-1][0] + frames[-1][1] == len(d)  # nothing after the frames
    if encode.startswith("vbr"):
        assert len({d[i + 2] >> 4 for i, _ in frames[1:]}) > 1  # the bitrate really varies


# --- level ---------------------------------------------------------------------------

@pytest.mark.parametrize("encode", list(ENCODES))
@pytest.mark.parametrize("steps", [-4, -1, 2])
def test_gain_changes_level_by_steps_times_1_5_db(make_encoded, encode, steps):
    p = make_encoded(encode)
    before = rms_db(p)
    frames = apply_gain(p, steps)
    assert frames > 0
    assert rms_db(p) - before == pytest.approx(steps * 1.5, abs=0.2)


@pytest.mark.parametrize("encode", list(ENCODES))
def test_gain_then_inverse_gain_restores_the_exact_bytes(make_encoded, encode):
    p = make_encoded(encode)
    original = p.read_bytes()
    gains = [g for frame in global_gains(p) for g in frame if g]
    assert gains and min(gains) > 3 and max(gains) < 252  # away from the clamps
    assert apply_gain(p, -3) > 0
    assert p.read_bytes() != original
    apply_gain(p, 3)
    assert p.read_bytes() == original


@pytest.mark.parametrize("encode", list(ENCODES))
def test_ffmpeg_decodes_the_result_with_no_warnings(make_encoded, encode):
    p = make_encoded(encode)
    apply_gain(p, -2)
    assert _ffmpeg_errors(p) == ""


def test_only_the_global_gain_bits_change(make_encoded):
    p = make_encoded("cbr_joint_48k")
    d0 = p.read_bytes()
    apply_gain(p, 1)
    d1 = p.read_bytes()
    changed_bits = set()
    for a, b, at in ((x, y, n) for n, (x, y) in enumerate(zip(d0, d1)) if x != y):
        for bit in range(8):
            if (a ^ b) & (0x80 >> bit):
                changed_bits.add(at * 8 + bit)
    # every changed bit lies in the side info of some frame, in a global_gain field
    allowed = set()
    for i, _ in _frames(d0):
        side = (i + 4) * 8
        if d0[i + 3] >> 6 == 3:
            offsets = [39, 98]
        else:
            offsets = [41, 100, 159, 218]
        for o in offsets:
            allowed.update(range(side + o, side + o + 8))
    assert changed_bits and changed_bits <= allowed


def test_zero_steps_writes_nothing(make_encoded):
    p = make_encoded("cbr_mono_44k")
    before = p.read_bytes()
    assert apply_gain(p, 0) == 0
    assert p.read_bytes() == before


# --- everything outside the frames ----------------------------------------------------

def _tagged_both_ends(p: Path) -> None:
    """An ID3v2 tag with a title and a picture at the front, APEv2 and ID3v1 at the back."""
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (200, 40, 40)).save(buf, "JPEG")
    tags = ID3()
    tags.add(TIT2(encoding=3, text=["Title"]))
    tags.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.COVER_FRONT, desc="",
                  data=buf.getvalue()))
    tags.save(p, v2_version=4, v1=2)
    ape = APEv2()
    ape["Title"] = "Title"
    ape.save(p)


def test_file_length_and_everything_outside_the_frames_is_unchanged(make_encoded):
    p = make_encoded("cbr_stereo_44k")
    _tagged_both_ends(p)
    d0 = p.read_bytes()
    frames = _frames(d0)
    first, audio_end = frames[0][0], frames[-1][0] + frames[-1][1]
    assert b"APETAGEX" in d0[audio_end:] and b"TAG" in d0[audio_end:]
    duration0 = sf.info(str(p)).frames
    count0 = len(global_gains(p))

    assert apply_gain(p, -2) > 0

    d1 = p.read_bytes()
    assert len(d1) == len(d0)
    assert d1[:first] == d0[:first]  # the ID3v2 tag, picture and all
    assert d1[audio_end:] == d0[audio_end:]  # APEv2 and ID3v1
    assert d1 != d0
    assert len(global_gains(p)) == count0 == len(frames)
    assert sf.info(str(p)).frames == duration0
    assert ID3(p)["TIT2"].text == ["Title"]


def test_two_id3v2_tags_in_front_and_lyrics3_at_the_back_are_left_alone(make_encoded):
    p = make_encoded("cbr_mono_44k")
    d0 = p.read_bytes()
    frames = _frames(d0)
    audio = d0[frames[0][0]:]
    # Three real frames copied inside each tag: they chain like audio, so only skipping
    # the tags by their own size fields keeps them from being edited.
    a, b = frames[5][0], frames[8][0]
    copied = d0[a:b]
    size = len(copied)
    syncsafe = bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F])
    second_tag = b"ID3\x03\x00\x00" + syncsafe + copied
    body = b"LYRICSBEGININD00002" + b"11" + copied
    lyrics = body + str(len(body)).zfill(6).encode() + b"LYRICS200"
    id3v1 = b"TAG" + bytes(125)
    p.write_bytes(d0[:frames[0][0]] + second_tag + audio + lyrics + id3v1)
    before = p.read_bytes()
    head = len(d0[:frames[0][0]]) + len(second_tag)
    tail = len(lyrics) + len(id3v1)

    assert apply_gain(p, -2) > 0

    after = p.read_bytes()
    assert len(after) == len(before)
    assert after[:head] == before[:head]
    assert after[-tail:] == before[-tail:]
    assert len(global_gains(p)) == len(frames)


def test_junk_between_frames_is_refused_and_the_file_left_alone(make_encoded):
    # The frame just before the junk cannot be told from a chance pattern, so it could not
    # be shifted; shifting the frames around it would leave a short bump at the old level.
    p = make_encoded("cbr_mono_44k")
    d0 = p.read_bytes()
    frames = _frames(d0)
    cut = frames[len(frames) // 2][0]
    junk = b"junk between frames \xff\x00\xff\xfb" + bytes(range(40))
    p.write_bytes(d0[:cut] + junk + d0[cut:])
    before = p.read_bytes()

    with pytest.raises(FrameGainError):
        apply_gain(p, -2)

    assert p.read_bytes() == before


def test_two_files_joined_the_second_with_its_own_id3v2_tag_are_refused(make_encoded):
    p = make_encoded("cbr_stereo_44k")
    second = make_encoded("cbr_stereo_44k", name="second.mp3")
    tags = ID3()
    tags.add(TIT2(encoding=3, text=["Second"]))
    tags.save(second, v2_version=4)
    joined = p.read_bytes() + second.read_bytes()
    assert joined[len(p.read_bytes()):][:3] == b"ID3"
    p.write_bytes(joined)

    with pytest.raises(FrameGainError):
        apply_gain(p, -2)

    assert p.read_bytes() == joined


@pytest.mark.parametrize("trailer", [b"", b"TAG" + bytes(125)], ids=["bare", "then_id3v1"])
def test_zero_padding_after_the_audio_still_shifts_the_last_frame(make_encoded, trailer):
    p = make_encoded("cbr_stereo_44k")
    d0 = p.read_bytes()
    frames = _frames(d0)
    padded = d0 + bytes(1000) + trailer
    p.write_bytes(padded)
    gains0 = global_gains(p)
    assert len(gains0) == len(frames)  # the last frame counts too

    assert apply_gain(p, -3) > 0

    d1 = p.read_bytes()
    assert len(d1) == len(padded)
    assert d1[len(d0):] == padded[len(d0):]
    gains1 = global_gains(p)
    for before, after in zip(gains0, gains1):
        assert list(after) == [0 if g == 0 else g - 3 for g in before]
    last, length = frames[-1]
    assert d1[last:last + length] != d0[last:last + length]

    apply_gain(p, 3)
    assert p.read_bytes() == padded


def test_non_zero_junk_after_the_audio_is_left_byte_identical(make_encoded):
    # As before this round: the frame before trailing junk is not shifted, nothing after
    # it is touched, and the rest of the file is leveled.
    p = make_encoded("cbr_stereo_44k")
    d0 = p.read_bytes()
    frames = _frames(d0)
    tail = b"TAG+" + b"extended tag junk " * 12 + bytes(10) + b"\x01"
    p.write_bytes(d0 + tail)

    assert apply_gain(p, -2) > 0

    d1 = p.read_bytes()
    assert d1[len(d0):] == tail
    last, length = frames[-1]
    assert d1[last:last + length] == d0[last:last + length]
    assert d1[:last] != d0[:last]


def _random_tail(seed: int, header: bytes, size: int = 100_000, plants: int = 1000) -> bytes:
    """Random bytes with planted sync patterns: `FF FB` pairs, half of them followed by the
    rest of a real header from the stream, so they look like frames of the same stream."""
    rng = np.random.default_rng(seed)
    tail = bytearray(rng.integers(0, 256, size, dtype=np.uint8).tobytes())
    for n, at in enumerate(rng.integers(0, size - 4, plants)):
        tail[at:at + 2] = b"\xff\xfb"
        if n % 2:
            tail[at + 2:at + 4] = header[2:4]
    return bytes(tail)


def test_random_junk_after_the_audio_is_refused_or_left_byte_identical(make_encoded):
    # The review's probe: a real file, then random bytes full of frame-like patterns.
    p = make_encoded("cbr_stereo_44k")
    d0 = p.read_bytes()
    i, _ = _frames(d0)[5]
    header = d0[i:i + 4]
    edited = []
    for seed in range(40):
        tail = _random_tail(seed, header)
        p.write_bytes(d0 + tail)
        try:
            apply_gain(p, -2)
        except FrameGainError:
            assert p.read_bytes() == d0 + tail
            continue
        if p.read_bytes()[len(d0):] != tail:
            edited.append(seed)
    assert edited == []


def _frame_like_bytes(d0: bytes) -> bytes:
    """Six consecutive real frames: bytes that chain like audio wherever they are copied."""
    frames = _frames(d0)
    return d0[frames[5][0]:frames[11][0]]


def _syncsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


def test_an_id3v2_tag_appended_at_the_end_is_left_byte_identical(make_encoded):
    p = make_encoded("cbr_stereo_44k")
    d0 = p.read_bytes()
    picture = b"\xff\xd8\xff\xe0" + _frame_like_bytes(d0) + b"\xff\xd9"
    apic = b"\x00image/jpeg\x00\x03\x00" + picture
    body = b"APIC" + _syncsafe(len(apic)) + b"\x00\x00" + apic
    size = _syncsafe(len(body))
    tag = b"ID3\x04\x00\x10" + size + body + b"3DI\x04\x00\x10" + size  # footer flag set
    p.write_bytes(d0 + tag)
    assert apply_gain(p, -2) > 0
    after = p.read_bytes()
    assert after[len(d0):] == tag
    assert len(global_gains(p)) == len(_frames(d0))


def test_a_lyrics3_v1_block_is_left_byte_identical(make_encoded):
    p = make_encoded("cbr_stereo_44k")
    d0 = p.read_bytes()
    lyrics = b"LYRICSBEGIN" + b"words " + _frame_like_bytes(d0) + b"LYRICSEND"
    id3v1 = b"TAG" + bytes(125)
    p.write_bytes(d0 + lyrics + id3v1)
    assert apply_gain(p, -2) > 0
    assert p.read_bytes()[len(d0):] == lyrics + id3v1
    assert len(global_gains(p)) == len(_frames(d0))


def test_zero_gain_fields_stay_zero(make_mp3):
    p = make_mp3(seconds=3, kind="silence")
    d0 = p.read_bytes()
    gains0 = global_gains(p)
    info_frame = _frames(d0)[0]
    assert all(g == 0 for g in gains0[0])  # the Info frame's side info is all zero

    apply_gain(p, 4)

    d1 = p.read_bytes()
    gains1 = global_gains(p)
    for before, after in zip(gains0, gains1):
        for a, b in zip(before, after):
            assert b == (0 if a == 0 else min(255, a + 4))
    i, n = info_frame
    assert d1[i:i + n] == d0[i:i + n]
    data, _ = sf.read(str(p), always_2d=True)
    assert np.max(np.abs(data)) == 0.0  # digital silence stays silent
    assert _ffmpeg_errors(p) == ""


def test_values_clamp_and_never_wrap(make_encoded):
    p = make_encoded("cbr_stereo_44k")
    loud = make_encoded("cbr_stereo_44k", name="loud.mp3")

    apply_gain(p, -200)
    gains = [g for frame in global_gains(p) for g in frame]
    assert set(gains) == {0}
    assert _ffmpeg_errors(p) == ""
    data, _ = sf.read(str(p), always_2d=True)
    assert np.max(np.abs(data)) < 1e-6  # silent or near silent

    before = [g for frame in global_gains(loud) for g in frame]
    apply_gain(loud, 200)
    after = [g for frame in global_gains(loud) for g in frame]
    assert after == [0 if g == 0 else 255 for g in before]  # no wrap-around past 255
    assert _ffmpeg_errors(loud) == ""


def test_a_cut_short_last_frame_with_whole_side_info_is_changed_too(make_encoded):
    p = make_encoded("cbr_mono_44k")
    d0 = p.read_bytes()
    last, length = _frames(d0)[-1]
    p.write_bytes(d0[:last + 4 + 17 + 5])  # header, side info and a little main data
    n = len(global_gains(p))
    assert apply_gain(p, 2) > 0
    assert len(p.read_bytes()) == last + 4 + 17 + 5
    assert len(global_gains(p)) == n


def test_a_last_frame_cut_inside_its_side_info_is_refused_untouched(make_encoded):
    p = make_encoded("cbr_mono_44k")
    d0 = p.read_bytes()
    last, _ = _frames(d0)[-1]
    p.write_bytes(d0[:last + 4 + 8])
    before = p.read_bytes()
    with pytest.raises(FrameGainError):
        apply_gain(p, 2)
    assert p.read_bytes() == before


# --- CRC-protected frames --------------------------------------------------------------
#
# Neither ffmpeg encoder here can write CRC-protected frames, so these files are made by
# converting a no-bit-reservoir encode: each frame whose main data leaves two spare bytes
# at the end gets its protection bit set, a CRC (computed by this file's own `_crc16`), and
# its main data moved two bytes later. ffmpeg's decoder, an implementation independent of
# both this file and framegain.py, checks every CRC (`-err_detect crccheck`): the fixture
# is only used once ffmpeg accepts it, and a planted wrong CRC is shown to be caught.

CRC_SOURCES = {
    "mpeg1_stereo": (["-ar", "44100", "-ac", "2", "-b:a", "320k", "-joint_stereo", "0"],
                     "aevalsrc='0.1*sin(2*PI*440*t)|0.1*sin(2*PI*660*t)':s=44100"),
    "mpeg2_mono": (["-ar", "22050", "-ac", "1", "-b:a", "160k"],
                   "aevalsrc='0.1*sin(2*PI*440*t)':s=44100"),
}


def _crc_protected(tmp_path: Path, kind: str, wrong_crc_in_frame: int | None = None) -> Path:
    args, source = CRC_SOURCES[kind]
    plain = tmp_path / f"{kind}-plain.mp3"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", source, "-t", "3", *args, "-c:a", "libmp3lame", "-reservoir", "0",
                    str(plain)], check=True)
    d = plain.read_bytes()
    start = _id3v2_end(d)
    out = bytearray(d[:start])
    protected = 0
    for i, length in _frames(d):
        frame = d[i:i + length]
        mpeg1 = (d[i + 1] >> 3) & 3 == 3
        mono = d[i + 3] >> 6 == 3
        side_len = _side_len(d, i)
        side = frame[4:4 + side_len]
        if not any(side):  # the Info frame stays as it is
            out += frame
            continue
        assert _bits(side, 0, 9 if mpeg1 else 8) == 0  # main_data_begin: no reservoir
        if mpeg1:
            pre = 9 + (5 if mono else 3) + 4 * (1 if mono else 2)
            blocks = [pre + k * 59 for k in range(2 * (1 if mono else 2))]
        else:
            pre = 8 + (1 if mono else 2)
            blocks = [pre + k * 63 for k in range(1 if mono else 2)]
        used = sum(_bits(side, b, 12) for b in blocks)  # part2_3_length
        assert used <= (length - 4 - side_len - 2) * 8  # two spare bytes at the end
        header = bytes([frame[0], frame[1] & 0xFE, frame[2], frame[3]])
        crc = _crc16(header[2:4] + side)
        if protected == wrong_crc_in_frame:
            crc ^= 0x0001
        out += header + crc.to_bytes(2, "big") + frame[4:length - 2]
        protected += 1
    assert protected > 50
    path = tmp_path / f"{kind}-crc.mp3"
    path.write_bytes(bytes(out))
    return path


@pytest.mark.parametrize("kind", list(CRC_SOURCES))
def test_crc_fixture_is_accepted_by_ffmpegs_crc_check_and_a_wrong_crc_is_caught(tmp_path, kind):
    good = _crc_protected(tmp_path, kind)
    assert _ffmpeg_errors(good, "-err_detect", "crccheck") == ""
    (tmp_path / "bad").mkdir()
    bad = _crc_protected(tmp_path / "bad", kind, wrong_crc_in_frame=7)
    assert "CRC mismatch" in _ffmpeg_errors(bad, "-err_detect", "crccheck")


@pytest.mark.parametrize("kind", list(CRC_SOURCES))
def test_crc_protected_file_still_decodes_cleanly(tmp_path, kind):
    p = _crc_protected(tmp_path, kind)
    before = rms_db(p)
    assert apply_gain(p, 2) > 50
    assert _ffmpeg_errors(p, "-err_detect", "crccheck") == ""
    assert rms_db(p) - before == pytest.approx(3.0, abs=0.2)


@pytest.mark.parametrize("kind", list(CRC_SOURCES))
def test_crc_protected_round_trip_restores_the_exact_bytes(tmp_path, kind):
    p = _crc_protected(tmp_path, kind)
    original = p.read_bytes()
    apply_gain(p, -3)
    apply_gain(p, 3)
    assert p.read_bytes() == original


def test_a_frame_whose_crc_is_wrong_is_refused_and_the_file_left_alone(tmp_path):
    p = _crc_protected(tmp_path, "mpeg1_stereo", wrong_crc_in_frame=7)
    before = p.read_bytes()
    with pytest.raises(FrameGainError, match="CRC"):
        apply_gain(p, 2)
    assert p.read_bytes() == before


# --- what is refused ------------------------------------------------------------------

def _layer2(tmp_path: Path) -> Path:
    out = tmp_path / "layer2.mp3"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "sine=frequency=440:sample_rate=44100", "-t", "2", "-c:a", "mp2",
                    "-f", "mp2", str(out)], check=True)
    return out


def _free_format(make_encoded) -> Path:
    """Every frame's bitrate index set to 0 (free format), lengths left as they were."""
    p = make_encoded("cbr_mono_44k", name="free.mp3")
    d = bytearray(p.read_bytes())
    for i, _ in _frames(bytes(d)):
        d[i + 2] &= 0x0F
    p.write_bytes(bytes(d))
    return p


def _format_change(make_encoded, tmp_path: Path) -> Path:
    """A 44.1 kHz stream followed straight on by a 48 kHz one."""
    a = make_encoded("cbr_stereo_44k").read_bytes()
    b = make_encoded("cbr_joint_48k").read_bytes()
    out = tmp_path / "joined.mp3"
    out.write_bytes(a + b[_id3v2_end(b):])
    return out


def _bad_header_mid_stream(make_encoded) -> Path:
    """A frame in the middle with its sample-rate index set to the reserved value."""
    p = make_encoded("cbr_mono_44k", name="badheader.mp3")
    d = bytearray(p.read_bytes())
    i, _ = _frames(bytes(d))[30]
    d[i + 2] |= 0x0C
    p.write_bytes(bytes(d))
    return p


@pytest.mark.parametrize("make", ["garbage", "empty", "id3_only", "layer2", "free_format",
                                  "format_change", "bad_header"])
def test_not_layer3_or_garbage_raises_and_leaves_the_file_alone(tmp_path, make_encoded, make):
    if make == "garbage":
        p = tmp_path / "g.mp3"
        p.write_bytes(np.random.default_rng(1).integers(0, 256, 20000, dtype=np.uint8).tobytes())
    elif make == "empty":
        p = tmp_path / "e.mp3"
        p.write_bytes(b"")
    elif make == "id3_only":
        p = tmp_path / "t.mp3"
        p.write_bytes(b"")
        tags = ID3()
        tags.add(TIT2(encoding=3, text=["x"]))
        tags.save(p)
    elif make == "layer2":
        p = _layer2(tmp_path)
    elif make == "free_format":
        p = _free_format(make_encoded)
    elif make == "format_change":
        p = _format_change(make_encoded, tmp_path)
    else:
        p = _bad_header_mid_stream(make_encoded)
    before = p.read_bytes()
    with pytest.raises(FrameGainError):
        apply_gain(p, 2)
    assert p.read_bytes() == before
    assert sorted(x.name for x in p.parent.iterdir() if x.name.startswith(".")) == []
