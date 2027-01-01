"""Tests for the C ABI, for the harness that calls it and for how the harness packs its sources."""

from __future__ import annotations

import base64
import ctypes
import json
import mmap
import re
import threading
import tracemalloc
from collections.abc import Callable
from pathlib import Path

import cabi_harness
import conftest
import fixture_builders
import pytest
from cabi_harness import (
    FILES_JSON_KIND,
    BinaryInput,
    BloodPbiError,
    BloodPbiLibrary,
    BloodPbiTrapError,
    ModelSession,
    TableStream,
    load_artifact,
    open_artifact,
    split_catalog,
)
from fixture_builders import EMPTY_TABLE_NAME, ROWS_TABLE_NAME
from table_readers import read_ipc
from test_external_judges import (
    ABI_SYMBOLS,
    EXPORT_SECTION,
    IMPORT_SECTION,
    read_function_exports,
    read_variable_integer,
    read_webassembly_sections,
)

LARGE_INPUT = bytes(range(256)) * 32_768
COPY_LIMIT_BYTES = len(LARGE_INPUT) // 8
ROW_COUNT = 100
STREAM_FORMATS = ("ipc", "parquet", "ipc_batches", "parquet_batches")
CLOSED_HANDLES = (0, 1, 0xDEAD_BEEF, 2**64 - 1)


class FakeFunction:
    """Stands in for one C function."""

    def __init__(self, implementation: Callable[..., int | bytes | None]) -> None:
        """Stores the Python code to run.

        Args:
            implementation: The code that answers a call.
        """
        self.implementation = implementation
        self.argtypes: list[type] | None = None
        self.restype: type | None = None

    def __call__(self, *arguments: bytes | int | ctypes.Array[ctypes.c_char] | None) -> int | bytes | None:
        """Runs the stored code.

        Args:
            arguments: The arguments of the C call.
        """
        return self.implementation(*arguments)


class FakeHandle:
    """Answers every call with one payload, return code or trap."""

    def __init__(
        self,
        payload: bytes = b"{}",
        return_codes: tuple[int, ...] = (),
        trap_code: int = 0,
        abi_version: int = cabi_harness.SUPPORTED_ABI_VERSION,
    ) -> None:
        """Prepares the functions of the C ABI.

        Args:
            payload: The bytes each call writes when they fit.
            return_codes: The codes the next calls return in place of a payload.
            trap_code: The trap code of every call that writes to a buffer.
            abi_version: The version the library reports.
        """
        self.payload = payload
        self.return_codes = list(return_codes)
        self.trap_code = trap_code
        self.last_trap_code = 0
        self.calls: list[tuple[str, tuple[bytes | int | None, ...]]] = []
        self.buffer_sizes: list[int] = []
        self.thread_events: list[str] = []

        self.blood_thread_enter = FakeFunction(self.enter_thread)
        self.blood_thread_leave = FakeFunction(self.leave_thread)
        self.blood_last_trap_code = FakeFunction(self.read_trap_code)
        self.blood_last_trap_msg = FakeFunction(self.read_trap_message)
        self.bloodpbi_abi_version = FakeFunction(abi_version.__int__)
        for function_name in cabi_harness.INPUT_COUNTS:
            setattr(self, function_name, FakeFunction(self.build_writer(function_name)))
        for function_name in cabi_harness.STREAM_SIGNATURES:
            setattr(self, function_name, FakeFunction(self.build_writer(function_name)))

    def enter_thread(self) -> int:
        """Records that a thread entered."""
        self.thread_events.append("enter")
        return 0

    def leave_thread(self) -> None:
        """Records that a thread left."""
        self.thread_events.append("leave")

    def read_trap_code(self) -> int:
        """Gives the trap code of the last call."""
        return self.last_trap_code

    def read_trap_message(self) -> bytes:
        """Gives the trap message."""
        return b"trap: out of bounds"

    def build_writer(self, function_name: str) -> Callable[..., int]:
        """Builds the code of one function that writes to a buffer.

        Args:
            function_name: The C symbol.
        """

        def write_payload(*arguments: bytes | int | ctypes.Array[ctypes.c_char] | None) -> int:
            """Writes the payload, or answers with a code.

            Args:
                arguments: The inputs, the output buffer and its size.
            """
            *inputs, buffer, buffer_bytes = arguments
            self.calls.append((function_name, tuple(inputs)))
            self.buffer_sizes.append(buffer_bytes)
            self.last_trap_code = self.trap_code
            if self.trap_code != 0:
                return 0
            if self.return_codes:
                return self.return_codes.pop(0)
            if len(self.payload) > buffer_bytes:
                return -(len(self.payload) + cabi_harness.RESIZE_OFFSET)

            ctypes.memmove(buffer, self.payload, len(self.payload))
            return len(self.payload)

        return write_payload


def open_fake(monkeypatch: pytest.MonkeyPatch, handle: FakeHandle, initial_buffer_bytes: int = 64) -> BloodPbiLibrary:
    """Opens the wrapper over a stand-in library.

    Args:
        monkeypatch: The pytest patcher.
        handle: The stand-in library.
        initial_buffer_bytes: The size of the first output buffer.
    """
    monkeypatch.setattr(cabi_harness.ctypes, "CDLL", FakeFunction(lambda _path: handle))
    return BloodPbiLibrary("libbloodpbi.so", initial_buffer_bytes)


def map_content(directory: Path, content: bytes, access: int) -> mmap.mmap:
    """Maps a file that holds the content.

    Args:
        directory: The folder to write the file to.
        content: The bytes of the file.
        access: The access mode of the mapping.
    """
    path = directory / "mapped.pbix"
    path.write_bytes(content)
    with path.open("rb") as file:
        return mmap.mmap(file.fileno(), 0, access=access)


def test_fitting_payload_needs_one_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """A payload as large as the buffer is read without a resize.

    Args:
        monkeypatch: The pytest patcher.
    """
    handle = FakeHandle(payload=b"\0" * 64)
    library = open_fake(monkeypatch, handle)

    assert library.inspect_bytes("a.pbit", "", b"data") == b"\0" * 64
    assert handle.buffer_sizes == [64]


@pytest.mark.parametrize(("payload_size", "initial_size"), [(2, 1), (65, 64), (1_000, 1), (300_000, 64)])
def test_large_payload_resizes_once(monkeypatch: pytest.MonkeyPatch, payload_size: int, initial_size: int) -> None:
    """The second buffer has exactly the size that the library asked for.

    Args:
        monkeypatch: The pytest patcher.
        payload_size: The size of the output.
        initial_size: The size of the first buffer.
    """
    payload = bytes(position % 251 for position in range(payload_size))
    handle = FakeHandle(payload=payload)
    library = open_fake(monkeypatch, handle, initial_size)

    assert library.export_ipc("a.pbit", "", b"data", "tables") == payload
    assert handle.buffer_sizes == [initial_size, payload_size]
    assert handle.calls[0] == handle.calls[1]


def test_empty_payload_gives_empty_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """An artifact without expressions gives no bytes.

    Args:
        monkeypatch: The pytest patcher.
    """
    library = open_fake(monkeypatch, FakeHandle(payload=b""))
    assert library.expressions_jsonl("a.pbit", "", b"data") == b""


def test_second_resize_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A library that keeps asking for room does not loop forever.

    Args:
        monkeypatch: The pytest patcher.
    """
    handle = FakeHandle(return_codes=(-1_100, -1_200, -1_300))
    library = open_fake(monkeypatch, handle)

    with pytest.raises(BloodPbiError, match="larger buffer again"):
        library.inspect_bytes("a.pbit", "", b"data")
    assert handle.buffer_sizes == [64, 100]


@pytest.mark.parametrize("return_code", [-1, -2, -3, -4, -5, -6, -999, -1_000, 65])
def test_refused_call_keeps_its_code(monkeypatch: pytest.MonkeyPatch, return_code: int) -> None:
    """An error code, or a size beyond the buffer, raises without a second call.

    Args:
        monkeypatch: The pytest patcher.
        return_code: The code the library returns.
    """
    handle = FakeHandle(return_codes=(return_code,))
    library = open_fake(monkeypatch, handle)

    with pytest.raises(BloodPbiError) as refused:
        library.audit_bytes("a.pbit", "", b"data")
    assert refused.value.return_code == return_code
    assert len(handle.calls) == 1


def test_trap_is_not_an_empty_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """A trap returns zero bytes, which must raise and not look like empty output.

    Args:
        monkeypatch: The pytest patcher.
    """
    library = open_fake(monkeypatch, FakeHandle(trap_code=9))
    with pytest.raises(BloodPbiTrapError, match="trap 9: trap: out of bounds"):
        library.inspect_bytes("a.pbit", "", b"data")


def test_arguments_follow_the_c_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every input becomes a pointer and a size, and an empty input becomes a null pointer.

    Args:
        monkeypatch: The pytest patcher.
    """
    handle = FakeHandle()
    library = open_fake(monkeypatch, handle)
    shared_arguments = (b"caf\xc3\xa9", 5, None, 0, b"data", 4)
    library.inspect_bytes("caf\N{LATIN SMALL LETTER E WITH ACUTE}", "", b"data")
    library.audit_bytes("a", "", b"")
    library.expressions_jsonl("a", "", b"")
    library.export_ipc("a", "pbit", b"d", "roles")
    library.export_parquet("a", "pbit", b"d", "roles")
    library.export_all_catalog("a", "pbit", b"d", "ipc")
    library.convert_tmdl_json("a", "", b"")
    library.convert_bim("a", "", b"")
    library.export_vpax("a", "", b"")
    library.diff_bytes("a", "pbix", b"before", "b", "pbit", b"after")
    library.rewrite_pbir_json(b"[]", b"{}")

    assert [name for name, _ in handle.calls] == list(cabi_harness.INPUT_COUNTS)
    assert handle.calls[0][1] == shared_arguments
    assert handle.calls[3][1] == (b"a", 1, b"pbit", 4, b"d", 1, b"roles", 5)
    assert handle.calls[5][1] == (b"a", 1, b"pbit", 4, b"d", 1, b"ipc", 3)
    assert handle.calls[9][1] == (b"a", 1, b"pbix", 4, b"before", 6, b"b", 1, b"pbit", 4, b"after", 5)
    assert handle.calls[10][1] == (b"[]", 2, b"{}", 2)
    for function_name, inputs in handle.calls:
        assert len(getattr(handle, function_name).argtypes) == len(inputs) + 2


@pytest.mark.parametrize(
    "build_source",
    [
        lambda _directory: LARGE_INPUT,
        lambda _directory: bytearray(LARGE_INPUT),
        lambda _directory: memoryview(LARGE_INPUT),
        lambda _directory: memoryview(bytearray(LARGE_INPUT)),
        lambda _directory: memoryview(b"head" + LARGE_INPUT + b"tail")[4:-4],
        lambda _directory: memoryview(bytearray(LARGE_INPUT)).cast("I"),
        lambda directory: map_content(directory, LARGE_INPUT, mmap.ACCESS_COPY),
        lambda directory: map_content(directory, LARGE_INPUT, mmap.ACCESS_READ),
    ],
    ids=[
        "bytes",
        "bytearray",
        "read-only-memoryview",
        "writable-memoryview",
        "memoryview-slice",
        "wide-memoryview",
        "copy-on-write-mmap",
        "read-only-mmap",
    ],
)
def test_input_is_not_copied(
    build_source: Callable[[Path], BinaryInput], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The library gets the address of the caller's own bytes for every accepted type.

    Args:
        build_source: The code that builds the input.
        monkeypatch: The pytest patcher.
        tmp_path: The folder of this test.
    """
    handle = FakeHandle()
    library = open_fake(monkeypatch, handle)
    source = build_source(tmp_path)

    tracemalloc.start()
    try:
        library.inspect_bytes("a.pbix", "", source)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    address, size = handle.calls[0][1][4:]
    assert peak_bytes < COPY_LIMIT_BYTES
    assert size == len(LARGE_INPUT)
    assert (address if isinstance(address, bytes) else ctypes.string_at(address, size)) == LARGE_INPUT


@pytest.mark.parametrize("source", [bytearray(), memoryview(b""), memoryview(bytearray())])
def test_empty_buffer_is_a_null_pointer(source: BinaryInput, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty buffer of any type is passed like empty bytes.

    Args:
        source: The empty input.
        monkeypatch: The pytest patcher.
    """
    handle = FakeHandle()
    open_fake(monkeypatch, handle).inspect_bytes("a", "", source)
    assert handle.calls[0][1] == (b"a", 1, None, 0, None, 0)


def test_memoryview_with_gaps_is_joined(monkeypatch: pytest.MonkeyPatch) -> None:
    """A memoryview that skips bytes is copied, because the library needs one block.

    Args:
        monkeypatch: The pytest patcher.
    """
    handle = FakeHandle()
    open_fake(monkeypatch, handle).inspect_bytes("a", "", memoryview(b"d-a-t-a-")[::2])
    assert handle.calls[0][1] == (b"a", 1, None, 0, b"data", 4)


def test_mapping_closes_after_a_refused_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An error that is still held does not keep the mapping open.

    Args:
        monkeypatch: The pytest patcher.
        tmp_path: The folder of this test.
    """
    library = open_fake(monkeypatch, FakeHandle(return_codes=(-2,)))
    mapping = map_content(tmp_path, b"data", mmap.ACCESS_COPY)

    with pytest.raises(BloodPbiError) as refused:
        library.inspect_bytes("a.pbix", "", mapping)
    mapping.close()

    assert refused.value.return_code == -2
    assert mapping.closed


def test_buffer_keeps_its_size_during_a_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bytearray cannot grow while the library reads it, and can grow again afterwards.

    Args:
        monkeypatch: The pytest patcher.
    """
    handle = FakeHandle()
    library = open_fake(monkeypatch, handle)
    source = bytearray(b"data")
    messages: list[str] = []

    def grow_source(*_arguments: bytes | int | ctypes.Array[ctypes.c_char] | None) -> int:
        """Tries to grow the input in the middle of the call.

        Args:
            _arguments: The arguments of the C call.
        """
        with pytest.raises(BufferError) as refused:
            source.append(0)
        messages.append(str(refused.value))
        return 0

    handle.bloodpbi_inspect_bytes_into.implementation = grow_source
    library.inspect_bytes("a.pbix", "", source)
    source.append(0)

    assert len(messages) == 1
    assert source == b"data\0"


def test_close_leaves_the_thread_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Closing twice releases the thread once, and a closed library refuses calls.

    Args:
        monkeypatch: The pytest patcher.
    """
    handle = FakeHandle()
    with open_fake(monkeypatch, handle) as library:
        assert library.abi_version() == 1
    library.close()

    assert handle.thread_events == ["enter", "leave"]
    with pytest.raises(BloodPbiError, match="closed"):
        library.inspect_bytes("a.pbit", "", b"data")


def test_other_abi_version_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A library with another ABI version is closed again.

    Args:
        monkeypatch: The pytest patcher.
    """
    handle = FakeHandle(abi_version=2)
    with pytest.raises(BloodPbiError, match="ABI version 2"):
        open_fake(monkeypatch, handle)
    assert handle.thread_events == ["enter", "leave"]


def test_other_thread_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A library object works only on the thread that opened it.

    Args:
        monkeypatch: The pytest patcher.
    """
    library = open_fake(monkeypatch, FakeHandle())
    messages: list[str] = []

    def call_from_thread() -> None:
        """Records why the call was refused."""
        with pytest.raises(BloodPbiError) as refused:
            library.inspect_bytes("a.pbit", "", b"data")
        messages.append(str(refused.value))

    thread = threading.Thread(target=call_from_thread)
    thread.start()
    thread.join()
    assert messages == ["the library was opened on another thread"]


@pytest.fixture(scope="module")
def rows_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Writes a DataModel with rows of every type.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
    """
    path = tmp_path_factory.mktemp("rows") / "Rows.abf"
    path.write_bytes(fixture_builders.build_abf(fixture_builders.build_rows_model(ROW_COUNT)))
    return path


def test_header_and_module_declare_the_same_symbols(library: BloodPbiLibrary, webassembly_path: Path) -> None:
    """The C header, the harness and the WebAssembly module agree on every exported function.

    Args:
        library: The open library.
        webassembly_path: The WebAssembly module.
    """
    header = cabi_harness.HEADER_PATH.read_text(encoding="utf-8")
    parameter_counts = {
        name: 0 if parameters == "void" else parameters.count(",") + 1
        for name, parameters in re.findall(r"^extern \w+ (bloodpbi_\w+)\((.*)\);$", header, re.MULTILINE)
    }
    sections = dict(read_webassembly_sections(webassembly_path.read_bytes()))
    module_symbols = {name for name in read_function_exports(sections[EXPORT_SECTION]) if name.startswith("bloodpbi_")}

    assert set(parameter_counts) == module_symbols == ABI_SYMBOLS
    assert read_variable_integer(sections.get(IMPORT_SECTION, b"\0"), 0)[0] == 0
    assert parameter_counts == {name: len(getattr(library._handle, name).argtypes) for name in ABI_SYMBOLS}
    assert library.abi_version() == 1


def test_closed_handles_are_refused(library: BloodPbiLibrary, rows_path: Path) -> None:
    """Every function refuses a handle that was never given or is closed, without a trap.

    Args:
        library: The open library.
        rows_path: The DataModel with rows.
    """
    data = rows_path.read_bytes()
    closed_handle = library.open_table_stream("Rows.abf", "", data, ROWS_TABLE_NAME)
    library.close_table_stream(closed_handle)

    for handle in (*CLOSED_HANDLES, closed_handle):
        calls = (
            lambda handle=handle: library.close_table_stream(handle),
            lambda handle=handle: library.table_stream_row_count(handle),
            lambda handle=handle: library.table_stream_schema_ipc(handle),
            lambda handle=handle: library.table_stream_next(handle, data),
        )
        for call in calls:
            with pytest.raises(BloodPbiError) as refused:
                call()
            assert refused.value.return_code == -1
            assert not isinstance(refused.value, BloodPbiTrapError)


def test_input_of_another_size_is_refused(library: BloodPbiLibrary, rows_path: Path) -> None:
    """A read with other bytes than the stream was opened with fails, and the stream goes on.

    Args:
        library: The open library.
        rows_path: The DataModel with rows.
    """
    data = rows_path.read_bytes()
    handle = library.open_table_stream("Rows.abf", "", data, ROWS_TABLE_NAME)
    with pytest.raises(BloodPbiError) as refused:
        library.table_stream_next(handle, data[:-1])

    assert refused.value.return_code == -1
    assert read_ipc(library.table_stream_next(handle, data)).num_rows == ROW_COUNT
    library.close_table_stream(handle)


@pytest.mark.parametrize("stream_format", STREAM_FORMATS)
def test_small_buffer_keeps_every_row(stream_format: str, library: BloodPbiLibrary, rows_path: Path) -> None:
    """Chunks that need a second call with a larger buffer are the same, and none is lost or repeated.

    Args:
        stream_format: The content of the chunks.
        library: The open library.
        rows_path: The DataModel with rows.
    """
    options = {"stream_format": stream_format, "batch_rows": 7}
    with TableStream(library, rows_path, ROWS_TABLE_NAME, **options) as stream:
        expected = list(stream)
    with (
        BloodPbiLibrary(library.library_path, initial_buffer_bytes=16) as small_library,
        TableStream(small_library, rows_path, ROWS_TABLE_NAME, **options) as stream,
    ):
        chunks = list(stream)

    assert chunks == expected
    if stream_format == "ipc_batches":
        keys = [key for chunk in chunks for key in read_ipc(chunk)["Key"].to_pylist()]
        assert keys == fixture_builders.build_row_values(ROW_COUNT)["Key"]


@pytest.mark.parametrize(
    ("table_name", "columns", "stream_format", "return_code"),
    [
        (ROWS_TABLE_NAME, None, "csv", -1),
        (ROWS_TABLE_NAME, [], "ipc", -1),
        ("Nowhere", None, "ipc", -3),
        (ROWS_TABLE_NAME, ["Key", "Gone"], "ipc", -6),
    ],
)
def test_refused_stream_closes_its_mapping(
    table_name: str,
    columns: list[str] | None,
    stream_format: str,
    return_code: int,
    library: BloodPbiLibrary,
    rows_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stream that cannot be opened keeps no mapped file, also while its error is held.

    Args:
        table_name: The table to ask for.
        columns: The columns to ask for.
        stream_format: The format to ask for.
        return_code: The code of the refusal.
        library: The open library.
        rows_path: The DataModel with rows.
        monkeypatch: The pytest patcher.
    """
    mappings = record_mappings(monkeypatch)
    with pytest.raises(BloodPbiError) as refused:
        TableStream(library, rows_path, table_name, columns=columns, stream_format=stream_format)

    assert refused.value.return_code == return_code
    assert [mapping.closed for mapping in mappings] == [True]


def record_mappings(monkeypatch: pytest.MonkeyPatch) -> list[mmap.mmap]:
    """Lists every file that the harness maps from now on.

    Args:
        monkeypatch: The pytest patcher.
    """
    mappings: list[mmap.mmap] = []
    create_mapping = mmap.mmap

    class RecordedMapping(create_mapping):
        """A mapping that adds itself to the list."""

        def __init__(self, *arguments: int, **options: int) -> None:
            """Records the mapping.

            Args:
                arguments: The file and the size.
                options: The access mode.
            """
            super().__init__()
            mappings.append(self)

    monkeypatch.setattr(cabi_harness.mmap, "mmap", RecordedMapping)
    return mappings


def test_early_break_closes_the_mapping(
    library: BloodPbiLibrary, rows_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stream that is left halfway releases its handle and its file, and closing it again does nothing.

    Args:
        library: The open library.
        rows_path: The DataModel with rows.
        monkeypatch: The pytest patcher.
    """
    mappings = record_mappings(monkeypatch)
    with TableStream(library, rows_path, ROWS_TABLE_NAME, batch_rows=7) as stream:
        handle = stream._handle
        assert next(stream)
        assert [mapping.closed for mapping in mappings] == [False]
        with pytest.raises(BufferError):
            mappings[0].close()

    stream.close()
    assert [mapping.closed for mapping in mappings] == [True]
    with pytest.raises(BloodPbiError, match="stream is closed"):
        next(stream)
    with pytest.raises(BloodPbiError) as refused:
        library.close_table_stream(handle)
    assert refused.value.return_code == -1


def test_stream_outlives_its_library(library: BloodPbiLibrary, rows_path: Path) -> None:
    """A stream can still release its file after the library was closed.

    Args:
        library: The open library.
        rows_path: The DataModel with rows.
    """
    with BloodPbiLibrary(library.library_path) as other_library:
        stream = TableStream(other_library, rows_path, ROWS_TABLE_NAME)
    stream.close()
    with pytest.raises(BloodPbiError, match="stream is closed"):
        stream.schema_ipc()


@pytest.mark.parametrize("kind", ["pbit", "pbip"])
def test_artifact_without_a_data_model_has_no_rows(
    kind: str, artifact_paths: dict[str, Path], library: BloodPbiLibrary
) -> None:
    """A template and a project hold a model but store no rows.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    with pytest.raises(BloodPbiError) as refused:
        TableStream(library, artifact_paths[kind], "Sales")
    assert refused.value.return_code == -5


def test_empty_table_keeps_its_columns(library: BloodPbiLibrary, rows_path: Path) -> None:
    """A table without rows gives no batch, and its schema has every column.

    Args:
        library: The open library.
        rows_path: The DataModel with rows.
    """
    with TableStream(library, rows_path, EMPTY_TABLE_NAME) as stream:
        schema = read_ipc(stream.schema_ipc()).schema
        assert stream.row_count == 0
        assert list(stream) == []
    assert schema.names == list(fixture_builders.build_row_values(0))
    assert all(field.nullable for field in schema)


def write_project(root: Path) -> Path:
    """Writes a project whose report names a model of another name.

    Args:
        root: The folder to write to.
    """
    files = {
        "Sales.pbip": '\N{ZERO WIDTH NO-BREAK SPACE}{"artifacts": [{"report": {"path": "Store Report.Report"}}]}',
        "Store Report.Report/.platform": "{}",
        "Store Report.Report/.pbi/localSettings.json": "{}",
        "Store Report.Report/definition.pbir": '{"datasetReference": {"byPath": {"path": "../Shared.SemanticModel"}}}',
        "Store Report.Report/definition/report.json": "{}",
        "Shared.SemanticModel/definition/model.tmdl": "model Model\n",
        "Shared.SemanticModel/.pbi/cache.abf": "cache",
        "Other.SemanticModel/definition/model.tmdl": "model Other\n",
        "Old.pbix": "archive",
    }
    for relative_path, text in files.items():
        file_path = root / relative_path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(text, encoding="utf-8", newline="\n")
    return root / "Sales.pbip"


def frame_tables(contents: dict[str, bytes]) -> bytes:
    """Encodes tables the way the library writes a batch export.

    Args:
        contents: The content of each table by table name.
    """
    return b"".join(len(content).to_bytes(8, "little") + content for content in contents.values())


def build_table_contents() -> dict[str, bytes]:
    """Builds distinct content for each catalog table, with one empty table."""
    return {name: name.encode() * index for index, name in enumerate(cabi_harness.CATALOG_TABLE_NAMES)}


def read_entry_paths(data: bytes) -> list[str]:
    """Lists the paths of a files_json document.

    Args:
        data: The document.
    """
    return [entry["path"] for entry in json.loads(data)]


def test_other_sources_are_loaded(tmp_path: Path) -> None:
    """An empty file, a folder and a .pbip file cannot be mapped and are loaded as bytes.

    Args:
        tmp_path: The folder of this test.
    """
    project_path = write_project(tmp_path / "project")
    empty_path = tmp_path / "Empty.pbix"
    empty_path.touch()

    for path in (empty_path, project_path, project_path.parent):
        with open_artifact(path) as artifact:
            assert artifact == load_artifact(path)
            assert isinstance(artifact.data, bytes)

    with pytest.raises(FileNotFoundError), open_artifact(tmp_path / "Missing.pbix"):
        pass


def test_project_file_follows_its_references(tmp_path: Path) -> None:
    """A .pbip file loads the report and the model it names, without caches or other models.

    Args:
        tmp_path: The folder of this test.
    """
    artifact = load_artifact(write_project(tmp_path))
    entries = {entry["path"]: base64.b64decode(entry["base64"]) for entry in json.loads(artifact.data)}

    assert (artifact.name, artifact.kind_hint) == ("Sales.pbip", FILES_JSON_KIND)
    assert sorted(entries) == [
        "Sales.pbip",
        "Shared.SemanticModel/definition/model.tmdl",
        "Store Report.Report/.platform",
        "Store Report.Report/definition.pbir",
        "Store Report.Report/definition/report.json",
    ]
    assert entries["Shared.SemanticModel/definition/model.tmdl"] == b"model Model\n"


def test_project_file_works_from_its_own_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A bare relative file name finds the same files as a full path.

    Args:
        tmp_path: The folder of this test.
        monkeypatch: The pytest patcher.
    """
    expected = load_artifact(write_project(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert load_artifact("Sales.pbip") == expected


def test_project_reference_stays_in_its_folder(tmp_path: Path) -> None:
    """A reference to a folder outside the project is not read.

    Args:
        tmp_path: The folder of this test.
    """
    outside_path = tmp_path / "outside" / "secret.txt"
    outside_path.parent.mkdir()
    outside_path.write_text("secret", encoding="utf-8")
    project_path = tmp_path / "project" / "Sales.pbip"
    project_path.parent.mkdir()
    project_path.write_text('{"artifacts": [{"report": {"path": "../outside"}}]}', encoding="utf-8")

    assert read_entry_paths(load_artifact(project_path).data) == ["Sales.pbip"]


def test_folder_loads_every_project_file(tmp_path: Path) -> None:
    """A folder gives all files except hidden folders and .pbix files.

    Args:
        tmp_path: The folder of this test.
    """
    write_project(tmp_path)
    artifact = load_artifact(tmp_path)

    assert artifact.name == tmp_path.name
    assert read_entry_paths(artifact.data) == [
        "Other.SemanticModel/definition/model.tmdl",
        "Sales.pbip",
        "Shared.SemanticModel/definition/model.tmdl",
        "Store Report.Report/.platform",
        "Store Report.Report/definition/report.json",
        "Store Report.Report/definition.pbir",
    ]


def test_folder_without_files_is_refused(tmp_path: Path) -> None:
    """An empty folder is an error.

    Args:
        tmp_path: The folder of this test.
    """
    with pytest.raises(FileNotFoundError, match="no Power BI project files"):
        load_artifact(tmp_path)


def test_batch_export_is_split_by_table() -> None:
    """Each table gets its own content in catalog order, also when a table is empty."""
    contents = build_table_contents()
    tables = split_catalog(frame_tables(contents))

    assert list(tables) == list(contents)
    assert {table_name: bytes(content) for table_name, content in tables.items()} == contents


@pytest.mark.parametrize("removed_bytes", [1, 131, 140])
def test_short_batch_export_is_refused(removed_bytes: int) -> None:
    """Output that ends inside a content or a size is an error.

    Args:
        removed_bytes: The number of bytes missing at the end.
    """
    framed_tables = frame_tables(build_table_contents())
    with pytest.raises(BloodPbiError, match="ends inside the table"):
        split_catalog(framed_tables[:-removed_bytes])


def test_long_batch_export_is_refused() -> None:
    """Output after the last known table is an error."""
    with pytest.raises(BloodPbiError, match="more than the known catalog tables"):
        split_catalog(frame_tables(build_table_contents()) + bytes(8))


def test_model_session_streams_multiple_tables_and_resizes_buffers(
    library: BloodPbiLibrary, rows_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ModelSession maps once, lists tables, handles small buffers and refuses closed handles.

    Args:
        library: The open library.
        rows_path: The DataModel with rows.
        monkeypatch: The pytest patcher.
    """
    mappings = record_mappings(monkeypatch)
    with ModelSession(library, rows_path) as session:
        handle = session._handle
        assert session.tables() == [ROWS_TABLE_NAME, EMPTY_TABLE_NAME]
        assert [mapping.closed for mapping in mappings] == [False]

        with pytest.raises(BloodPbiError) as no_table:
            session.schema_ipc()
        assert no_table.value.return_code == -1

        expected_rows = session.read_table(ROWS_TABLE_NAME, stream_format="ipc", batch_rows=7)
        expected_empty = session.read_table(EMPTY_TABLE_NAME, stream_format="parquet", batch_rows=7)
        schema = read_ipc(session.schema_ipc()).schema
        assert schema.names == list(fixture_builders.build_row_values(0))

    assert [mapping.closed for mapping in mappings] == [True]
    with pytest.raises(BloodPbiError, match="model session is closed"):
        session.tables()
    with pytest.raises(BloodPbiError) as refused:
        library.close_model(handle)
    assert refused.value.return_code == -1

    with (
        BloodPbiLibrary(library.library_path, initial_buffer_bytes=16) as small_library,
        ModelSession(small_library, rows_path) as small_session,
    ):
        assert small_session.tables() == [ROWS_TABLE_NAME, EMPTY_TABLE_NAME]
        assert small_session.read_table(ROWS_TABLE_NAME, stream_format="ipc", batch_rows=7) == expected_rows
        assert small_session.read_table(EMPTY_TABLE_NAME, stream_format="parquet", batch_rows=7) == expected_empty


def test_a_missing_binary_fails_only_on_a_ci_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test without its binary is skipped on a developer machine and fails in CI.

    Args:
        monkeypatch: The pytest patcher of environment variables.
    """
    monkeypatch.delenv("CI", raising=False)
    with pytest.raises(pytest.skip.Exception, match="not built"):
        conftest.report_missing_binary("not built")

    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="not built"):
        conftest.report_missing_binary("not built")
