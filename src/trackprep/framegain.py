"""Lossless volume change for an mp3: shift the `global_gain` value in every Layer III frame.

Each granule of each channel in a Layer III frame stores an 8-bit `global_gain`; the decoder
scales that granule's samples by 2 ** (global_gain / 4), so one step is 1.505 dB. Adding the
same number of steps to every `global_gain` changes the playback level without decoding or
re-encoding anything, and works in every player.

Only those bits change (and, in a frame protected by a CRC, its CRC). The file's length,
any ID3v2 tag in front, trailing ID3v1, APEv2 or Lyrics3 data, and any junk before the
first frame or after the last stay byte for byte as they were. Unrecognized data between
frames is refused: the frame before it could not be shifted with the rest. The whole file
is parsed and every edit collected before anything is written; a file this module cannot
fully read raises FrameGainError and is left untouched.

The Xing/Info frame's LAME header (its ReplayGain and peak fields, its music CRC and its own
CRC) is left as it is, as the standard lossless-gain tools leave it: that frame's side
information is all zero, so it is never changed. ReplayGain tag frames are corrected by
`tags.write_tags` instead.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from trackprep.atomic import save_atomically


class FrameGainError(Exception):
    """The file is not an mp3 stream this module can change safely. Nothing was written."""


# -- frame header -------------------------------------------------------------------------
#
# The 4-byte header, most significant bit first:
#   sync 11 (all ones) | version 2 | layer 2 | protection 1 |
#   bitrate index 4 | sample-rate index 2 | padding 1 | private 1 |
#   channel mode 2 | mode extension 2 | copyright 1 | original 1 | emphasis 2
# version: 3 = MPEG-1, 2 = MPEG-2, 0 = MPEG-2.5, 1 reserved.
# layer: 1 = Layer III, 2 = Layer II, 3 = Layer I, 0 reserved.
# protection 0 means a 16-bit CRC follows the header.
# channel mode 3 is mono; 0, 1 and 2 (stereo, joint stereo, dual channel) carry two channels.

_MPEG1, _MPEG2, _MPEG25 = 3, 2, 0
_LAYER_FROM_BITS = {1: 3, 2: 2, 3: 1}  # header bits -> layer number

# Bitrates in kbit/s by bitrate index 1..14 (0 is free format, 15 is invalid).
_BITRATES = {
    (True, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}  # key: (is MPEG-1, layer)
_SAMPLE_RATES = {
    _MPEG1: (44100, 48000, 32000),
    _MPEG2: (22050, 24000, 16000),
    _MPEG25: (11025, 12000, 8000),
}

# -- Layer III side information ---------------------------------------------------------
#
# The side information follows the header (and the CRC, when there is one). Bit offsets
# below count from its first bit.
#
# MPEG-1 has two granules. It starts with main_data_begin (9 bits), private_bits (5 bits
# mono, 3 bits stereo) and scfsi (4 bits per channel). Then, for granule 0 then 1, and in
# each granule for channel 0 then 1, one 59-bit block:
#   part2_3_length 12, big_values 9, global_gain 8, scalefac_compress 4,
#   window_switching_flag 1, block or region info 22, preflag 1, scalefac_scale 1,
#   count1table_select 1                              12+9+8+4+1+22+1+1+1 = 59
# so global_gain starts 12 + 9 = 21 bits into each block.
#   Mono:   preamble 9+5+4 = 18 bits; gains at 18+21 = 39 and 18+59+21 = 98;
#           18 + 2*59 = 136 bits = 17 bytes.
#   Stereo: preamble 9+3+2*4 = 20 bits; gains at 20+21 = 41 (gr 0 ch 0), 41+59 = 100
#           (gr 0 ch 1), 100+59 = 159 (gr 1 ch 0), 159+59 = 218 (gr 1 ch 1);
#           20 + 4*59 = 256 bits = 32 bytes.
#
# MPEG-2 and MPEG-2.5 have one granule. main_data_begin is 8 bits, private_bits 1 bit mono
# or 2 bits stereo, and there is no scfsi. Then one 63-bit block per channel: the same
# fields, except scalefac_compress is 9 bits and there is no preflag:
#   12+9+8+9+1+22+1+1 = 63; global_gain again starts 21 bits in.
#   Mono:   preamble 8+1 = 9 bits; gain at 9+21 = 30; 9 + 63 = 72 bits = 9 bytes.
#   Stereo: preamble 8+2 = 10 bits; gains at 10+21 = 31 and 31+63 = 94;
#           10 + 2*63 = 136 bits = 17 bytes.

_GAIN_INTO_BLOCK = 12 + 9  # part2_3_length, big_values


def _layout(mpeg1: bool, mono: bool) -> tuple[int, tuple[int, ...]]:
    """(side information length in bytes, bit offsets of each global_gain)."""
    channels = 1 if mono else 2
    if mpeg1:
        preamble = 9 + (5 if mono else 3) + 4 * channels
        block, blocks = 59, 2 * channels
    else:
        preamble = 8 + (1 if mono else 2)
        block, blocks = 63, channels
    total_bits = preamble + block * blocks
    assert total_bits % 8 == 0
    return total_bits // 8, tuple(preamble + k * block + _GAIN_INTO_BLOCK for k in range(blocks))


_SIDE_INFO = {(m1, mono): _layout(m1, mono) for m1 in (True, False) for mono in (True, False)}
assert _SIDE_INFO[(True, True)] == (17, (39, 98))
assert _SIDE_INFO[(True, False)] == (32, (41, 100, 159, 218))
assert _SIDE_INFO[(False, True)] == (9, (30,))
assert _SIDE_INFO[(False, False)] == (17, (31, 94))


@dataclass(frozen=True)
class _Header:
    version: int
    layer: int  # 1, 2 or 3
    protected: bool
    bitrate: int  # kbit/s; 0 is free format
    sample_rate: int
    padding: int
    mono: bool

    @property
    def length(self) -> int:
        """Frame length in bytes, header included (not defined for free format)."""
        mpeg1 = self.version == _MPEG1
        if self.layer == 1:
            return (12000 * self.bitrate // self.sample_rate + self.padding) * 4
        if self.layer == 3 and not mpeg1:
            return 72000 * self.bitrate // self.sample_rate + self.padding
        return 144000 * self.bitrate // self.sample_rate + self.padding

    def same_stream(self, other: _Header) -> bool:
        """Same layer, version, sample rate and channel count."""
        return (self.layer, self.version, self.sample_rate, self.mono) == (
            other.layer, other.version, other.sample_rate, other.mono)


def _has_sync(data: bytes, pos: int) -> bool:
    return pos + 1 < len(data) and data[pos] == 0xFF and data[pos + 1] & 0xE0 == 0xE0


def _read_header(data: bytes, pos: int, end: int) -> _Header | None:
    """The header at `pos`, or None when there is no sync there or a field holds a
    reserved or invalid value."""
    if pos + 4 > end or not _has_sync(data, pos):
        return None
    b1, b2, b3 = data[pos + 1], data[pos + 2], data[pos + 3]
    version = (b1 >> 3) & 3
    layer_bits = (b1 >> 1) & 3
    bitrate_index = b2 >> 4
    rate_index = (b2 >> 2) & 3
    if version == 1 or layer_bits == 0 or bitrate_index == 15 or rate_index == 3:
        return None
    layer = _LAYER_FROM_BITS[layer_bits]
    bitrate = 0 if bitrate_index == 0 else _BITRATES[(version == _MPEG1, layer)][bitrate_index - 1]
    return _Header(version=version, layer=layer, protected=not (b1 & 1), bitrate=bitrate,
                   sample_rate=_SAMPLE_RATES[version][rate_index], padding=(b2 >> 1) & 1,
                   mono=(b3 >> 6) == 3)


# -- CRC ------------------------------------------------------------------------------------
#
# ISO 11172-3 CRC-16: polynomial x^16 + x^15 + x^2 + 1 (0x8005), register starting at
# 0xFFFF, bits fed most significant first, no final inversion. For Layer III it covers the
# last two header bytes and the whole side information, and is stored big-endian in the
# two bytes after the header.

def _crc_table() -> tuple[int, ...]:
    table = []
    for byte in range(256):
        crc = byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x8005) if crc & 0x8000 else (crc << 1)
        table.append(crc & 0xFFFF)
    return tuple(table)


_CRC_TABLE = _crc_table()


def _crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc = ((crc << 8) & 0xFFFF) ^ _CRC_TABLE[(crc >> 8) ^ byte]
    return crc


# -- finding the frames -----------------------------------------------------------------------

@dataclass(frozen=True)
class _Frame:
    offset: int  # of the header
    side_info: int  # file offset of the side information
    side_len: int
    gain_bits: tuple[int, ...]
    protected: bool


def _audio_start(data: bytes) -> int:
    """Skip every ID3v2 tag at the front by its size header."""
    pos = 0
    while data[pos:pos + 3] == b"ID3" and pos + 10 <= len(data):
        size_bytes = data[pos + 6:pos + 10]
        if any(b & 0x80 for b in size_bytes):
            break  # not a valid syncsafe size: leave it to the frame search
        size = (size_bytes[0] << 21) | (size_bytes[1] << 14) | (size_bytes[2] << 7) | size_bytes[3]
        footer = 10 if data[pos + 5] & 0x10 else 0
        pos += 10 + size + footer
    return min(pos, len(data))


def _audio_end(data: bytes, start: int) -> int:
    """Where the audio stops: before any trailing ID3v1, APEv2, Lyrics3 (v1 or v2) or
    appended ID3v2 tags, in any order. Their bytes are never scanned for frames."""
    end = len(data)
    while True:
        if end - 128 >= start and data[end - 128:end - 125] == b"TAG":
            end -= 128
            continue
        if end - 32 >= start and data[end - 32:end - 24] == b"APETAGEX":
            # APEv2 footer: preamble 8, version 4, size 4 (items + footer), count 4, flags 4
            size = int.from_bytes(data[end - 20:end - 16], "little")
            flags = int.from_bytes(data[end - 12:end - 8], "little")
            total = size + (32 if flags & 0x80000000 else 0)  # bit 31: a header too
            if 32 <= size and end - total >= start:
                end -= total
                continue
        if end - 15 >= start and data[end - 9:end] == b"LYRICS200":
            digits = data[end - 15:end - 9]
            if digits.isdigit():
                total = int(digits) + 15  # the size counts from LYRICSBEGIN to the size field
                if end - total >= start and data[end - total:end - total + 11] == b"LYRICSBEGIN":
                    end -= total
                    continue
        if end - 20 >= start and data[end - 9:end] == b"LYRICSEND":
            # Lyrics3 v1: LYRICSBEGIN, at most 5100 bytes of lyrics, LYRICSEND.
            begin = data.rfind(b"LYRICSBEGIN", max(start, end - 9 - 5100 - 11), end - 9)
            if begin >= 0:
                end = begin
                continue
        if end - 20 >= start and data[end - 10:end - 7] == b"3DI":
            # An ID3v2 tag appended at the end, found by its footer: "3DI", version 2,
            # flags 1, syncsafe size 4 (the tag body, without header or footer).
            size_bytes = data[end - 4:end]
            if not any(b & 0x80 for b in size_bytes):
                size = ((size_bytes[0] << 21) | (size_bytes[1] << 14) | (size_bytes[2] << 7)
                        | size_bytes[3])
                total = 10 + size + 10
                if end - total >= start and data[end - total:end - total + 3] == b"ID3":
                    end -= total
                    continue
        return end


# A frame found by searching (before the first frame, or after junk) must be followed by
# this many frames of the same stream, or run exactly to the end of the audio in fewer. One
# following frame was not enough: random bytes with planted sync patterns passed it often.
_CHAIN_FRAMES = 3


def _chains(data: bytes, pos: int, header: _Header, end: int, alone_ok: bool) -> bool:
    """True when the frame at `pos` is followed by `_CHAIN_FRAMES` frames of the same
    stream, back to back, or the chain ends exactly at `end` first: the check that tells a
    real frame from a chance sync pattern.

    A frame that alone runs exactly to `end` counts only when `alone_ok` (no stream found
    yet: a file of a single frame). After a gap in a stream it does not: one chance sync
    pattern whose length happens to land on the end would otherwise be edited.
    """
    current = header
    for following in range(_CHAIN_FRAMES):
        pos += current.length
        if pos == end:
            return following > 0 or alone_ok
        nxt = _read_header(data, pos, end)
        if nxt is None or nxt.bitrate == 0 or not nxt.same_stream(header):
            return False
        current = nxt
    return True


def _continues(data: bytes, pos: int, header: _Header, end: int) -> bool:
    """True when the frame at `pos` reaches or passes `end` (the last frame, perhaps cut
    short), a sync pattern follows it, or only zero bytes follow it up to `end` (padding
    after the last frame: zero bytes cannot hold a frame). A sync that is not a readable
    frame of the same stream is then refused on the next pass, so damage is never mistaken
    for a gap. Every byte looked at here is outside the gain fields, so a shift never
    changes the answer."""
    following = pos + header.length
    return (following >= end or _has_sync(data, following)
            or not data[following:end].strip(b"\x00"))


def _frames(data: bytes) -> list[_Frame]:
    """Every Layer III frame in the file, or FrameGainError."""
    start = _audio_start(data)
    end = _audio_end(data, start)
    frames: list[_Frame] = []
    stream: _Header | None = None  # the first frame: every later frame must match it
    pos = start
    expect_frame = False  # True when `pos` is right after a frame
    set_aside: int | None = None  # a frame the `_continues` rule left unedited
    while pos + 4 <= end:
        header = _read_header(data, pos, end)
        if expect_frame and _has_sync(data, pos):
            # A frame belongs here; it must be one this module can read.
            if header is None:
                raise FrameGainError(f"the frame at byte {pos} cannot be read")
            if header.bitrate == 0:
                raise FrameGainError(f"free-format frame at byte {pos}")
            if not header.same_stream(stream):
                raise FrameGainError(f"the stream changes format at byte {pos}")
            if not _continues(data, pos, header, end):
                # A same-stream header followed by neither a frame nor the end: a real last
                # frame before unknown trailing data, or a chance pattern in junk. Either
                # way it is not edited; the search below looks for any frames after it.
                # If one is found, the file is refused there (below): this frame would be
                # left at the old level among shifted ones, an audible bump.
                set_aside = pos
                pos += 1
                expect_frame = False
                continue
        elif (header is None or header.bitrate == 0
              or not _chains(data, pos, header, end, alone_ok=stream is None)):
            pos += 1  # junk (or before the first frame): look further
            expect_frame = False
            continue
        elif stream is None:
            if header.layer != 3:
                raise FrameGainError(f"Layer {'I' * header.layer} audio, not Layer III")
            stream = header
        elif not header.same_stream(stream):
            raise FrameGainError(f"the stream changes format at byte {pos}")

        if set_aside is not None:
            raise FrameGainError(f"unrecognized data after the frame at byte {set_aside}, "
                                 f"with more audio at byte {pos}")
        side_len, gain_bits = _SIDE_INFO[(header.version == _MPEG1, header.mono)]
        side_info = pos + 4 + (2 if header.protected else 0)
        if side_info + side_len > end:
            raise FrameGainError(f"the frame at byte {pos} is cut short")
        if header.protected:
            stored = int.from_bytes(data[pos + 4:pos + 6], "big")
            if _crc16(data[pos + 2:pos + 4] + data[side_info:side_info + side_len]) != stored:
                raise FrameGainError(f"the frame at byte {pos} fails its CRC check")
        frames.append(_Frame(pos, side_info, side_len, gain_bits, header.protected))
        pos += header.length
        expect_frame = True
    if not frames:
        raise FrameGainError("no MPEG audio frames found (or a free-format stream)")
    return frames


# -- reading and writing the gain fields ---------------------------------------------------------

def _get_gain(side: bytes | bytearray, bit: int) -> int:
    i, shift = divmod(bit, 8)
    word = (side[i] << 8) | side[i + 1]  # every gain field ends before the last side info byte
    return (word >> (8 - shift)) & 0xFF


def _set_gain(side: bytearray, bit: int, value: int) -> None:
    i, shift = divmod(bit, 8)
    word = (side[i] << 8) | side[i + 1]
    mask = 0xFF << (8 - shift)
    word = (word & ~mask & 0xFFFF) | (value << (8 - shift))
    side[i], side[i + 1] = word >> 8, word & 0xFF


def _shifted(gain: int, steps: int) -> int:
    """Clamped to 0..255, never wrapped. A 0 stays 0: silent and padding granules, and the
    Xing/Info frame, whose side information is all zero, are left as they are."""
    if gain == 0:
        return 0
    return max(0, min(255, gain + steps))


def global_gains(path: Path) -> list[tuple[int, ...]]:
    """Each frame's global_gain values, in file order (granule, then channel)."""
    data = Path(path).read_bytes()
    return [tuple(_get_gain(data[f.side_info:f.side_info + f.side_len], bit)
                  for bit in f.gain_bits)
            for f in _frames(data)]


def apply_gain(path: Path, steps: int) -> int:
    """Shift every Layer III global_gain in the file by `steps` (1.5 dB each) and return
    the number of frames changed.

    The file is saved through `atomic.save_atomically`, so it is either wholly changed or
    left as it was. Raises FrameGainError, writing nothing, for anything it cannot fully
    read: no frames, Layer I or II, free format, a stream that changes format, a frame that
    cannot be read or whose CRC is wrong, or unrecognized data with more audio after it.
    """
    path = Path(path)
    data = path.read_bytes()
    frames = _frames(data)
    if steps == 0:
        return 0
    out = bytearray(data)
    changed = 0
    for frame in frames:
        side = bytearray(data[frame.side_info:frame.side_info + frame.side_len])
        touched = False
        for bit in frame.gain_bits:
            old = _get_gain(side, bit)
            new = _shifted(old, steps)
            if new != old:
                _set_gain(side, bit, new)
                touched = True
        if not touched:
            continue
        out[frame.side_info:frame.side_info + frame.side_len] = side
        if frame.protected:
            crc = _crc16(bytes(out[frame.offset + 2:frame.offset + 4]) + bytes(side))
            out[frame.offset + 4:frame.offset + 6] = crc.to_bytes(2, "big")
        changed += 1
    if changed:
        assert len(out) == len(data)
        save_atomically(path, lambda copy: copy.write_bytes(bytes(out)))
    return changed
