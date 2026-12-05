#!/usr/bin/env python3
"""Chunk64: streaming file, Base64 and chunk CSV conversion."""

from __future__ import annotations

import sys

if sys.version_info < (3, 10):
    sys.exit("Chunk64 needs Python 3.10 or newer.")

import argparse
import base64
import binascii
import contextlib
import ctypes
import csv
import io
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import BinaryIO, Iterable, Iterator


VERSION = "1.1.0"
BUFFER_SIZE = 64 * 1024
DEFAULT_CHUNK_SIZE = 30_000
WHITESPACE = b" \t\r\n\v\f"
BOM = b"\xef\xbb\xbf"
OPERATIONS = {
    "csv-to-base64": ("Chunk CSV -> Base64", (".csv",), "base64_output", ".txt"),
    "base64-to-html": ("Base64 -> HTML", (".txt", ".b64"), "index", ".html"),
    "html-to-base64": ("HTML -> Base64", (".html", ".htm"), "base64_output", ".txt"),
    "base64-to-csv": ("Base64 -> chunk CSV", (".txt", ".b64"), "base64_output", ".csv"),
    "csv-to-html": ("Chunk CSV -> Base64 -> HTML", (".csv",), "index", ".html"),
    "html-to-csv": ("HTML -> Base64 -> chunk CSV", (".html", ".htm"), "base64_output", ".csv"),
    "file-to-base64": ("Any file -> Base64", (), "base64_output", ".txt"),
    "base64-to-file": ("Base64 -> any file", (".txt", ".b64"), "file_output", ".bin"),
}
PIPELINES = {"csv-to-html", "html-to-csv"}
CSV_OUTPUTS = {"base64-to-csv", "html-to-csv"}
CSV_INPUTS = {"csv-to-base64", "csv-to-html"}


class CodecError(Exception):
    """An input or output problem that can be explained without a traceback."""


class Back(Exception):
    pass


class ExitMenu(Exception):
    pass


@dataclass(frozen=True)
class CsvFormat:
    chunk_column: str = "Base64Chunk"
    index_column: str | None = "ChunkIndex"

    def __post_init__(self):
        if not isinstance(self.chunk_column, str) or not self.chunk_column.strip():
            raise CodecError("The chunk column name cannot be empty.")
        if self.index_column is not None:
            if not isinstance(self.index_column, str) or not self.index_column.strip():
                raise CodecError("The index column name cannot be empty.")
            if self.index_column == self.chunk_column:
                raise CodecError("Chunk and index column names must be different.")


@dataclass
class Result:
    outputs: tuple[Path, ...]
    elapsed: float
    rows: int | None


def terminal_stream(stream, name: str) -> bool:
    # Native Windows Python can see mintty descriptors as pipes. The Bash
    # launcher knows whether each descriptor really belongs to a terminal.
    return stream.isatty() or (
        os.name == "nt" and os.environ.get(f"CHUNK64_{name}_TTY") == "1"
    )


def clean_path_text(value: str, *, windows: bool | None = None, literal: bool = False) -> str:
    if not literal:
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
    is_windows = windows if windows is not None else os.name == "nt"
    if is_windows:
        match = re.fullmatch(r"/([a-zA-Z])(?:/(.*))?", value)
        if match:
            value = f"{match[1].upper()}:/{match[2] or ''}"
    return value


def resolve_path(value: str | Path, *, output: bool = False) -> Path:
    path = value if isinstance(value, Path) else Path(clean_path_text(value, literal=True))
    try:
        path = path.expanduser()
        # Check the name before resolving it, including dangling symlinks.
        if output and (path.is_symlink() or path.exists()):
            raise CodecError(f"Output already exists; choose another name: {path.absolute()}")
        return path.resolve()
    except (RuntimeError, ValueError) as error:
        raise CodecError(f"Cannot resolve path {str(path)!r}: {error}") from error


def path_from_text(value: str) -> Path:
    return resolve_path(Path(clean_path_text(value)))


def size_label(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{size} B"
        value /= 1024
    raise AssertionError("unreachable")


@dataclass
class SystemStats:
    cpu_percent: float | None = None
    ram_used: int | None = None
    ram_total: int | None = None
    ram_level: int | None = None
    disk_free: int | None = None
    disk_total: int | None = None


class _MacMemory(ctypes.Structure):
    # vm_statistics64 ABI: the event counters between these page counts are
    # retained for layout. New kernel fields are appended, not inserted.
    _fields_ = [
        ("free", ctypes.c_uint32), ("active", ctypes.c_uint32),
        ("inactive", ctypes.c_uint32), ("wired", ctypes.c_uint32),
        ("events", ctypes.c_uint64 * 9),
        ("purgeable", ctypes.c_uint32), ("speculative", ctypes.c_uint32),
        ("compression_events", ctypes.c_uint64 * 4),
        ("compressor", ctypes.c_uint32), ("throttled", ctypes.c_uint32),
        ("external", ctypes.c_uint32), ("internal", ctypes.c_uint32),
        ("uncompressed", ctypes.c_uint64), ("swapped", ctypes.c_uint64),
    ]


class _WindowsMemory(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
        ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
        ("page_total", ctypes.c_uint64), ("page_available", ctypes.c_uint64),
        ("virtual_total", ctypes.c_uint64), ("virtual_available", ctypes.c_uint64),
        ("extended_available", ctypes.c_uint64),
    ]


@lru_cache(maxsize=1)
def _metrics_library():
    if sys.platform == "darwin":
        library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        library.mach_host_self.argtypes = []
        library.mach_host_self.restype = ctypes.c_uint32
        for name in ("host_statistics", "host_statistics64"):
            function = getattr(library, name)
            function.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint32)]
            function.restype = ctypes.c_int
        library.mach_port_deallocate.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        library.mach_port_deallocate.restype = ctypes.c_int
        library.sysctlbyname.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
        library.sysctlbyname.restype = ctypes.c_int
        return library
    if os.name == "nt":
        library = ctypes.WinDLL("kernel32", use_last_error=True)
        library.GetSystemTimes.argtypes = [ctypes.c_void_p] * 3
        library.GetSystemTimes.restype = ctypes.c_int
        library.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_WindowsMemory)]
        library.GlobalMemoryStatusEx.restype = ctypes.c_int
        return library
    raise OSError("Native CPU/RAM metrics are available on macOS and Windows.")


def _mac_host_info(flavor: int, info, *, wide: bool = False) -> None:
    library = _metrics_library()
    host = library.mach_host_self()
    try:
        count = ctypes.c_uint32(ctypes.sizeof(info) // ctypes.sizeof(ctypes.c_int))
        function = library.host_statistics64 if wide else library.host_statistics
        if function(host, flavor, ctypes.cast(ctypes.byref(info), ctypes.POINTER(ctypes.c_int)), ctypes.byref(count)):
            raise OSError("System statistics are unavailable.")
        # Older kernels return 38 words rather than the latest 40-word struct.
        if wide and count.value < 38:
            raise OSError("Incomplete memory statistics.")
    finally:
        task = ctypes.c_uint32.in_dll(library, "mach_task_self_").value
        library.mach_port_deallocate(task, host)


def _mac_sysctl(name: bytes) -> int:
    value = ctypes.c_uint64()
    length = ctypes.c_size_t(ctypes.sizeof(value))
    if _metrics_library().sysctlbyname(name, ctypes.byref(value), ctypes.byref(length), None, 0):
        raise OSError("System value is unavailable.")
    return value.value


def _cpu_times() -> tuple[int, int]:
    if sys.platform == "darwin":
        ticks = (ctypes.c_uint32 * 4)()
        _mac_host_info(3, ticks)  # HOST_CPU_LOAD_INFO; idle is the third counter.
        return ticks[0] + ticks[1] + ticks[3], sum(ticks)
    if os.name == "nt":
        # GetSystemTimes covers a single processor group above 64 logical CPUs.
        # An unavailable value is preferable to a partial system-wide reading.
        if (os.cpu_count() or 1) > 64:
            raise OSError("CPU sampling across processor groups is unavailable.")
        idle, kernel, user = ctypes.c_uint64(), ctypes.c_uint64(), ctypes.c_uint64()
        if not _metrics_library().GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            raise OSError("CPU statistics are unavailable.")
        total = kernel.value + user.value
        return total - idle.value, total
    raise OSError("CPU statistics are unavailable on this platform.")


def cpu_percentage(before: tuple[int, int], after: tuple[int, int]) -> float | None:
    busy, total = after[0] - before[0], after[1] - before[1]
    if total <= 0 or not 0 <= busy <= total:
        return None
    return 100 * busy / total


def _memory_usage() -> tuple[int, int, int | None]:
    if sys.platform == "darwin":
        memory = _MacMemory()
        _mac_host_info(4, memory, wide=True)  # HOST_VM_INFO64
        total = _mac_sysctl(b"hw.memsize")
        # Anonymous non-purgeable + wired + compressed pages excludes reclaimable
        # file caches. Color follows OS memory pressure, rather than used percent.
        used = (memory.internal - memory.purgeable + memory.wired + memory.compressor) * _mac_sysctl(b"hw.pagesize")
        try:
            level = _mac_sysctl(b"kern.memorystatus_vm_pressure_level")
        except OSError:
            level = None
    elif os.name == "nt":
        memory = _WindowsMemory()
        memory.length = ctypes.sizeof(memory)
        if not _metrics_library().GlobalMemoryStatusEx(ctypes.byref(memory)):
            raise OSError("Memory statistics are unavailable.")
        total, used = memory.total, memory.total - memory.available
        percent = 100 * used / total if total else 0
        level = 4 if percent >= 90 else 2 if percent >= 70 else 1
    else:
        raise OSError("Memory statistics are unavailable on this platform.")
    if total <= 0 or not 0 <= used <= total:
        raise OSError("Memory statistics are inconsistent.")
    return used, total, level


def collect_system_stats() -> SystemStats:
    stats = SystemStats()
    probe_errors = (OSError, ValueError, AttributeError, ctypes.ArgumentError)
    try:
        before = _cpu_times()
        # Native counters can be cached or updated coarsely. Retry an unchanged
        # sample at most twice, instead of presenting a fabricated zero percent.
        for _ in range(3):
            time.sleep(0.2)
            after = _cpu_times()
            stats.cpu_percent = cpu_percentage(before, after)
            if stats.cpu_percent is not None:
                break
            before = after
    except probe_errors:
        pass
    try:
        stats.ram_used, stats.ram_total, stats.ram_level = _memory_usage()
    except probe_errors:
        pass
    try:
        disk = shutil.disk_usage(Path.cwd())
        stats.disk_free, stats.disk_total = disk.free, disk.total
    except OSError:
        pass
    return stats


def color_enabled(no_color: bool = False) -> bool:
    return not no_color and "NO_COLOR" not in os.environ and terminal_stream(sys.stdout, "STDOUT")


def format_system_stats(stats: SystemStats, *, color: bool = False) -> str:
    def paint(value, code):
        return f"\033[{code}m{value}\033[0m" if color else value

    def metric(label, value, code):
        return paint(label, 36) + " " + paint(value, 90 if value == "N/A" else code)

    cpu = "N/A" if stats.cpu_percent is None else f"{stats.cpu_percent:.0f}%"
    cpu_color = 32 if stats.cpu_percent is None or stats.cpu_percent < 60 else 33 if stats.cpu_percent < 85 else 31
    ram = "N/A" if stats.ram_used is None or not stats.ram_total else f"{stats.ram_used / 2**30:.1f}/{stats.ram_total / 2**30:g} GiB"
    ram_color = {1: 32, 2: 33, 4: 31}.get(stats.ram_level, 36)
    disk = "N/A" if stats.disk_free is None else size_label(stats.disk_free) + " free"
    free_percent = 100 * stats.disk_free / stats.disk_total if stats.disk_total and stats.disk_free is not None else None
    disk_color = 36 if free_percent is None else 32 if free_percent >= 15 else 33 if free_percent >= 5 else 31
    return "  |  ".join((metric("CPU", cpu, cpu_color), metric("RAM", ram, ram_color), metric("DISK", disk, disk_color)))


class Progress:
    def __init__(self, enabled: bool = False):
        self.enabled = enabled
        self.label = ""
        self.total = 0
        self.done = 0
        self.last_draw = 0.0
        self.drawn_done: int | None = None
        self.visible = False

    def start(self, label: str, total: int) -> None:
        self.end()
        self.label, self.total, self.done = label, total, 0
        self.last_draw = 0.0
        self.drawn_done = None
        self.update(0)

    def update(self, done: int) -> None:
        self.done = done
        if not self.enabled or done == self.drawn_done:
            return
        now = time.monotonic()
        if now - self.last_draw < 0.15 and done < self.total:
            return
        self.last_draw = now
        self.drawn_done = done
        percent = min(100, int(100 * done / self.total)) if self.total else 0
        text = f"{self.label}: {percent:3d}%  {size_label(done)} / {size_label(self.total)}"
        sys.stderr.write("\r" + text.ljust(78))
        sys.stderr.flush()
        self.visible = True

    def end(self) -> None:
        if self.visible:
            sys.stderr.write("\n")
            sys.stderr.flush()
            self.visible = False


def read_blocks(path: Path, progress: Progress, label: str) -> Iterator[bytes]:
    progress.start(label, path.stat().st_size)
    done = 0
    try:
        with path.open("rb") as source:
            while block := source.read(BUFFER_SIZE):
                done += len(block)
                progress.update(done)
                yield block
    finally:
        progress.end()


def encode_file(path: Path, progress: Progress, *, allow_empty: bool = False) -> Iterator[bytes]:
    pending = b""
    seen = False
    blocks = read_blocks(path, progress, "Encoding file" if allow_empty else "Encoding HTML")
    with contextlib.closing(blocks):
        for block in blocks:
            seen = True
            data = pending + block
            end = len(data) // 3 * 3
            if end:
                yield base64.b64encode(data[:end])
            pending = data[end:]
    if not seen and not allow_empty:
        raise CodecError("HTML input is empty.")
    if pending:
        yield base64.b64encode(pending)


def validate_base64(
    blocks: Iterable[bytes], *, allow_bom: bool = False, allow_empty: bool = False
) -> Iterator[tuple[bytes, bytes]]:
    """Yield normalized Base64 and decoded bytes, with global padding state."""
    pending = b""
    prefix = b""
    at_start = allow_bom
    padded = False
    seen = False
    for raw in blocks:
        # A BOM may itself be split across reads.
        if at_start:
            prefix += raw
            if len(prefix) < len(BOM) and BOM.startswith(prefix):
                continue
            raw = prefix[len(BOM):] if prefix.startswith(BOM) else prefix
            prefix = b""
            at_start = False
        clean = raw.translate(None, WHITESPACE)
        if not clean:
            continue
        if padded:
            raise CodecError("Invalid Base64: data appears after the final padding.")
        data = pending + clean
        end = len(data) // 4 * 4
        pending = data[end:]
        if not end:
            continue
        encoded = data[:end]
        padding = encoded.find(b"=")
        if padding != -1:
            if not (
                padding == len(encoded) - 1
                or (padding == len(encoded) - 2 and encoded.endswith(b"=="))
            ):
                raise CodecError("Invalid Base64 padding.")
            padded = True
            if pending:
                raise CodecError("Invalid Base64: data appears after the final padding.")
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise CodecError(f"Invalid Base64: {error}") from error
        seen = True
        yield encoded, decoded
    if prefix or pending:
        raise CodecError("Invalid Base64: incomplete group or missing padding.")
    if not seen and not allow_empty:
        raise CodecError("Input contains no Base64 data.")


def configure_csv_limit() -> None:
    limit = sys.maxsize
    while True:
        try:
            csv.field_size_limit(limit)
            return
        except OverflowError:
            limit //= 10


def read_csv_headers(reader, csv_format: CsvFormat) -> tuple[list[str], int, int | None]:
    headers = next(reader, [])
    required = [csv_format.chunk_column]
    if csv_format.index_column is not None:
        required.append(csv_format.index_column)
    if len(set(headers)) != len(headers) or any(name not in headers for name in required):
        raise CodecError("CSV needs unique headers including: " + ", ".join(required))
    return (
        headers, headers.index(csv_format.chunk_column),
        headers.index(csv_format.index_column) if csv_format.index_column is not None else None,
    )


def csv_records(path: Path, progress: Progress, stats: dict, csv_format: CsvFormat):
    configure_csv_limit()
    progress.start("Reading chunk CSV", path.stat().st_size)
    count = 0
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            reader = csv.reader(source, strict=True)
            headers, chunk_column, index_column = read_csv_headers(reader, csv_format)
            for row in reader:
                if not row:
                    continue
                if len(row) != len(headers):
                    raise CodecError(f"CSV record near line {reader.line_num} has missing or extra fields.")
                count += 1
                index = count
                if index_column is not None:
                    try:
                        index = int(row[index_column])
                    except ValueError as error:
                        raise CodecError(f"Invalid {csv_format.index_column} near line {reader.line_num}.") from error
                    if not 1 <= index <= 2**63 - 1:
                        raise CodecError(f"{csv_format.index_column} must be a positive integer below 2^63.")
                try:
                    chunk = row[chunk_column].encode("ascii").translate(None, WHITESPACE)
                except UnicodeEncodeError as error:
                    raise CodecError(f"Non-Base64 characters in chunk {index}.") from error
                if not chunk:
                    raise CodecError(f"Empty {csv_format.chunk_column} at chunk {index}.")
                progress.update(source.buffer.tell())
                yield index, chunk
        if not count:
            raise CodecError("CSV contains no chunks.")
        stats["rows"] = count
    finally:
        progress.end()


def csv_blocks(path: Path, progress: Progress, stats: dict, csv_format: CsvFormat) -> Iterator[bytes]:
    """Use file order without an index; otherwise sort indexed chunks on disk."""
    if csv_format.index_column is None:
        with contextlib.closing(csv_records(path, progress, stats, csv_format)) as records:
            for _, chunk in records:
                for start in range(0, len(chunk), BUFFER_SIZE):
                    yield chunk[start:start + BUFFER_SIZE]
        return
    with tempfile.TemporaryDirectory(prefix="chunk64-") as scratch:
        database = Path(scratch) / "chunks.sqlite3"
        with contextlib.closing(sqlite3.connect(database)) as connection:
            connection.execute("PRAGMA cache_size = -2048")
            connection.execute("PRAGMA temp_store = FILE")
            connection.execute("PRAGMA mmap_size = 0")
            connection.execute("PRAGMA journal_mode = OFF")
            connection.execute("PRAGMA synchronous = OFF")
            connection.execute(
                "CREATE TABLE chunks (chunk_index INTEGER PRIMARY KEY, payload TEXT NOT NULL)"
            )
            with contextlib.closing(csv_records(path, progress, stats, csv_format)) as records:
                for index, chunk in records:
                    try:
                        connection.execute("INSERT INTO chunks VALUES (?, ?)", (index, chunk.decode("ascii")))
                    except sqlite3.IntegrityError as error:
                        raise CodecError(f"Duplicate {csv_format.index_column}: {index}.") from error
            count = stats["rows"]
            lowest, highest = connection.execute("SELECT MIN(chunk_index), MAX(chunk_index) FROM chunks").fetchone()
            if lowest != 1 or highest != count:
                raise CodecError(f"CSV has missing indexes: {csv_format.index_column} must run from 1 with no gaps.")
            connection.commit()
            stats["rows"] = count
            total = connection.execute("SELECT SUM(LENGTH(payload)) FROM chunks").fetchone()[0]
            progress.start("Merging CSV chunks", total)
            done = 0
            try:
                for (text,) in connection.execute("SELECT payload FROM chunks ORDER BY chunk_index"):
                    # Even a custom large CSV row is fed to the decoder in bounded blocks.
                    for start in range(0, len(text), BUFFER_SIZE):
                        block = text[start:start + BUFFER_SIZE].encode("ascii")
                        done += len(block)
                        progress.update(done)
                        yield block
            finally:
                progress.end()


def write_csv(blocks: Iterable[bytes], target: BinaryIO, chunk_size: int, csv_format: CsvFormat) -> int:
    text = io.TextIOWrapper(target, encoding="utf-8", newline="")
    count = 0
    pending = bytearray()
    try:
        writer = csv.writer(text)
        def write_row(index, chunk):
            writer.writerow((index, chunk) if csv_format.index_column is not None else (chunk,))

        writer.writerow(
            (csv_format.index_column, csv_format.chunk_column)
            if csv_format.index_column is not None else (csv_format.chunk_column,)
        )
        for block in blocks:
            view = memoryview(block)
            while view:
                length = min(chunk_size - len(pending), len(view))
                pending.extend(view[:length])
                view = view[length:]
                if len(pending) == chunk_size:
                    count += 1
                    write_row(count, pending.decode("ascii"))
                    pending.clear()
        if pending:
            count += 1
            write_row(count, pending.decode("ascii"))
        text.flush()
        return count
    finally:
        text.detach()


def next_output(folder: Path, stem: str, suffix: str, reserved: Iterable[Path] = ()) -> Path:
    reserved = set(reserved)
    index = 1
    while True:
        path = folder / f"{stem}_{index}{suffix}"
        if not path.exists() and not path.is_symlink() and path not in reserved:
            return path
        index += 1


class StagedOutputs:
    """Reserve destinations exclusively and roll back this run on publication errors."""
    def __init__(self, targets: Iterable[Path]):
        self.targets = tuple(targets)
        self.stages: dict[Path, Path] = {}
        self.files: dict[Path, BinaryIO] = {}
        self.created: list[Path] = []
        self.published = False

    def __enter__(self):
        try:
            for target in self.targets:
                stage = tempfile.NamedTemporaryFile(prefix=".chunk64-", suffix=".tmp", dir=target.parent, delete=False)
                self.files[target] = stage
                self.stages[target] = Path(stage.name)
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def publish(self) -> None:
        for file in self.files.values():
            file.close()
        # Reserve every name before publishing any file. O_EXCL prevents races
        # from overwriting a destination created after the preflight checks.
        for target in self.targets:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            self.created.append(target)
            os.close(descriptor)
        for target, stage in self.stages.items():
            os.replace(stage, target)
        self.published = True

    def __exit__(self, *_):
        for file in self.files.values():
            with contextlib.suppress(OSError):
                file.close()
        if not self.published:
            for target in self.created:
                with contextlib.suppress(OSError):
                    target.unlink()
        for stage in self.stages.values():
            with contextlib.suppress(OSError):
                stage.unlink(missing_ok=True)


def convert(
    operation: str,
    source: str | Path,
    output: str | Path | None = None,
    *,
    base64_output: str | Path | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    progress: Progress | None = None,
    csv_format: CsvFormat | None = None,
) -> Result:
    if operation not in OPERATIONS:
        raise CodecError(f"Unknown operation: {operation}")
    if not isinstance(chunk_size, int) or isinstance(chunk_size, bool) or chunk_size <= 0:
        raise CodecError("Characters per row must be a positive integer.")
    if base64_output is not None and operation not in PIPELINES:
        raise CodecError("An intermediate Base64 output applies only to complete workflows.")
    csv_format = csv_format or CsvFormat()
    source = resolve_path(source)
    if not source.is_file():
        raise CodecError(f"Input is not a readable file: {source}")
    _, _, stem, suffix = OPERATIONS[operation]
    final = resolve_path(output, output=True) if output is not None else next_output(Path.cwd(), stem, suffix)
    intermediate = None
    if operation in PIPELINES:
        intermediate = (
            resolve_path(base64_output, output=True) if base64_output is not None
            else next_output(Path.cwd(), "base64_output", ".txt", (final,))
        )
    targets = (intermediate, final) if intermediate is not None else (final,)
    if len(set(targets)) != len(targets):
        raise CodecError("The Base64 and final outputs must be different files.")
    for target in targets:
        if target == source:
            raise CodecError("Input and output must be different files.")
        if target.exists() or target.is_symlink():
            raise CodecError(f"Output already exists; choose another name: {target}")
        if not target.parent.is_dir():
            raise CodecError(f"Output folder does not exist: {target.parent}")
    progress = progress or Progress()
    started = time.monotonic()
    stats: dict = {}
    try:
        with StagedOutputs(targets) as staged:
            with contextlib.ExitStack() as stack:
                if operation.startswith("html-") or operation == "file-to-base64":
                    blocks = stack.enter_context(contextlib.closing(encode_file(
                        source, progress, allow_empty=operation == "file-to-base64"
                    )))
                    encoded = blocks
                    validated = None
                else:
                    blocks = (
                        csv_blocks(source, progress, stats, csv_format) if operation in CSV_INPUTS
                        else read_blocks(source, progress, "Reading Base64")
                    )
                    stack.enter_context(contextlib.closing(blocks))
                    validated = stack.enter_context(contextlib.closing(validate_base64(
                        blocks, allow_bom=operation.startswith("base64-"),
                        allow_empty=operation == "base64-to-file",
                    )))
                    encoded = (item[0] for item in validated)
                if operation in CSV_OUTPUTS:
                    def csv_input():
                        for block in encoded:
                            if intermediate is not None:
                                staged.files[intermediate].write(block)
                            yield block
                    stats["rows"] = write_csv(csv_input(), staged.files[final], chunk_size, csv_format)
                elif operation.endswith("-html") or operation == "base64-to-file":
                    assert validated is not None
                    for text, decoded in validated:
                        if intermediate is not None:
                            staged.files[intermediate].write(text)
                        staged.files[final].write(decoded)
                else:
                    for block in encoded:
                        staged.files[final].write(block)
            staged.publish()
    finally:
        progress.end()
    return Result(targets, time.monotonic() - started, stats.get("rows"))


def report(result: Result) -> None:
    print("\nCreated:")
    for path in result.outputs:
        print(f"  {path}  ({size_label(path.stat().st_size)})")
    if result.rows is not None:
        print(f"CSV rows: {result.rows:,}")
    print(f"Completed in {result.elapsed:.2f}s")


def ask(prompt: str, default: str | None = None) -> str:
    answer = input(prompt).strip()
    if answer.lower() == "b":
        raise Back()
    if answer.lower() == "q":
        raise ExitMenu()
    return answer or (default if default is not None else "")


def menu_index(value: str, count: int) -> int | None:
    if not value.isdecimal():
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number - 1 if 1 <= number <= count else None


def pick_source(operation: str) -> Path:
    while True:
        answer = ask("Input file or folder (. = current folder): ")
        if not answer:
            continue
        path = path_from_text(answer)
        if path.is_file():
            return path
        if not path.is_dir():
            print("File or folder not found. Paste a path or use .")
            continue
        files = sorted(
            (p for p in path.iterdir() if p.is_file() and (
                not OPERATIONS[operation][1] or p.suffix.lower() in OPERATIONS[operation][1]
            )),
            key=lambda p: (p.name.casefold(), p.name),
        )
        if not files:
            print("No matching files here. Enter another folder or filename.")
            continue
        print(f"\nFiles in {path}:")
        for index, file in enumerate(files, 1):
            print(f"  {index}. {file.name}  ({size_label(file.stat().st_size)})")
        while True:
            choice = ask("File index (0 = another folder): ")
            if choice == "0":
                break
            selection = menu_index(choice, len(files))
            if selection is not None:
                return files[selection]
            print(f"Choose an index from 1 to {len(files)}.")


def pick_output_folder() -> Path:
    while True:
        folder = path_from_text(ask("Output folder [.]: ", "."))
        if folder.is_dir():
            return folder
        print("Folder not found. Use . or paste an existing folder path.")


def pick_output(folder: Path, stem: str, suffix: str, label: str, reserved: Iterable[Path]) -> Path:
    while True:
        suggested = next_output(folder, stem, suffix, reserved)
        value = ask(f"{label} filename [{suggested.name}]: ", suggested.name)
        name = clean_path_text(value)
        if Path(name).name != name or "/" in name or "\\" in name or name in (".", ".."):
            print("Enter a filename; choose its folder in the output folder prompt.")
            continue
        if not Path(name).suffix:
            name += suffix
        path = folder / name
        if path.exists() or path.is_symlink() or path in reserved:
            print("That filename is already in use. Choose another name.")
            continue
        return path.resolve()


def pick_chunk_size() -> int:
    while True:
        answer = ask(f"Characters per row [{DEFAULT_CHUNK_SIZE}]: ", str(DEFAULT_CHUNK_SIZE))
        try:
            size = int(answer)
        except ValueError:
            size = 0
        if size > 0:
            return size
        print("Enter a positive whole number.")


def pick_csv_format(operation: str, source: Path) -> CsvFormat:
    if operation not in CSV_INPUTS | CSV_OUTPUTS:
        return CsvFormat()
    print("\nCSV format: 1. Standard (ChunkIndex, Base64Chunk)  2. Custom columns")
    while True:
        choice = ask("CSV format [1]: ", "1")
        if choice == "1":
            return CsvFormat()
        if choice == "2":
            break
        print("Choose 1 or 2.")
    if operation in CSV_INPUTS:
        configure_csv_limit()
        with source.open(encoding="utf-8-sig", newline="") as file:
            headers = next(csv.reader(file, strict=True), [])
        if not headers or len(set(headers)) != len(headers):
            raise CodecError("Custom chunk CSV needs a header row with unique column names.")
        print("\nCSV columns:")
        for index, header in enumerate(headers, 1):
            print(f"  {index}. {header or '(unnamed)'}")
        while True:
            selection = menu_index(ask("Chunk column index: "), len(headers))
            if selection is not None and headers[selection].strip():
                chunk = headers[selection]
                break
            print("Choose the index of the column containing Base64 chunks.")
        while True:
            choice = ask("Index column index [Enter = file order]: ")
            if not choice:
                return CsvFormat(chunk, None)
            selection = menu_index(choice, len(headers))
            if selection is not None:
                index = headers[selection]
                if index.strip() and index != chunk:
                    return CsvFormat(chunk, index)
            print("Choose a different column index or press Enter for file order.")
    while True:
        chunk = ask("Chunk column name [Base64Chunk]: ", "Base64Chunk")
        include = ask("Include index column? [Y/n]: ", "y").lower()
        if include not in ("y", "yes", "n", "no"):
            print("Enter y or n.")
            continue
        index = ask("Index column name [ChunkIndex]: ", "ChunkIndex") if include in ("y", "yes") else None
        try:
            return CsvFormat(chunk, index)
        except CodecError as error:
            print(error)


def banner(no_color: bool) -> None:
    green = "\033[1;92m" if color_enabled(no_color) else ""
    reset = "\033[0m" if green else ""
    print(f"\n{green}Chunk64{reset} v{VERSION}")
    print("Files, Base64 text, and chunk CSV")


def interactive(no_color: bool = False) -> int:
    banner(no_color)
    operations = tuple(OPERATIONS)
    while True:
        try:
            print("\n" + format_system_stats(collect_system_stats(), color=color_enabled(no_color)))
            print("\nEnter = suggested value | b = back | q = exit")
            print("\nChoose a conversion:")
            for index, operation in enumerate(operations, 1):
                print(f"  {index}. {OPERATIONS[operation][0]}")
            print("  0. Exit")
            choice = ask(f"\nSelect [0-{len(operations)}]: ")
            if choice == "0":
                return 0
            selection = menu_index(choice, len(operations))
            if selection is None:
                print(f"Choose an option from 0 to {len(operations)}.")
                continue
            operation = operations[selection]
            source = pick_source(operation)
            csv_format = pick_csv_format(operation, source)
            folder = pick_output_folder()
            _, _, stem, suffix = OPERATIONS[operation]
            intermediate = None
            reserved = [source]
            if operation in PIPELINES:
                intermediate = pick_output(folder, "base64_output", ".txt", "Base64", reserved)
                reserved.append(intermediate)
            final = pick_output(folder, stem, suffix, "Output", reserved)
            chunk_size = pick_chunk_size() if operation in CSV_OUTPUTS else DEFAULT_CHUNK_SIZE
            result = convert(
                operation, source, final, base64_output=intermediate,
                chunk_size=chunk_size, progress=Progress(terminal_stream(sys.stderr, "STDERR")),
                csv_format=csv_format,
            )
            report(result)
        except Back:
            continue
        except (ExitMenu, EOFError):
            return 0
        except KeyboardInterrupt:
            print("\nCancelled. Temporary outputs removed.")
        except (CodecError, OSError, csv.Error, sqlite3.Error, UnicodeError) as error:
            print(f"\nError: {error}", file=sys.stderr)


def positive_integer(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive integer") from error
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chunk64",
        description="Chunk64: convert any file, Base64 text and chunk CSV with bounded memory.",
        epilog="Run chunk64 without arguments for the menu. Output defaults to the current folder.",
    )
    parser.add_argument("--version", action="version", version=f"Chunk64 {VERSION}")
    parser.add_argument("--no-color", action="store_true", help="disable terminal colors")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    for name, (label, _, _, _) in OPERATIONS.items():
        command = commands.add_parser(name, help=label, description=label)
        command.add_argument("input", help="input file path (quote paths containing spaces)")
        command.add_argument("-o", "--output", help="final output file; default: next available name in current folder")
        command.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS, help="disable terminal colors")
        if name in PIPELINES:
            command.add_argument("--base64-output", help="intermediate Base64 file; default: next available name in current folder")
        if name in CSV_OUTPUTS:
            command.add_argument("--chunk-size", type=positive_integer, default=DEFAULT_CHUNK_SIZE, help="Base64 characters per CSV row (default: 30000)")
        if name in CSV_INPUTS | CSV_OUTPUTS:
            command.add_argument("--chunk-column", default="Base64Chunk", help="column containing Base64 chunks (default: Base64Chunk)")
            indexes = command.add_mutually_exclusive_group()
            indexes.add_argument("--index-column", default="ChunkIndex", help="index column name (default: ChunkIndex)")
            indexes.add_argument("--no-index", action="store_true", help="read in file order, or write a single chunk column")
    return parser


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":
        # Git Bash/mintty uses UTF-8 even when Python's redirected stream
        # defaults follow the Windows legacy code page.
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        if not terminal_stream(sys.stdin, "STDIN"):
            parser.error("The menu needs a terminal. Use a conversion command; see --help.")
        return interactive(args.no_color)
    try:
        result = convert(
            args.command, args.input, args.output,
            base64_output=getattr(args, "base64_output", None),
            chunk_size=getattr(args, "chunk_size", DEFAULT_CHUNK_SIZE),
            csv_format=CsvFormat(
                getattr(args, "chunk_column", "Base64Chunk"),
                None if getattr(args, "no_index", False) else getattr(args, "index_column", "ChunkIndex"),
            ),
        )
        report(result)
        return 0
    except KeyboardInterrupt:
        print("\nCancelled. Temporary outputs removed.", file=sys.stderr)
        return 130
    except (CodecError, OSError, csv.Error, sqlite3.Error, UnicodeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
