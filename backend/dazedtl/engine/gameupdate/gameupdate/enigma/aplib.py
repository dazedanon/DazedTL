"""Decompresses aPLib data, which Enigma Virtual Box compresses packed files
with when its "Compress files" option is on.

Written from aPLib's published depacker (Joergen Ibsen's depack.c): a tag
bit chooses a literal byte or one of three match codes, and match offsets
and lengths are Elias gamma codes. Data with the "AP32" safe header is read
from behind it.
"""

from __future__ import annotations


class AplibError(ValueError):
    """The data ends early or refers back before its start."""


def depack(source: bytes) -> bytes:
    """The bytes `source` decompresses to."""
    data = bytes(source)
    if data[:4] == b"AP32" and len(data) >= 24:
        header = int.from_bytes(data[4:8], "little")
        packed = int.from_bytes(data[8:12], "little")
        data = data[header : header + packed]
    try:
        return bytes(_depack(data))
    except IndexError:
        raise AplibError("The compressed data ends early.") from None


def _depack(data: bytes) -> bytearray:
    out = bytearray()
    if not data:
        return out
    out.append(data[0])
    position = 1
    tag = 0
    bits = 0
    last_offset = 0
    # Whether the code before was a match, which changes what offset 2 means.
    after_match = False

    def bit() -> int:
        nonlocal tag, bits, position
        if not bits:
            tag = data[position]
            position += 1
            bits = 8
        bits -= 1
        return (tag >> bits) & 1

    def gamma() -> int:
        value = 1
        while True:
            value = (value << 1) + bit()
            if not bit():
                return value

    def copy(offset: int, length: int) -> None:
        start = len(out) - offset
        if offset <= 0 or start < 0:
            raise AplibError("The compressed data refers back before its start.")
        if offset >= length:
            out.extend(out[start : start + length])
        else:
            # An overlapping copy repeats the last `offset` bytes.
            pattern = out[start:]
            out.extend((pattern * (length // offset + 1))[:length])

    while True:
        if not bit():
            out.append(data[position])
            position += 1
            after_match = False
        elif not bit():
            offset = gamma()
            if not after_match and offset == 2:
                copy(last_offset, gamma())
            else:
                offset -= 2 if after_match else 3
                offset = (offset << 8) + data[position]
                position += 1
                length = gamma()
                if offset >= 32000:
                    length += 1
                if offset >= 1280:
                    length += 1
                if offset < 128:
                    length += 2
                copy(offset, length)
                last_offset = offset
            after_match = True
        elif not bit():
            value = data[position]
            position += 1
            offset = value >> 1
            if not offset:
                return out
            copy(offset, 2 + (value & 1))
            last_offset = offset
            after_match = True
        else:
            offset = 0
            for _ in range(4):
                offset = (offset << 1) + bit()
            if offset:
                copy(offset, 1)
            else:
                out.append(0)
            after_match = False
