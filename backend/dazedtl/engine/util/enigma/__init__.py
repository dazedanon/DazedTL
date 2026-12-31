"""Unpacks games packed with Enigma Virtual Box, which hides a game's files
inside its exe: the exe reads them from itself, ignoring loose copies beside
it, and nothing else can read them until they are taken out.

A port of evbunpack 0.2.6 by mos9527 (Apache-2.0, evbunpack.LICENSE.txt
beside this file). It reads the same two layouts of the packed file table
(Enigma Virtual Box 7.80 and earlier kept each file's data in its table
entry) and restores the exe's original program the same way: the program's
import, relocation, exception and TLS directories come back from the
packer's header in the .enigma1 section, and the packer's two sections go.
Unlike evbunpack it:

- finds the packer's version and table layout itself, by which header reads
  as a real import table and which layout reads as a whole file tree;
- reads the PE headers itself, as pefile did with fast_load, and only the
  parts of the exe the program keeps, so a game of gigabytes is not read into
  memory;
- decompresses with its own aPLib decoder (aplib.py);
- leaves an exception table the packer left in the program's own section
  where it is (version 7.80 does), where evbunpack moved it and dropped its
  last entry, and puts a moved one back into the program's emptied .pdata
  section before trying the first empty space, as evbunpack does;
- leaves out a TLS directory the header holds as zeros, which evbunpack
  pointed at zeros, and clears the packer's two section headers, which
  evbunpack left past the section count;
- writes only the files of the exe's own folder (%DEFAULT FOLDER%), naming
  any other folder's it leaves out, and raises PackedError where evbunpack
  logged a problem and carried on.

Enigma Protector, the same company's paid copy protection, is another
format this does not read.
"""

from __future__ import annotations

import mmap
import os
import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from util import system

from .aplib import AplibError, depack

# Where the packed file table starts.
MAGIC = b"EVB\x00"
DEFAULT_FOLDER = "%DEFAULT FOLDER%"
_FILE, _FOLDER, _MAIN = 2, 3, 0
# A packed file's data is copied or decompressed this many bytes at a time,
# so progress and a stop come between them.
_CHUNK = 8 * 1024 * 1024
# The packer's header in .enigma1 by version and architecture: the offsets of
# the restored directories' (address, size) pairs, read as little-endian
# 32-bit words, and the bytes of the program's TLS directory it keeps.
_HEADERS = {
    # name: (x64 import offset, x86 import offset); reloc follows import.
    "10_70": (120, 84),
    "9_70": (108, 80),
    "7_80": (104, 76),
}
_TLS_SIZE = {True: 32, False: 16}
_SECTION = struct.Struct("<8sIIIIIIHHI")
_IMPORT, _EXCEPTION, _RELOC, _TLS = 1, 3, 5, 9

Progress = Callable[[int, int], None]


class PackedError(ValueError):
    """An exe whose packed files or program can't be read; its message says
    why in words for the user."""


def packed(root: Path) -> list[Path]:
    """The exes in the folder `root`, not below it, that Enigma Virtual Box
    packed, by name: their last two sections are the packer's .enigma1 and
    .enigma2. Reads only each exe's headers."""
    return [
        path
        for path in sorted(Path(root).glob("*.exe", case_sensitive=False))
        if is_packed(path)
    ]


def is_packed(exe: Path) -> bool:
    """Whether Enigma Virtual Box packed the exe, from its headers."""
    try:
        with open(exe, "rb") as stream:
            head = stream.read(0x1000)
        image = _Image(head, Path(exe).stat().st_size)
    except (OSError, PackedError):
        return False
    names = [section.name for section in image.sections[-2:]]
    return names == [b".enigma1", b".enigma2"]


def packed_below(folder: Path) -> list[Path]:
    """The packed exes anywhere in `folder`, such as a release whose game
    sits in a folder of its own, by path."""
    return [
        exe
        for directory in sorted(
            {path.parent for path in Path(folder).rglob("*.exe", case_sensitive=False)}
        )
        for exe in packed(directory)
    ]


def listing(exe: Path) -> list[str]:
    """The paths, relative to the exe's folder, of the files packed into its
    own folder, which the game reads as if they sat beside it."""
    with _Open(exe) as packed_exe:
        return [entry.path for entry in packed_exe.files() if entry.default]


def unpack(
    exe: Path,
    destination: Path,
    *,
    progress: Progress = lambda _done, _total: None,
    stopped: Callable[[], bool] = lambda: False,
    log: Callable[[str], None] = lambda _line: None,
) -> list[str]:
    """Writes each file packed into the exe's own folder under
    `destination`, then the exe's original program as `destination` /
    the exe's name, and returns their relative paths, the program last.
    `progress` hears the bytes written of the total; a stop between chunks
    raises InterruptedError and leaves what it wrote."""
    destination = Path(destination)
    with _Open(exe) as packed_exe:
        # The program is restored first, so an exe this can't restore stops
        # before gigabytes of files are written.
        program = packed_exe.program()
        entries = list(packed_exe.files())
        kept = [entry for entry in entries if entry.default]
        left = len(entries) - len(kept)
        if left:
            log(
                f"Left out {left} file{'s' if left != 1 else ''} packed for "
                "folders outside the game's, such as Windows' system folder."
            )
        total = sum(entry.size for entry in kept) + len(program)
        done = 0
        written = []
        for entry in kept:
            if stopped():
                raise InterruptedError("Stopped before every file was unpacked.")
            target = destination / entry.path
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as stream:
                for chunk in packed_exe.read(entry):
                    stream.write(chunk)
                    done += len(chunk)
                    progress(done, total)
                    if stopped():
                        raise InterruptedError(
                            "Stopped before every file was unpacked."
                        )
            written.append(entry.path)
        target = destination / Path(exe).name
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as stream:
            stream.write(program)
        progress(total, total)
        return [*written, Path(exe).name]


def unpack_in_place(
    exe: Path,
    staging: Path,
    *,
    progress: Progress = lambda _done, _total: None,
    stopped: Callable[[], bool] = lambda: False,
    log: Callable[[str], None] = lambda _line: None,
) -> list[str]:
    """Unpacks the exe beside itself, as `unpack` writes them: its files into
    its folder, where no loose file of that name is, since one there may hold
    the user's edits, then its original program in its place. They are
    written into a new folder in `staging`, on the same drive, and moved in
    once all are written, so a stop or a failure leaves the folder as it
    was. Returns the paths moved in, relative to the exe's folder, the
    program last."""
    exe = Path(exe)
    moved = []
    with system.staging_folder(staging, ".unpacking-") as folder:
        names = unpack(exe, folder, progress=progress, stopped=stopped, log=log)
        for name in names:
            target = exe.parent / name
            if target != exe and os.path.lexists(target):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            system.replace(folder / name, target)
            moved.append(name)
    return moved


@dataclass
class _Section:
    header: int
    name: bytes
    virtual_size: int
    virtual_address: int
    raw_size: int
    raw_pointer: int
    next_address: int | None = None


@dataclass
class _Image:
    """A PE file's headers, from its first bytes `head` and its size."""

    head: bytes
    size: int
    sections: list[_Section] = field(init=False)

    def __post_init__(self) -> None:
        head = self.head
        try:
            if head[:2] != b"MZ":
                raise PackedError("The file is not a Windows program.")
            self.nt = struct.unpack_from("<I", head, 0x3C)[0]
            if head[self.nt : self.nt + 4] != b"PE\0\0":
                raise PackedError("The file is not a Windows program.")
            self.file_header = self.nt + 4
            count = struct.unpack_from("<H", head, self.file_header + 2)[0]
            optional_size = struct.unpack_from("<H", head, self.file_header + 16)[0]
            self.optional = self.file_header + 20
            magic = struct.unpack_from("<H", head, self.optional)[0]
            if magic not in (0x10B, 0x20B):
                raise PackedError("The file is not a Windows program.")
            self.wide = magic == 0x20B
            self.section_alignment, self.file_alignment = struct.unpack_from(
                "<II", head, self.optional + 32
            )
            self.directories = self.optional + (112 if self.wide else 96)
            table = self.optional + optional_size
            self.sections = []
            for index in range(count):
                offset = table + index * _SECTION.size
                name, vsize, address, rsize, pointer, *_ = _SECTION.unpack_from(
                    head, offset
                )
                self.sections.append(
                    _Section(offset, name.rstrip(b"\0"), vsize, address, rsize, pointer)
                )
        except struct.error:
            raise PackedError("The file's headers are cut short.") from None
        ordered = sorted(self.sections, key=lambda section: section.virtual_address)
        for before, after in zip(ordered, ordered[1:], strict=False):
            before.next_address = after.virtual_address

    @property
    def headers_end(self) -> int:
        return self.sections[-1].header + _SECTION.size if self.sections else 0

    def directory(self, index: int) -> int:
        """The file offset of data directory `index`'s (address, size)."""
        return self.directories + index * 8

    # pefile's alignment rules, so offsets match what evbunpack wrote.
    def _file_aligned(self, value: int) -> int:
        if self.file_alignment < 0x200:
            return value
        return value // 0x200 * 0x200

    def _section_aligned(self, value: int) -> int:
        alignment = (
            self.section_alignment
            if self.section_alignment >= 0x1000
            else self.file_alignment
        )
        if alignment and value % alignment:
            return alignment * (value // alignment)
        return value

    def section_at(self, rva: int) -> _Section | None:
        """The section whose memory holds `rva`, as pefile finds it."""
        for section in self.sections:
            size = (
                section.virtual_size
                if self.size - self._file_aligned(section.raw_pointer)
                < section.raw_size
                else max(section.raw_size, section.virtual_size)
            )
            start = self._section_aligned(section.virtual_address)
            if (
                section.next_address is not None
                and section.next_address > section.virtual_address
                and start + size > section.next_address
            ):
                size = section.next_address - start
            if start <= rva < start + size:
                return section
        return None

    def offset(self, rva: int) -> int | None:
        section = self.section_at(rva)
        if section is None:
            return None
        return (
            rva
            - self._section_aligned(section.virtual_address)
            + self._file_aligned(section.raw_pointer)
        )

    def rva(self, offset: int, sections: list[_Section]) -> int:
        for section in sections:
            start = self._file_aligned(section.raw_pointer)
            if start <= offset < start + section.raw_size:
                return (
                    offset - start + self._section_aligned(section.virtual_address)
                )
        raise PackedError("The restored program's layout is inconsistent.")


@dataclass(frozen=True)
class _Entry:
    path: str
    default: bool
    offset: int
    size: int
    stored: int


class _Open:
    """A packed exe, mapped for reading."""

    def __init__(self, exe: Path) -> None:
        self.path = Path(exe)

    def __enter__(self) -> _Open:
        self.stream = open(self.path, "rb")
        try:
            size = self.path.stat().st_size
            self.data = mmap.mmap(self.stream.fileno(), 0, access=mmap.ACCESS_READ)
        except (OSError, ValueError):
            self.stream.close()
            raise PackedError("The exe can't be read.") from None
        try:
            self.image = _Image(self.data[:0x1000], size)
        except PackedError:
            self.__exit__()
            raise
        names = [section.name for section in self.image.sections[-2:]]
        if names != [b".enigma1", b".enigma2"]:
            self.__exit__()
            raise PackedError("The exe was not packed with Enigma Virtual Box.")
        self.enigma1, self.enigma2 = self.image.sections[-2:]
        return self

    def __exit__(self, *_exc: object) -> None:
        if hasattr(self, "data"):
            self.data.close()
        self.stream.close()

    # The packed file table.

    def files(self) -> list[_Entry]:
        """Every packed file, its data checked to lie inside the exe; the
        layout is the newer one unless only the older one reads whole."""
        start = self.data.find(MAGIC, self.enigma1.raw_pointer)
        if start < 0:
            raise PackedError(
                "The exe holds no packed files; they may sit in a separate package file."
            )
        errors = []
        for layout in (self._current, self._legacy):
            try:
                entries = list(_Tree(self.data, start, layout).entries())
            except (PackedError, struct.error, IndexError, UnicodeDecodeError) as error:
                errors.append(error)
                continue
            if all(entry.offset + entry.stored <= len(self.data) for entry in entries):
                return entries
            errors.append(PackedError("A packed file runs past the end of the exe."))
        detail = next(
            (str(error) for error in errors if isinstance(error, PackedError)), ""
        )
        raise PackedError(
            "The exe's packed file table can't be read."
            + (f" {detail}" if detail else "")
        )

    @staticmethod
    def _current(tree: _Tree) -> Iterator[_Node]:
        """Enigma Virtual Box 9 and later: the table, then every file's data
        in table order."""
        data, position = tree.data, tree.start + 64
        size, _unused, count = struct.unpack_from("<I8sI", data, position)
        position += 16
        tree.data_offset = position + size - 12
        yield _Node("", _MAIN, count, 0, 0, 0)
        # The first entry starts at the main entry's last byte.
        position -= 1
        while True:
            _size, _unused, count = struct.unpack_from("<I8sI", data, position)
            name, kind, position = _name(data, position + 16)
            if kind == _FILE:
                original, stored = struct.unpack_from("<2xI43xI", data, position)
                position += 53
                node = _Node(name, kind, 0, tree.data_offset, original, stored)
                tree.data_offset += stored
            elif kind == _FOLDER:
                position += 25
                node = _Node(name, kind, count, 0, 0, 0)
            else:
                raise PackedError("The table holds an entry of an unknown kind.")
            yield node

    @staticmethod
    def _legacy(tree: _Tree) -> Iterator[_Node]:
        """Enigma Virtual Box 7.80 and earlier: each file's data follows its
        own table entry."""
        data, position = tree.data, tree.start + 64
        while True:
            origin = position
            size, _unused, count = struct.unpack_from("<I8sI", data, position)
            name, kind, position = _name(data, position + 16)
            if kind == _FILE:
                position = origin + size + 4 - 49
                original, stored = struct.unpack_from("<2xI35xI4x", data, position)
                position += 49
                node = _Node(name, kind, 0, position, original, stored)
                position += stored
            elif kind in (_FOLDER, _MAIN):
                position = origin + size + 4
                node = _Node(name, kind, count, 0, 0, 0)
            else:
                raise PackedError("The table holds an entry of an unknown kind.")
            yield node

    def read(self, entry: _Entry) -> Iterator[bytes]:
        """A packed file's bytes, a chunk at a time."""
        data, position, end = self.data, entry.offset, entry.offset + entry.stored
        if entry.size == entry.stored:
            while position < end:
                step = min(_CHUNK, end - position)
                yield data[position : position + step]
                position += step
            return
        # Compressed: a block of 12-byte rows whose first word is each
        # chunk's compressed size, the last row cut to that word, then the
        # aPLib chunks.
        table_size = struct.unpack_from("<I", data, position)[0]
        rows = data[position + 8 : position + table_size]
        sizes = [
            struct.unpack_from("<I", rows, index)[0]
            for index in range(0, len(rows) - 3, 12)
        ]
        position += table_size
        written = 0
        for size in sizes:
            if position >= end:
                break
            chunk = data[position : min(position + size, end)]
            position += len(chunk)
            try:
                plain = depack(chunk)
            except AplibError as error:
                raise PackedError(f"{entry.path} can't be decompressed: {error}") from None
            written += len(plain)
            yield plain
        if written != entry.size or position != end:
            raise PackedError(f"{entry.path} decompresses to the wrong size.")

    # The original program.

    def program(self) -> bytes:
        """The exe's original program, restored as evbunpack restores it."""
        image, data = self.image, self.data
        for variant in _HEADERS:
            header = self._header(variant)
            if header is not None:
                break
        else:
            raise PackedError(
                "The exe's original program can't be restored: no known "
                "Enigma Virtual Box version wrote its header."
            )
        imports, relocations, tls = header
        enigma1, enigma2 = self.enigma1, self.enigma2
        if enigma2.raw_pointer < enigma1.raw_pointer:
            raise PackedError("The exe's packer sections are out of order.")
        # The program is everything before the packer's sections, and what
        # the original program kept after its own (an overlay).
        restored = bytearray(data[: enigma1.raw_pointer])
        restored += data[enigma2.raw_pointer + enigma2.raw_size :]
        if len(restored) < image.headers_end:
            raise PackedError("The exe's headers are cut short.")
        sections = image.sections[:-2]
        struct.pack_into("<II", restored, image.directory(_IMPORT), *imports)
        struct.pack_into("<II", restored, image.directory(_RELOC), *relocations)
        struct.pack_into(
            "<H", restored, image.file_header + 2, len(image.sections) - 2
        )
        # The packer's section headers go too: they name its sections' sizes,
        # which differ with every version of the game, so the same program
        # would read as changed by each update.
        start = image.sections[-2].header
        restored[start : start + 2 * _SECTION.size] = bytes(2 * _SECTION.size)
        rva, size = struct.unpack_from("<II", data, image.directory(_EXCEPTION))
        if size and self._outside(rva):
            # The packer moved the table into its sections, adding its own
            # entries after the program's, and emptied the program's table.
            exceptions = self._exceptions(rva, size)
            found = exceptions and (
                _zeros(restored, [s for s in sections if s.name == b".pdata"], len(exceptions))
                or _zeros(restored, sections, len(exceptions))
            )
            entry = (0, 0)
            if found:
                section, offset = found
                restored[offset : offset + len(exceptions)] = exceptions
                entry = (image.rva(offset, sections), len(exceptions))
            struct.pack_into("<II", restored, image.directory(_EXCEPTION), *entry)
        tls_entry = (0, 0)
        if any(tls):
            found = _find(restored, sections, tls[:12])
            if found is not None:
                tls_entry = (image.rva(found[1], sections), 40 if image.wide else 24)
        struct.pack_into("<II", restored, image.directory(_TLS), *tls_entry)
        return bytes(restored)

    def _header(self, variant: str):
        """The import and relocation directories and the TLS bytes the
        packer's header holds as `variant` lays it out, or None when its
        import directory doesn't read as one."""
        image, data = self.image, self.data
        wide = image.wide
        start = self.enigma1.raw_pointer
        at = start + _HEADERS[variant][0 if wide else 1]
        try:
            imports = struct.unpack_from("<II", data, at)
            relocations = struct.unpack_from("<II", data, at + 8)
        except struct.error:
            return None
        tls = bytes(data[start : start + _TLS_SIZE[wide]])
        if not self._imports_read(*imports):
            return None
        if relocations[1] and self._outside(relocations[0]):
            return None
        return imports, relocations, tls

    def _outside(self, rva: int) -> bool:
        section = self.image.section_at(rva)
        return section is None or section.name.startswith(b".enigma")

    def _imports_read(self, rva: int, size: int) -> bool:
        """Whether an import directory at `rva` reads as one: its first
        entry names a library in the program's own sections."""
        if size < 20 or self._outside(rva):
            return False
        offset = self.image.offset(rva)
        if offset is None:
            return False
        try:
            name_rva = struct.unpack_from("<I", self.data, offset + 12)[0]
        except struct.error:
            return False
        name_at = None if self._outside(name_rva) else self.image.offset(name_rva)
        if name_at is None:
            return False
        name = self.data[name_at : name_at + 256].split(b"\0", 1)[0]
        return (
            0 < len(name) < 256
            and b"." in name
            and all(32 < byte < 127 for byte in name)
        )

    def _exceptions(self, rva: int, size: int) -> bytes:
        """The program's own entries of the exception table at `rva`, the
        ones before the first the packer added for its sections."""
        image, data = self.image, self.data
        offset = image.offset(rva)
        if offset is None:
            return b""
        width = 12 if image.wide else 20
        table = data[offset : offset + size]
        end = 0
        for index in range(0, len(table) - width + 1, width):
            begin = struct.unpack_from("<I", table, index)[0]
            section = image.section_at(begin)
            if section is None or b".enigma" in section.name:
                break
            end = index + width
        return bytes(table[:end])


@dataclass(frozen=True)
class _Node:
    name: str
    kind: int
    count: int
    offset: int
    size: int
    stored: int


@dataclass
class _Tree:
    data: mmap.mmap
    start: int
    layout: Callable[[_Tree], Iterator[_Node]]
    data_offset: int = 0

    def entries(self) -> Iterator[_Entry]:
        """The files of the table's tree, each with its path, read by the
        child counts of the main entry and each folder."""
        if self.data[self.start : self.start + 4] != MAGIC:
            raise PackedError("The packed file table has no signature.")
        nodes = self.layout(self)
        main = next(nodes)
        if main.kind != _MAIN:
            raise PackedError("The packed file table has no main entry.")
        # Folders still being read, as (path parts, children left, default).
        stack: list[tuple[tuple[str, ...], int, bool]] = [((), main.count, False)]
        while stack:
            parts, left, default = stack.pop()
            if not left:
                continue
            stack.append((parts, left - 1, default))
            node = next(nodes, None)
            if node is None:
                raise PackedError("The packed file table ends early.")
            if not parts and node.kind == _FOLDER and node.name == DEFAULT_FOLDER:
                stack.append(((), node.count, True))
                continue
            _check(node.name)
            path = (*parts, node.name)
            if node.kind == _FOLDER:
                stack.append((path, node.count, default))
            elif node.kind == _FILE:
                yield _Entry("/".join(path), default, node.offset, node.size, node.stored)
            else:
                raise PackedError("The packed file table nests its main entry.")


def _name(data: mmap.mmap, position: int) -> tuple[str, int, int]:
    """A table entry's UTF-16 name, its kind and where its rest begins."""
    end = position
    while data[end : end + 2] != b"\0\0":
        end += 2
        if end - position > 2048:
            raise PackedError("A packed file's name runs on too long.")
    name = data[position:end].decode("utf-16-le")
    return name, data[end + 2], end + 3


def _check(name: str) -> None:
    if (
        not name
        or name in (".", "..")
        or any(char in name for char in '\\/:\0')
    ):
        raise PackedError(f"A packed file has a name no folder can hold: {name!r}.")


def _find(data: bytearray, sections: list[_Section], pattern: bytes):
    """The first section, in order, whose file data holds `pattern`, and
    where."""
    for section in sections:
        start = section.raw_pointer
        found = data.find(pattern, start, start + section.raw_size)
        if found >= 0:
            return section, found
    return None


def _zeros(data: bytearray, sections: list[_Section], length: int):
    return _find(data, sections, b"\0" * length)
