"""Packs files into a Windows program as Enigma Virtual Box does, for tests and
scripts/testkit/enigma_game.py: the packer itself runs only on Windows and
is closed, so tests build its output here, laid out byte for byte as the
real files evbunpack's tests hold (both file table layouts, the packer's
header in .enigma1 for each version, the program's import, relocation,
exception and TLS directories moved aside, its exception table emptied).

    program(wide)               a small program, its directories in use
    packed(files, program, ...) that program with `files` packed into it
    aplib_pack(data)            aPLib-compressed data, as packed files are
                                with "Compress files" on
"""

from __future__ import annotations

import struct

MAGIC = b"EVB\x00"
DEFAULT_FOLDER = "%DEFAULT FOLDER%"
_IMPORT, _EXCEPTION, _RELOC, _TLS = 1, 3, 5, 9
# Where each version's header keeps the import directory, (x64, x86).
_HEADER_IMPORT = {"10_70": (120, 84), "9_70": (108, 80), "7_80": (104, 76)}
_OVERLAY = b"overlay kept after the program's sections"


def _align(value: int, step: int) -> int:
    return -(-value // step) * step


def _headers(wide: bool, sections: list[tuple[bytes, int, bytes]], directories):
    """A PE header for `sections` (name, address, raw data) laid out from
    file offset 0x400, room left for two more section headers."""
    optional = 0xF0 if wide else 0xE0
    head = bytearray(0x400)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x80)
    head[0x80:0x84] = b"PE\0\0"
    struct.pack_into(
        "<HHIIIHH",
        head,
        0x84,
        0x8664 if wide else 0x14C,
        len(sections),
        0,
        0,
        0,
        optional,
        0x22 if wide else 0x102,
    )
    at = 0x98
    last = sections[-1]
    size_of_image = _align(last[1] + max(len(last[2]), 1), 0x1000)
    struct.pack_into("<H", head, at, 0x20B if wide else 0x10B)
    struct.pack_into("<I", head, at + 16, sections[0][1])  # entry point
    if wide:
        struct.pack_into("<Q", head, at + 24, 0x140000000)
    else:
        struct.pack_into("<I", head, at + 28, 0x400000)
    struct.pack_into("<II", head, at + 32, 0x1000, 0x200)
    struct.pack_into("<II", head, at + 56, size_of_image, 0x400)
    struct.pack_into("<H", head, at + 68, 3)
    struct.pack_into("<I", head, at + (108 if wide else 92), 16)
    table = at + (112 if wide else 96)
    for index, (address, size) in directories.items():
        struct.pack_into("<II", head, table + index * 8, address, size)
    pointer = 0x400
    for number, (name, address, raw) in enumerate(sections):
        size = _align(len(raw), 0x200)
        struct.pack_into(
            "<8sIIIIIIHHI",
            head,
            at + optional + number * 40,
            name,
            max(len(raw), 1),
            address,
            size,
            pointer,
            0,
            0,
            0,
            0,
            0x60000020 if name == b".text" else 0x40000040,
        )
        pointer += size
    return head


def _image(head, sections) -> bytearray:
    data = bytearray(head)
    for _name, _address, raw in sections:
        data += raw + bytes(_align(len(raw), 0x200) - len(raw))
    return data


def program(wide: bool = True) -> bytes:
    """A program with an import table, relocations, a TLS directory, an
    exception table (64-bit only) and an overlay, which a restore must give
    back."""
    text = bytes(range(1, 256)) * 4  # no run of zeros a table could take
    rdata = bytearray(0x200)
    # One import descriptor naming KERNEL32.dll, then the empty one.
    struct.pack_into("<IIIII", rdata, 0, 0x2100, 0, 0, 0x2080, 0x2100)
    rdata[0x80:0x8D] = b"KERNEL32.dll\0"
    # The TLS directory's addresses are the program's own.
    tls = struct.pack("<QQQQII", 0x140002180, 0x140002190, 0x1400021A0, 0, 0, 0)
    rdata[0x160 : 0x160 + len(tls)] = tls if wide else tls[:24]
    pdata = b"".join(
        struct.pack("<III", 0x1000 + 0x40 * n, 0x1030 + 0x40 * n, 0x2180 + n)
        for n in range(3)
    )
    reloc = struct.pack("<II", 0x1000, 12) + b"\x10\xa0\x20\xa0"
    sections = [(b".text", 0x1000, text), (b".rdata", 0x2000, bytes(rdata))]
    if wide:
        sections.append((b".pdata", 0x3000, pdata))
    sections.append((b".reloc", 0x4000, reloc))
    directories = {
        _IMPORT: (0x2000, 40),
        _RELOC: (0x4000, len(reloc)),
        _TLS: (0x2160, 40 if wide else 24),
    }
    if wide:
        directories[_EXCEPTION] = (0x3000, len(pdata))
    return bytes(_image(_headers(wide, sections, directories), sections) + _OVERLAY)


def packed(
    files: dict[str, bytes],
    base: bytes | None = None,
    *,
    version: str = "10_70",
    legacy: bool = False,
    compress: bool = False,
    others: dict[str, dict[str, bytes]] | None = None,
) -> bytes:
    """`base` (a `program`) with `files`, by path, packed into its own
    folder and `others`' files into those virtual folders, such as
    "%SYSTEM FOLDER%", as Enigma Virtual Box `version` packs them."""
    base = program() if base is None else base
    data = bytearray(base)
    nt = struct.unpack_from("<I", data, 0x3C)[0]
    count = struct.unpack_from("<H", data, nt + 6)[0]
    optional_size = struct.unpack_from("<H", data, nt + 20)[0]
    optional = nt + 24
    wide = struct.unpack_from("<H", data, optional)[0] == 0x20B
    table = optional + optional_size
    directories = optional + (112 if wide else 96)
    sections = [
        struct.unpack_from("<8sIIII", data, table + 40 * n) for n in range(count)
    ]
    end = max(pointer + size for _n, _v, _a, size, pointer in sections)
    overlay = bytes(data[end:])
    del data[end:]

    def directory(index):
        return struct.unpack_from("<II", data, directories + index * 8)

    # The packer's header: the program's TLS directory, then its import
    # and relocation directories where `version` keeps them.
    tls_rva, tls_size = directory(_TLS)
    header = bytearray(0x200)
    if tls_size:
        tls_at = _offset(sections, tls_rva)
        width = 32 if wide else 16
        header[:width] = data[tls_at : tls_at + width]
    import_at = _HEADER_IMPORT[version][0 if wide else 1]
    struct.pack_into(
        "<IIII", header, import_at, *directory(_IMPORT), *directory(_RELOC)
    )
    struct.pack_into("<II", header, import_at + 16, *directory(_TLS))
    enigma1_address = _align(max(a + v for _n, v, a, _s, _p in sections), 0x1000)
    enigma1 = bytes(header) + _table(files, others or {}, legacy, compress)
    enigma2_address = enigma1_address + 0x1000
    # The packer's loader, its own imports and its copy of the exception
    # table: the program's entries, then one of its own.
    loader = bytearray(0x400)
    exception_rva, exception_size = directory(_EXCEPTION)
    if exception_size:
        at = _offset(sections, exception_rva)
        own = bytes(data[at : at + exception_size])
        data[at : at + exception_size] = bytes(exception_size)
        own += struct.pack("<III", enigma2_address, enigma2_address + 8, 0)
        loader[0x100 : 0x100 + len(own)] = own
        _set(data, directories, _EXCEPTION, enigma2_address + 0x100, len(own))
    struct.pack_into("<IIIII", loader, 0, 0, 0, 0, enigma2_address + 0x40, 0)
    loader[0x40:0x4E] = b"enigma_ide.dll"
    _set(data, directories, _IMPORT, enigma2_address, 40)
    _set(data, directories, _RELOC, 0, 0)
    _set(data, directories, _TLS, 0, 0)
    pointer = len(data)
    for number, (name, address, raw) in enumerate(
        [
            (b".enigma1", enigma1_address, enigma1),
            (b".enigma2", enigma2_address, bytes(loader)),
        ]
    ):
        size = _align(len(raw), 0x200)
        struct.pack_into(
            "<8sIIII",
            data,
            table + 40 * (count + number),
            name,
            0x1000,
            address,
            size,
            pointer,
        )
        struct.pack_into("<I", data, table + 40 * (count + number) + 36, 0xE0000040)
        pointer += size
    struct.pack_into("<H", data, nt + 6, count + 2)
    struct.pack_into("<I", data, optional + 56, enigma2_address + 0x1000)
    enigma1_raw = enigma1 + bytes(_align(len(enigma1), 0x200) - len(enigma1))
    return bytes(data + enigma1_raw + loader + overlay)


def _offset(sections, rva):
    for _name, _vsize, address, size, pointer in sections:
        if address <= rva < address + size:
            return rva - address + pointer
    raise ValueError(f"No section holds {rva:#x}")


def _set(data, directories, index, address, size):
    struct.pack_into("<II", data, directories + index * 8, address, size)


def _table(files, others, legacy, compress) -> bytes:
    """The packed file table and the files' data."""
    tree: dict = {}
    roots = {DEFAULT_FOLDER: files, **others}
    for root, members in roots.items():
        folder = tree.setdefault(root, {})
        for path, raw in members.items():
            *parents, name = path.split("/")
            place = folder
            for parent in parents:
                place = place.setdefault(parent, {})
            place[name] = _stored(raw) if compress else (raw, raw)
    out = bytearray(MAGIC + bytes(60))
    payload = bytearray()
    if legacy:
        out += struct.pack("<I8sI", 15, bytes(8), len(tree)) + b"\0\0" + bytes([0])
        _legacy_nodes(out, tree)
        return bytes(out)
    main = len(out)
    out += struct.pack("<I8sI", 0, bytes(8), len(tree))
    # Each entry after the main one starts on the main entry's last byte.
    del out[-1]
    _nodes(out, payload, tree)
    struct.pack_into("<I", out, main, len(out) - main - 4)
    return bytes(out + payload)


def _name(name: str) -> bytes:
    return name.encode("utf-16-le") + b"\0\0"


def _nodes(out, payload, folder):
    for name, value in folder.items():
        if isinstance(value, dict):
            out += struct.pack("<I8sI", 0, b"\1\0\0\0\1\0\0\0", len(value))
            out += _name(name) + bytes([3]) + bytes(25)
            _nodes(out, payload, value)
        else:
            original, stored = value
            out += struct.pack("<I8sI", 0, b"\2\0\0\0\2\0\0\0", 0)
            out += _name(name) + bytes([2])
            out += struct.pack("<2xI43xI", len(original), len(stored))
            payload += stored


def _legacy_nodes(out, folder):
    for name, value in folder.items():
        if isinstance(value, dict):
            node = _name(name) + bytes([3]) + bytes(29)
            out += struct.pack("<I8sI", len(node) + 12, b"\1\0\0\0\1\0\0\0", len(value))
            out += node
            _legacy_nodes(out, value)
        else:
            original, stored = value
            node = _name(name) + bytes([2])
            node += struct.pack("<2xI35xI4x", len(original), len(stored))
            out += struct.pack("<I8sI", len(node) + 12, b"\2\0\0\0\2\0\0\0", 0)
            out += node + stored


def _stored(raw: bytes, chunk: int = 0x4000) -> tuple[bytes, bytes]:
    """A file's bytes as the packer stores them compressed: a block of
    12-byte rows, each chunk's compressed size first, the last row cut to
    that word, then the aPLib chunks."""
    chunks = [
        aplib_pack(raw[start : start + chunk]) for start in range(0, len(raw), chunk)
    ]
    rows = bytearray()
    total = 0
    for index, packed_chunk in enumerate(chunks):
        total += len(packed_chunk)
        rows += struct.pack("<I", len(packed_chunk))
        if index < len(chunks) - 1:
            rows += struct.pack("<II", total, 0)
    block = struct.pack("<II", 8 + len(rows), 0) + rows
    stored = block + b"".join(chunks)
    if len(stored) == len(raw):
        raise ValueError("Stored as long as the file, it would read as uncompressed.")
    return raw, stored


class _Bits:
    def __init__(self) -> None:
        self.out = bytearray()
        self.tag = -1
        self.left = 0

    def bit(self, value: int) -> None:
        if not self.left:
            self.tag = len(self.out)
            self.out.append(0)
            self.left = 8
        self.left -= 1
        if value:
            self.out[self.tag] |= 1 << self.left

    def bits(self, *values: int) -> None:
        for value in values:
            self.bit(value)

    def gamma(self, value: int) -> None:
        bits = value.bit_length() - 1
        for index in range(bits - 1, -1, -1):
            self.bit((value >> index) & 1)
            self.bit(1 if index else 0)


def aplib_pack(data: bytes) -> bytes:
    """`data` compressed as aPLib, with a greedy search that uses each of
    the format's codes: literals, short matches, near matches of 2 or 3
    bytes, far matches and the last offset again."""
    if not data:
        return b""
    bits = _Bits()
    bits.out.append(data[0])
    seen: dict[bytes, list[int]] = {}
    last_offset = 0
    after_match = False
    position = 1
    while position < len(data):
        offset, length = _longest(data, position, seen)
        repeat = 0
        if not after_match and last_offset and last_offset <= position:
            while (
                position + repeat < len(data)
                and data[position + repeat] == data[position + repeat - last_offset]
            ):
                repeat += 1
        least = (
            4 if offset < 128 else 2 if offset < 1280 else 3 if offset < 32000 else 4
        )
        if repeat >= 2 and repeat >= length:
            bits.bits(1, 0)
            bits.gamma(2)
            bits.gamma(repeat)
            step, after_match = repeat, True
        elif length >= least:
            emitted = length - (offset >= 32000) - (offset >= 1280) - 2 * (offset < 128)
            bits.bits(1, 0)
            bits.gamma((offset >> 8) + (2 if after_match else 3))
            bits.out.append(offset & 0xFF)
            bits.gamma(emitted)
            step, last_offset, after_match = length, offset, True
        elif 0 < offset < 128 and length >= 2:
            step = min(length, 3)
            bits.bits(1, 1, 0)
            bits.out.append(offset << 1 | (step - 2))
            last_offset, after_match = offset, True
        else:
            near = next(
                (
                    back
                    for back in range(1, min(15, position) + 1)
                    if data[position - back] == data[position]
                ),
                0,
            )
            if data[position] == 0 or near:
                bits.bits(1, 1, 1)
                value = 0 if data[position] == 0 else near
                for index in range(3, -1, -1):
                    bits.bit((value >> index) & 1)
            else:
                bits.bit(0)
                bits.out.append(data[position])
            step, after_match = 1, False
        for index in range(position, position + step):
            seen.setdefault(data[index : index + 3], []).append(index)
        position += step
    bits.bits(1, 1, 0)
    bits.out.append(0)
    return bytes(bits.out)


def _longest(
    data: bytes, position: int, seen: dict[bytes, list[int]]
) -> tuple[int, int]:
    best = (0, 0)
    for start in reversed(seen.get(data[position : position + 3], [])[-32:]):
        length = 0
        while (
            position + length < len(data)
            and length < 0xFFFF
            and data[start + length] == data[position + length]
        ):
            length += 1
        if length > best[1]:
            best = (position - start, length)
    return best
