"""Calls the C ABI of build/libbloodpbi.so (or .dylib/.dll) for tests, with borrowed inputs."""

from __future__ import annotations

import base64
import ctypes
import json
import mmap
import os
import sys
import threading
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self, TypeAlias

BinaryInput: TypeAlias = bytes | bytearray | memoryview | mmap.mmap
ArtifactSource: TypeAlias = BinaryInput | str | os.PathLike[str]

BUILD_DIRECTORY = Path(__file__).resolve().parents[1] / "build"
HEADER_PATH = BUILD_DIRECTORY / "bloodpbi.h"
SUPPORTED_ABI_VERSION = 1
RESIZE_OFFSET = 1000
DEFAULT_BUFFER_BYTES = 1_048_576
MAXIMUM_CALL_ATTEMPTS = 2

CATALOG_TABLE_NAMES = (
    "tables",
    "columns",
    "measures",
    "relationships",
    "partitions",
    "roles",
    "mashup_queries",
    "pages",
    "visuals",
    "field_refs",
    "storage_footprints",
    "audit_findings",
    "expressions",
)
FILES_JSON_KIND = "files_json"
ARCHIVE_SUFFIXES = (".pbix", ".pbit")
PROJECT_SUFFIX = ".pbip"
TABLE_SIZE_BYTES = 8
DEFAULT_BATCH_ROWS = 65_536

INPUT_COUNTS = {
    "bloodpbi_inspect_bytes_into": 3,
    "bloodpbi_audit_bytes_into": 3,
    "bloodpbi_expressions_jsonl_into": 3,
    "bloodpbi_export_ipc_into": 4,
    "bloodpbi_export_parquet_into": 4,
    "bloodpbi_export_all_catalog_into": 4,
    "bloodpbi_convert_tmdl_json_into": 3,
    "bloodpbi_convert_bim_into": 3,
    "bloodpbi_export_vpax_into": 3,
    "bloodpbi_diff_bytes_into": 6,
    "bloodpbi_rewrite_pbir_json_into": 2,
}

ERROR_MESSAGES = {
    -1: "the name, kind hint or file format is not valid",
    -2: "the input could not be decoded",
    -3: "the table is unknown",
    -4: "the table could not be exported",
    -5: "the artifact has no semantic model",
    -6: "the table column is unknown",
}

HANDLE_BYTES = 8
BUFFER_TYPES = (ctypes.c_void_p, ctypes.c_size_t)
STREAM_SIGNATURES = {
    "bloodpbi_table_stream_open": ((*BUFFER_TYPES * 6, ctypes.c_uint64, *BUFFER_TYPES), ctypes.c_int64),
    "bloodpbi_table_stream_row_count": ((ctypes.c_uint64,), ctypes.c_int64),
    "bloodpbi_table_stream_schema_ipc_into": ((ctypes.c_uint64, *BUFFER_TYPES), ctypes.c_int64),
    "bloodpbi_table_stream_next_into": ((ctypes.c_uint64, *BUFFER_TYPES * 2), ctypes.c_int64),
    "bloodpbi_table_stream_close": ((ctypes.c_uint64,), ctypes.c_int32),
    "bloodpbi_model_open": ((*BUFFER_TYPES * 4,), ctypes.c_int64),
    "bloodpbi_model_tables_json_into": ((ctypes.c_uint64, *BUFFER_TYPES), ctypes.c_int64),
    "bloodpbi_model_open_table": ((ctypes.c_uint64, *BUFFER_TYPES * 4, ctypes.c_uint64), ctypes.c_int64),
    "bloodpbi_model_schema_ipc_into": ((ctypes.c_uint64, *BUFFER_TYPES), ctypes.c_int64),
    "bloodpbi_model_next_into": ((ctypes.c_uint64, *BUFFER_TYPES * 2), ctypes.c_int64),
    "bloodpbi_model_close": ((ctypes.c_uint64,), ctypes.c_int32),
    "bloodpbi_catalog_arrow_stream_open": ((*BUFFER_TYPES * 4, ctypes.c_void_p), ctypes.c_int64),
    "bloodpbi_table_arrow_stream_open": ((*BUFFER_TYPES * 5, ctypes.c_uint64, ctypes.c_void_p), ctypes.c_int64),
    "bloodpbi_model_arrow_stream_open": (
        (ctypes.c_uint64, *BUFFER_TYPES * 3, ctypes.c_uint64, ctypes.c_void_p),
        ctypes.c_int64,
    ),
}


class RawArrowArrayStream(ctypes.Structure):
    """The Apache Arrow C Stream Interface ArrowArrayStream structure."""

    _fields_ = (
        ("get_schema", ctypes.c_void_p),
        ("get_next", ctypes.c_void_p),
        ("get_last_error", ctypes.c_void_p),
        ("release", ctypes.c_void_p),
        ("private_data", ctypes.c_void_p),
    )


RELEASE_STREAM_FUNC = ctypes.CFUNCTYPE(None, ctypes.POINTER(RawArrowArrayStream))


class BufferView(ctypes.Structure):
    """The Py_buffer structure of the Python stable ABI."""

    _fields_ = (
        ("address", ctypes.c_void_p),
        ("owner", ctypes.c_void_p),
        ("size", ctypes.c_ssize_t),
        ("item_size", ctypes.c_ssize_t),
        ("is_read_only", ctypes.c_int),
        ("dimension_count", ctypes.c_int),
        ("format", ctypes.c_void_p),
        ("shape", ctypes.c_void_p),
        ("strides", ctypes.c_void_p),
        ("suboffsets", ctypes.c_void_p),
        ("internal", ctypes.c_void_p),
    )


SIMPLE_BUFFER_REQUEST = 0
acquire_buffer = ctypes.PYFUNCTYPE(ctypes.c_int, ctypes.py_object, ctypes.POINTER(BufferView), ctypes.c_int)(
    ("PyObject_GetBuffer", ctypes.pythonapi)
)
release_buffer = ctypes.PYFUNCTYPE(None, ctypes.POINTER(BufferView))(("PyBuffer_Release", ctypes.pythonapi))


class BloodPbiError(RuntimeError):
    """A call that the library refused."""

    def __init__(self, message: str, return_code: int | None = None) -> None:
        """Stores the message and the return code.

        Args:
            message: What went wrong.
            return_code: The negative code the library returned, or None when no call returned one.
        """
        super().__init__(message)
        self.return_code = return_code


class BloodPbiTrapError(BloodPbiError):
    """A call that stopped on a runtime trap inside the library."""


def default_library_name() -> str:
    """Returns the default shared library filename for the current host platform."""
    if sys.platform == "win32":
        return "bloodpbi.dll"
    if sys.platform == "darwin":
        return "libbloodpbi.dylib"
    return "libbloodpbi.so"


def find_library() -> Path:
    """Finds the library that just cabi builds."""
    library_path = BUILD_DIRECTORY / default_library_name()
    if not library_path.is_file():
        raise FileNotFoundError("Run just cabi to build the shared library.")
    return library_path


class BloodPbiLibrary:
    """One loaded library, for use on the thread that opened it."""

    def __init__(
        self,
        library_path: str | os.PathLike[str] | None = None,
        initial_buffer_bytes: int = DEFAULT_BUFFER_BYTES,
    ) -> None:
        """Loads the library, registers the current thread and checks the ABI version.

        Args:
            library_path: The shared library to load, or None for the one in the build folder.
            initial_buffer_bytes: The size of the first output buffer of each call.
        """
        self.library_path = find_library() if library_path is None else Path(library_path)
        self._initial_buffer_bytes = max(initial_buffer_bytes, 1)
        self._thread_identifier = threading.get_ident()
        self._handle = ctypes.CDLL(str(self.library_path))
        self._declare_functions()

        enter_code = self._handle.blood_thread_enter()
        if enter_code != 0:
            raise BloodPbiError(f"blood_thread_enter returned {enter_code}", enter_code)

        self._is_open = True
        try:
            abi_version = self.abi_version()
            if abi_version != SUPPORTED_ABI_VERSION:
                raise BloodPbiError(
                    f"{self.library_path} has ABI version {abi_version}, but {SUPPORTED_ABI_VERSION} is needed"
                )
        except BloodPbiError:
            self.close()
            raise

    def __enter__(self) -> Self:
        """Gives the open library to a with block."""
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Closes the library at the end of a with block.

        Args:
            exception_type: The type of the exception that ended the block, if any.
            exception: The exception that ended the block, if any.
            traceback: The traceback of that exception, if any.
        """
        self.close()

    def close(self) -> None:
        """Releases the current thread. A second call does nothing."""
        if not self._is_open:
            return

        self._require_owner_thread()
        self._is_open = False
        self._handle.blood_thread_leave()

    @property
    def is_open(self) -> bool:
        """Whether the library still accepts calls."""
        return self._is_open

    def abi_version(self) -> int:
        """Reads the ABI version of the library."""
        self._require_open()
        abi_version = self._handle.bloodpbi_abi_version()
        self._raise_on_trap("bloodpbi_abi_version")
        return abi_version

    def inspect_bytes(self, name: str, kind_hint: str, data: BinaryInput) -> bytes:
        """Decodes an artifact to JSON.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
        """
        return self._call_into("bloodpbi_inspect_bytes_into", encode_text(name), encode_text(kind_hint), data)

    def audit_bytes(self, name: str, kind_hint: str, data: BinaryInput) -> bytes:
        """Audits an artifact and encodes the report as JSON.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
        """
        return self._call_into("bloodpbi_audit_bytes_into", encode_text(name), encode_text(kind_hint), data)

    def expressions_jsonl(self, name: str, kind_hint: str, data: BinaryInput) -> bytes:
        """Extracts the expressions of an artifact as JSON Lines.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
        """
        return self._call_into("bloodpbi_expressions_jsonl_into", encode_text(name), encode_text(kind_hint), data)

    def export_ipc(self, name: str, kind_hint: str, data: BinaryInput, table_name: str) -> bytes:
        """Encodes one catalog table as an Arrow IPC stream.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
            table_name: One of the catalog table names.
        """
        return self._call_into(
            "bloodpbi_export_ipc_into",
            encode_text(name),
            encode_text(kind_hint),
            data,
            encode_text(table_name),
        )

    def export_parquet(self, name: str, kind_hint: str, data: BinaryInput, table_name: str) -> bytes:
        """Encodes one catalog table as a Parquet file.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
            table_name: One of the catalog table names.
        """
        return self._call_into(
            "bloodpbi_export_parquet_into",
            encode_text(name),
            encode_text(kind_hint),
            data,
            encode_text(table_name),
        )

    def export_all_catalog(self, name: str, kind_hint: str, data: BinaryInput, file_format: str) -> bytes:
        """Encodes every catalog table, each one after its size as a little-endian 64-bit integer.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
            file_format: The format of the tables, ipc or parquet.
        """
        return self._call_into(
            "bloodpbi_export_all_catalog_into",
            encode_text(name),
            encode_text(kind_hint),
            data,
            encode_text(file_format),
        )

    def convert_tmdl_json(self, name: str, kind_hint: str, data: BinaryInput) -> bytes:
        """Converts the semantic model of an artifact to a JSON list of TMDL files.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
        """
        return self._call_into("bloodpbi_convert_tmdl_json_into", encode_text(name), encode_text(kind_hint), data)

    def convert_bim(self, name: str, kind_hint: str, data: BinaryInput) -> bytes:
        """Converts the semantic model of an artifact to a canonical TMSL model.bim JSON document.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
        """
        return self._call_into("bloodpbi_convert_bim_into", encode_text(name), encode_text(kind_hint), data)

    def export_vpax(self, name: str, kind_hint: str, data: BinaryInput) -> bytes:
        """Exports the semantic model and storage footprints of an artifact as a .vpax archive.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
        """
        return self._call_into("bloodpbi_export_vpax_into", encode_text(name), encode_text(kind_hint), data)

    def diff_bytes(
        self,
        before_name: str,
        before_kind_hint: str,
        before_data: BinaryInput,
        after_name: str,
        after_kind_hint: str,
        after_data: BinaryInput,
    ) -> bytes:
        """Compares two artifacts and encodes the differences as JSON.

        Args:
            before_name: The name of the first artifact.
            before_kind_hint: The kind of the first artifact, or an empty string to detect it.
            before_data: The bytes of the first artifact.
            after_name: The name of the second artifact.
            after_kind_hint: The kind of the second artifact, or an empty string to detect it.
            after_data: The bytes of the second artifact.
        """
        return self._call_into(
            "bloodpbi_diff_bytes_into",
            encode_text(before_name),
            encode_text(before_kind_hint),
            before_data,
            encode_text(after_name),
            encode_text(after_kind_hint),
            after_data,
        )

    def rewrite_pbir_json(self, files_json: BinaryInput, map_json: BinaryInput) -> bytes:
        """Rewrites a PBIR report JSON file list using a JSON rename map.

        Args:
            files_json: UTF-8 JSON array of VirtualFile entries holding the PBIR report.
            map_json: UTF-8 or UTF-16LE JSON rewrite mapping document.
        """
        return self._call_into("bloodpbi_rewrite_pbir_json_into", files_json, map_json)

    def open_table_stream(
        self,
        name: str,
        kind_hint: str,
        data: BinaryInput,
        table_name: str,
        columns_json: str = "",
        stream_format: str = "ipc_batches",
        batch_rows: int = 0,
    ) -> int:
        """Opens the rows of one table and gives the handle of the stream.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, or an empty string to detect it.
            data: The bytes of the artifact, which every read of the stream needs again.
            table_name: The table of the semantic model.
            columns_json: A JSON list of column names, or an empty string for every column.
            stream_format: The content of the chunks: ipc, parquet, ipc_batches or parquet_batches.
            batch_rows: The most rows of a chunk, or 0 for the default of the library.
        """
        inputs = (
            encode_text(name),
            encode_text(kind_hint),
            data,
            encode_text(table_name),
            encode_text(columns_json),
            encode_text(stream_format),
        )
        function_name = "bloodpbi_table_stream_open"
        self._require_open()
        function = getattr(self._handle, function_name)
        handle_buffer = ctypes.create_string_buffer(HANDLE_BYTES)

        with borrow_inputs(inputs) as arguments:
            return_code = function(*arguments, batch_rows, handle_buffer, HANDLE_BYTES)
        self._raise_on_trap(function_name)

        if return_code != HANDLE_BYTES:
            raise build_error(function_name, return_code)
        return int.from_bytes(handle_buffer.raw, "little")

    def table_stream_row_count(self, handle: int) -> int:
        """Counts the rows of the whole table of a stream.

        Args:
            handle: The handle of an open stream.
        """
        function_name = "bloodpbi_table_stream_row_count"
        self._require_open()
        row_count = getattr(self._handle, function_name)(handle)
        self._raise_on_trap(function_name)

        if row_count < 0:
            raise build_error(function_name, row_count)
        return row_count

    def table_stream_schema_ipc(self, handle: int) -> bytes:
        """Encodes the columns of a stream as an Arrow IPC stream without rows.

        Args:
            handle: The handle of an open stream.
        """
        return self._fill_buffer("bloodpbi_table_stream_schema_ipc_into", [handle])

    def table_stream_next(self, handle: int, data: BinaryInput) -> bytes:
        """Reads the next chunk of a stream, which is empty at the end.

        Args:
            handle: The handle of an open stream.
            data: The same bytes that the stream was opened with.
        """
        self._require_open()
        with borrow_inputs((data,)) as arguments:
            return self._fill_buffer("bloodpbi_table_stream_next_into", [handle, *arguments])

    def close_table_stream(self, handle: int) -> None:
        """Closes a stream and refuses a handle that is not open.

        Args:
            handle: The handle of an open stream.
        """
        function_name = "bloodpbi_table_stream_close"
        self._require_open()
        return_code = getattr(self._handle, function_name)(handle)
        self._raise_on_trap(function_name)

        if return_code != 0:
            raise build_error(function_name, return_code)

    def open_model(self, name: str, kind_hint: str, data: BinaryInput) -> int:
        """Opens a DataModel once and returns a session handle shared across table reads.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, or an empty string to detect it.
            data: The bytes of the artifact, which later table calls borrow again.
        """
        inputs = (encode_text(name), encode_text(kind_hint), data)
        function_name = "bloodpbi_model_open"
        self._require_open()
        function = getattr(self._handle, function_name)
        handle_buffer = ctypes.create_string_buffer(HANDLE_BYTES)

        with borrow_inputs(inputs) as arguments:
            return_code = function(*arguments, handle_buffer, HANDLE_BYTES)
        self._raise_on_trap(function_name)

        if return_code != HANDLE_BYTES:
            raise build_error(function_name, return_code)
        return int.from_bytes(handle_buffer.raw, "little")

    def model_tables_json(self, handle: int) -> bytes:
        """Reads the JSON array of visible data-bearing table names in ABF offset order.

        Args:
            handle: The handle of an open model session.
        """
        return self._fill_buffer("bloodpbi_model_tables_json_into", [handle])

    def model_open_table(
        self,
        handle: int,
        data: BinaryInput,
        table_name: str,
        columns_json: str = "",
        stream_format: str = "ipc",
        batch_rows: int = 0,
    ) -> int:
        """Opens one table on an existing model session and returns its row count.

        Args:
            handle: The handle of an open model session.
            data: The same bytes that the model session was opened with.
            table_name: The table of the semantic model.
            columns_json: A JSON list of column names, or an empty string for every column.
            stream_format: The content of the chunks: ipc, parquet, ipc_batches or parquet_batches.
            batch_rows: The most rows of a chunk, or 0 for the default of the library.
        """
        inputs = (data, encode_text(table_name), encode_text(columns_json), encode_text(stream_format))
        function_name = "bloodpbi_model_open_table"
        self._require_open()
        function = getattr(self._handle, function_name)

        with borrow_inputs(inputs) as arguments:
            row_count = function(handle, *arguments, batch_rows)
        self._raise_on_trap(function_name)

        if row_count < 0:
            raise build_error(function_name, row_count)
        return row_count

    def model_schema_ipc(self, handle: int) -> bytes:
        """Encodes the active table schema of a model session as an Arrow IPC stream without rows.

        Args:
            handle: The handle of an open model session with an active table.
        """
        return self._fill_buffer("bloodpbi_model_schema_ipc_into", [handle])

    def model_next(self, handle: int, data: BinaryInput) -> bytes:
        """Reads the next chunk of the active table on a model session, empty at the end.

        Args:
            handle: The handle of an open model session with an active table.
            data: The same bytes that the model session was opened with.
        """
        self._require_open()
        with borrow_inputs((data,)) as arguments:
            return self._fill_buffer("bloodpbi_model_next_into", [handle, *arguments])

    def close_model(self, handle: int) -> None:
        """Closes a model session and refuses a handle that is not open.

        Args:
            handle: The handle of an open model session.
        """
        function_name = "bloodpbi_model_close"
        self._require_open()
        return_code = getattr(self._handle, function_name)(handle)
        self._raise_on_trap(function_name)

        if return_code != 0:
            raise build_error(function_name, return_code)

    def open_catalog_arrow_stream(
        self,
        name: str,
        kind_hint: str,
        data: BinaryInput,
        table_name: str,
        raw_stream: RawArrowArrayStream | None = None,
    ) -> RawArrowArrayStream:
        """Opens one catalog table as an Apache Arrow C Stream structure.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, files_json, or an empty string to detect it.
            data: The bytes of the artifact.
            table_name: One of the catalog table names.
            raw_stream: Optional preallocated stream structure to populate.
        """
        inputs = (encode_text(name), encode_text(kind_hint), data, encode_text(table_name))
        function_name = "bloodpbi_catalog_arrow_stream_open"
        self._require_open()
        target_stream = RawArrowArrayStream() if raw_stream is None else raw_stream

        with borrow_inputs(inputs) as arguments:
            return_code = getattr(self._handle, function_name)(*arguments, ctypes.byref(target_stream))
        self._raise_on_trap(function_name)

        if return_code != 0:
            raise build_error(function_name, return_code)
        return target_stream

    def open_table_arrow_stream(
        self,
        name: str,
        kind_hint: str,
        data: BinaryInput,
        table_name: str,
        columns_json: str = "",
        batch_rows: int = 0,
        raw_stream: RawArrowArrayStream | None = None,
    ) -> RawArrowArrayStream:
        """Opens one DataModel table as an Apache Arrow C Stream structure.

        Args:
            name: The artifact name, used to detect its format.
            kind_hint: The artifact kind, or an empty string to detect it.
            data: The bytes of the artifact, which must stay pinned until stream release.
            table_name: The table of the semantic model.
            columns_json: A JSON list of column names, or an empty string for every column.
            batch_rows: The most rows of a batch, or 0 for the default of the library.
            raw_stream: Optional preallocated stream structure to populate.
        """
        inputs = (
            encode_text(name),
            encode_text(kind_hint),
            data,
            encode_text(table_name),
            encode_text(columns_json),
        )
        function_name = "bloodpbi_table_arrow_stream_open"
        self._require_open()
        target_stream = RawArrowArrayStream() if raw_stream is None else raw_stream

        with borrow_inputs(inputs) as arguments:
            return_code = getattr(self._handle, function_name)(*arguments, batch_rows, ctypes.byref(target_stream))
        self._raise_on_trap(function_name)

        if return_code != 0:
            raise build_error(function_name, return_code)
        return target_stream

    def open_model_arrow_stream(
        self,
        handle: int,
        data: BinaryInput,
        table_name: str,
        columns_json: str = "",
        batch_rows: int = 0,
        raw_stream: RawArrowArrayStream | None = None,
    ) -> RawArrowArrayStream:
        """Opens one table on an existing model session as an Apache Arrow C Stream structure.

        Args:
            handle: The handle of an open model session.
            data: The same bytes that the model session was opened with, pinned until stream release.
            table_name: The table of the semantic model.
            columns_json: A JSON list of column names, or an empty string for every column.
            batch_rows: The most rows of a batch, or 0 for the default of the library.
            raw_stream: Optional preallocated stream structure to populate.
        """
        inputs = (data, encode_text(table_name), encode_text(columns_json))
        function_name = "bloodpbi_model_arrow_stream_open"
        self._require_open()
        target_stream = RawArrowArrayStream() if raw_stream is None else raw_stream

        with borrow_inputs(inputs) as arguments:
            return_code = getattr(self._handle, function_name)(
                handle, *arguments, batch_rows, ctypes.byref(target_stream)
            )
        self._raise_on_trap(function_name)

        if return_code != 0:
            raise build_error(function_name, return_code)
        return target_stream

    def _declare_functions(self) -> None:
        """Declares the C signature of every function the wrapper calls."""
        self._handle.blood_thread_enter.argtypes = []
        self._handle.blood_thread_enter.restype = ctypes.c_int32
        self._handle.blood_thread_leave.argtypes = []
        self._handle.blood_thread_leave.restype = None
        self._handle.blood_last_trap_code.argtypes = []
        self._handle.blood_last_trap_code.restype = ctypes.c_int32
        self._handle.blood_last_trap_msg.argtypes = []
        self._handle.blood_last_trap_msg.restype = ctypes.c_char_p
        self._handle.bloodpbi_abi_version.argtypes = []
        self._handle.bloodpbi_abi_version.restype = ctypes.c_uint32

        for function_name, input_count in INPUT_COUNTS.items():
            function = getattr(self._handle, function_name)
            input_types = [ctypes.c_void_p, ctypes.c_size_t] * input_count
            function.argtypes = [*input_types, ctypes.c_void_p, ctypes.c_size_t]
            function.restype = ctypes.c_int64

        for function_name, (argument_types, result_type) in STREAM_SIGNATURES.items():
            function = getattr(self._handle, function_name)
            function.argtypes = argument_types
            function.restype = result_type

    def _call_into(self, function_name: str, *inputs: BinaryInput) -> bytes:
        """Calls one function and grows the output buffer when the function asks for more room.

        Args:
            function_name: The C symbol to call.
            inputs: The byte inputs in the order of the C signature.
        """
        self._require_open()
        with borrow_inputs(inputs) as arguments:
            return self._fill_buffer(function_name, arguments)

    def _fill_buffer(self, function_name: str, arguments: list[bytes | int | None]) -> bytes:
        """Calls one function with an output buffer that grows once when the function asks for more room.

        Args:
            function_name: The C symbol to call.
            arguments: The C arguments before the output buffer.
        """
        self._require_open()
        function = getattr(self._handle, function_name)
        buffer_bytes = self._initial_buffer_bytes

        for _ in range(MAXIMUM_CALL_ATTEMPTS):
            buffer = ctypes.create_string_buffer(buffer_bytes)
            return_code = function(*arguments, buffer, buffer_bytes)
            self._raise_on_trap(function_name)

            if 0 <= return_code <= buffer_bytes:
                return ctypes.string_at(buffer, return_code)
            if return_code >= -RESIZE_OFFSET:
                raise build_error(function_name, return_code)
            buffer_bytes = -return_code - RESIZE_OFFSET
        raise BloodPbiError(f"{function_name} asked for a larger buffer again", return_code)

    def _raise_on_trap(self, function_name: str) -> None:
        """Raises when the last call on this thread stopped on a trap.

        Args:
            function_name: The C symbol that was called.
        """
        trap_code = self._handle.blood_last_trap_code()
        if trap_code == 0:
            return

        trap_message = (self._handle.blood_last_trap_msg() or b"").decode("utf-8", "replace")
        raise BloodPbiTrapError(f"{function_name} stopped on trap {trap_code}: {trap_message}")

    def _require_open(self) -> None:
        """Refuses a call on a closed library or from another thread."""
        if not self._is_open:
            raise BloodPbiError("the library is closed")
        self._require_owner_thread()

    def _require_owner_thread(self) -> None:
        """Refuses a call from a thread that did not open the library."""
        if threading.get_ident() != self._thread_identifier:
            raise BloodPbiError("the library was opened on another thread")


def build_error(function_name: str, return_code: int) -> BloodPbiError:
    """Explains the return code of a refused call.

    Args:
        function_name: The C symbol that was called.
        return_code: The code it returned.
    """
    reason = ERROR_MESSAGES.get(return_code, "the return code is unknown")
    return BloodPbiError(f"{function_name} returned {return_code}: {reason}", return_code)


def join_gaps(value: BinaryInput) -> BinaryInput:
    """Copies a memoryview with gaps to one block of bytes and passes any other input through.

    Args:
        value: The byte input.
    """
    return value.tobytes() if isinstance(value, memoryview) and not value.c_contiguous else value


@contextmanager
def borrow_inputs(inputs: tuple[BinaryInput, ...]) -> Iterator[list[bytes | int | None]]:
    """Gives a pointer and a size for each input and copies only a memoryview with gaps.

    Args:
        inputs: The byte inputs, which keep their size and address until the block ends.
    """
    arguments: list[bytes | int | None] = []
    views: list[BufferView] = []
    try:
        for value in inputs:
            contiguous_value = join_gaps(value)
            if isinstance(contiguous_value, bytes):
                arguments.extend((contiguous_value or None, len(contiguous_value)))
                continue

            view = BufferView()
            acquire_buffer(contiguous_value, ctypes.byref(view), SIMPLE_BUFFER_REQUEST)
            views.append(view)
            arguments.extend((view.address if view.size else None, view.size))
        yield arguments
    finally:
        for view in views:
            release_buffer(ctypes.byref(view))


def encode_text(text: str) -> bytes:
    """Encodes text as UTF-8 and replaces what UTF-8 cannot hold.

    Args:
        text: The text to encode.
    """
    return text.encode("utf-8", "replace")


@dataclass(frozen=True)
class ArtifactInput:
    """The bytes of one artifact with the name and kind that the library reads.

    Args:
        name: The artifact name.
        kind_hint: The artifact kind, files_json, or an empty string to detect it.
        data: The bytes of the artifact.
    """

    name: str
    kind_hint: str
    data: BinaryInput


class TableStream:
    """The rows of one table as chunks of bytes. It keeps its source open until it is closed."""

    def __init__(
        self,
        library: BloodPbiLibrary,
        source: ArtifactSource,
        table_name: str,
        *,
        columns: Iterable[str] | None = None,
        stream_format: str = "ipc_batches",
        batch_rows: int = DEFAULT_BATCH_ROWS,
        name: str | None = None,
        kind_hint: str = "",
    ) -> None:
        """Maps the source and opens the table.

        Args:
            library: The library to call.
            source: The bytes of an artifact, or the path of a .pbix file or a DataModel.
            table_name: The table of the semantic model, in any case.
            columns: The columns to read in this order, or None for all of them.
            stream_format: The content of the chunks: ipc, parquet, ipc_batches or parquet_batches.
            batch_rows: The most rows of a chunk, or 0 for the default of the library.
            name: The artifact name, or None to use the file name.
            kind_hint: The artifact kind, or an empty string to detect it.
        """
        columns_json = "" if columns is None else json.dumps(list(columns))
        self._library = library
        with ExitStack() as resources:
            artifact = resources.enter_context(open_artifact(source, name, kind_hint))
            self._data = join_gaps(artifact.data)
            resources.enter_context(borrow_inputs((self._data,)))
            self._handle = self._library.open_table_stream(
                artifact.name, artifact.kind_hint, self._data, table_name, columns_json, stream_format, batch_rows
            )
            resources.callback(self._close_handle)
            self._row_count = self._library.table_stream_row_count(self._handle)
            self._resources = resources.pop_all()
        self._is_open = True

    def __enter__(self) -> Self:
        """Gives the open stream to a with block."""
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Closes the stream at the end of a with block.

        Args:
            exception_type: The type of the exception that ended the block, if any.
            exception: The exception that ended the block, if any.
            traceback: The traceback of that exception, if any.
        """
        self.close()

    def __iter__(self) -> TableStream:
        """Gives the stream itself, which reads each chunk once."""
        return self

    def __next__(self) -> bytes:
        """Reads the next chunk."""
        self._require_open()
        chunk = self._library.table_stream_next(self._handle, self._data)
        if not chunk:
            raise StopIteration
        return chunk

    @property
    def row_count(self) -> int:
        """The rows of the whole table."""
        return self._row_count

    def schema_ipc(self) -> bytes:
        """Encodes the columns as an Arrow IPC stream without rows."""
        self._require_open()
        return self._library.table_stream_schema_ipc(self._handle)

    def close(self) -> None:
        """Releases the handle, the borrowed bytes and the mapped file. A second call does nothing."""
        if not self._is_open:
            return

        self._is_open = False
        self._data = b""
        self._resources.close()

    def _close_handle(self) -> None:
        """Closes the handle, unless the library was closed first."""
        if self._library.is_open:
            self._library.close_table_stream(self._handle)

    def _require_open(self) -> None:
        """Refuses a read from a closed stream."""
        if not self._is_open:
            raise BloodPbiError("the table stream is closed")


class ModelSession:
    """One opened DataModel session borrowing its mapped source once across multiple tables."""

    def __init__(
        self,
        library: BloodPbiLibrary,
        source: ArtifactSource,
        *,
        name: str | None = None,
        kind_hint: str = "",
    ) -> None:
        """Maps the source once and opens a shared model session.

        Args:
            library: The library to call.
            source: The bytes of an artifact, or the path of a .pbix file or a DataModel.
            name: The artifact name, or None to use the file name.
            kind_hint: The artifact kind, or an empty string to detect it.
        """
        self._library = library
        with ExitStack() as resources:
            artifact = resources.enter_context(open_artifact(source, name, kind_hint))
            self._data = join_gaps(artifact.data)
            resources.enter_context(borrow_inputs((self._data,)))
            self._handle = self._library.open_model(artifact.name, artifact.kind_hint, self._data)
            resources.callback(self._close_handle)
            self._resources = resources.pop_all()
        self._is_open = True

    def __enter__(self) -> Self:
        """Gives the open model session to a with block."""
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Closes the model session at the end of a with block.

        Args:
            exception_type: The type of the exception that ended the block, if any.
            exception: The exception that ended the block, if any.
            traceback: The traceback of that exception, if any.
        """
        self.close()

    def tables(self) -> list[str]:
        """Lists visible data-bearing table names in ascending ABF byte offset order."""
        self._require_open()
        return list(json.loads(self._library.model_tables_json(self._handle)))

    def open_table(
        self,
        table_name: str,
        *,
        columns: Iterable[str] | None = None,
        stream_format: str = "ipc",
        batch_rows: int = DEFAULT_BATCH_ROWS,
    ) -> int:
        """Selects one table on the shared session and returns its row count.

        Args:
            table_name: The table of the semantic model, in any case.
            columns: The columns to read in this order, or None for all of them.
            stream_format: The content of the chunks: ipc, parquet, ipc_batches or parquet_batches.
            batch_rows: The most rows of a chunk, or 0 for the default of the library.
        """
        self._require_open()
        columns_json = "" if columns is None else json.dumps(list(columns))
        return self._library.model_open_table(
            self._handle, self._data, table_name, columns_json, stream_format, batch_rows
        )

    def schema_ipc(self) -> bytes:
        """Encodes the active table schema as an Arrow IPC stream without rows."""
        self._require_open()
        return self._library.model_schema_ipc(self._handle)

    def iter_table(
        self,
        table_name: str,
        *,
        columns: Iterable[str] | None = None,
        stream_format: str = "ipc",
        batch_rows: int = DEFAULT_BATCH_ROWS,
    ) -> Iterator[bytes]:
        """Opens a table and yields each non-empty encoded chunk until end of table.

        Args:
            table_name: The table of the semantic model, in any case.
            columns: The columns to read in this order, or None for all of them.
            stream_format: The content of the chunks: ipc, parquet, ipc_batches or parquet_batches.
            batch_rows: The most rows of a chunk, or 0 for the default of the library.
        """
        self.open_table(table_name, columns=columns, stream_format=stream_format, batch_rows=batch_rows)
        while True:
            self._require_open()
            chunk = self._library.model_next(self._handle, self._data)
            if not chunk:
                break
            yield chunk

    def read_table(
        self,
        table_name: str,
        *,
        columns: Iterable[str] | None = None,
        stream_format: str = "ipc",
        batch_rows: int = DEFAULT_BATCH_ROWS,
    ) -> bytes:
        """Reads all chunks of one table and concatenates them into one byte buffer.

        Args:
            table_name: The table of the semantic model, in any case.
            columns: The columns to read in this order, or None for all of them.
            stream_format: The content of the chunks: ipc, parquet, ipc_batches or parquet_batches.
            batch_rows: The most rows of a chunk, or 0 for the default of the library.
        """
        return b"".join(
            self.iter_table(table_name, columns=columns, stream_format=stream_format, batch_rows=batch_rows)
        )

    def open_arrow_reader(
        self,
        table_name: str,
        *,
        columns: Iterable[str] | None = None,
        batch_rows: int = DEFAULT_BATCH_ROWS,
    ) -> Any:
        """Opens one table on this session as a zero-copy PyArrow RecordBatchReader.

        Args:
            table_name: The table of the semantic model, in any case.
            columns: The columns to read in this order, or None for all of them.
            batch_rows: The most rows of a batch, or 0 for the default of the library.
        """
        self._require_open()
        columns_json = "" if columns is None else json.dumps(list(columns))
        raw_stream = self._library.open_model_arrow_stream(
            self._handle, self._data, table_name, columns_json, batch_rows
        )
        return import_arrow_reader(raw_stream)

    def close(self) -> None:
        """Releases the handle, the borrowed bytes and the mapped file. A second call does nothing."""
        if not self._is_open:
            return

        self._is_open = False
        self._data = b""
        self._resources.close()

    def _close_handle(self) -> None:
        """Closes the model handle, unless the library was closed first."""
        if self._library.is_open:
            self._library.close_model(self._handle)

    def _require_open(self) -> None:
        """Refuses calls on a closed model session."""
        if not self._is_open:
            raise BloodPbiError("the model session is closed")


def inspect_artifact(
    library: BloodPbiLibrary, source: ArtifactSource, name: str | None = None, kind_hint: str = ""
) -> dict[str, Any]:
    """Decodes the model, report, queries and storage of an artifact.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    with open_artifact(source, name, kind_hint) as artifact:
        output = library.inspect_bytes(artifact.name, artifact.kind_hint, artifact.data)
    return json.loads(output)


def audit_artifact(
    library: BloodPbiLibrary, source: ArtifactSource, name: str | None = None, kind_hint: str = ""
) -> dict[str, Any]:
    """Audits an artifact.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    with open_artifact(source, name, kind_hint) as artifact:
        output = library.audit_bytes(artifact.name, artifact.kind_hint, artifact.data)
    return json.loads(output)


def extract_expressions(
    library: BloodPbiLibrary, source: ArtifactSource, name: str | None = None, kind_hint: str = ""
) -> list[dict[str, Any]]:
    """Lists every M, DAX and native SQL expression of an artifact.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    with open_artifact(source, name, kind_hint) as artifact:
        output = library.expressions_jsonl(artifact.name, artifact.kind_hint, artifact.data)
    return [json.loads(line) for line in output.split(b"\n") if line]


def convert_to_tmdl(
    library: BloodPbiLibrary, source: ArtifactSource, name: str | None = None, kind_hint: str = ""
) -> dict[str, str]:
    """Converts the semantic model of an artifact to TMDL text by file path.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    with open_artifact(source, name, kind_hint) as artifact:
        output = library.convert_tmdl_json(artifact.name, artifact.kind_hint, artifact.data)
    return {entry["path"]: entry["text"] for entry in json.loads(output)}


def convert_to_bim(
    library: BloodPbiLibrary, source: ArtifactSource, name: str | None = None, kind_hint: str = ""
) -> str:
    """Converts the semantic model of an artifact to a canonical TMSL model.bim JSON string.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    with open_artifact(source, name, kind_hint) as artifact:
        output = library.convert_bim(artifact.name, artifact.kind_hint, artifact.data)
    return output.decode("utf-8")


def export_vpax(
    library: BloodPbiLibrary, source: ArtifactSource, name: str | None = None, kind_hint: str = ""
) -> bytes:
    """Exports the semantic model and VertiPaq storage footprints of an artifact as a .vpax archive.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    with open_artifact(source, name, kind_hint) as artifact:
        return library.export_vpax(artifact.name, artifact.kind_hint, artifact.data)


def diff_artifacts(library: BloodPbiLibrary, before: ArtifactSource, after: ArtifactSource) -> dict[str, Any]:
    """Lists the objects and stored bytes that differ between two artifacts.

    Args:
        library: The library to call.
        before: The first artifact, as bytes or as a path.
        after: The second artifact, as bytes or as a path.
    """
    with open_artifact(before) as first, open_artifact(after) as second:
        output = library.diff_bytes(first.name, first.kind_hint, first.data, second.name, second.kind_hint, second.data)
    return json.loads(output)


def rewrite_pbir_json(
    library: BloodPbiLibrary,
    files_json: BinaryInput | str,
    map_json: BinaryInput | str,
) -> list[dict[str, Any]]:
    """Rewrites a PBIR report virtual file list JSON payload and returns the decoded output list.

    Args:
        library: The library to call.
        files_json: JSON list of virtual files, as bytes or UTF-8 string.
        map_json: JSON rewrite map, as bytes or UTF-8 string.
    """
    files_bytes = encode_text(files_json) if isinstance(files_json, str) else files_json
    map_bytes = encode_text(map_json) if isinstance(map_json, str) else map_json
    return json.loads(library.rewrite_pbir_json(files_bytes, map_bytes))


def export_catalog_table(
    library: BloodPbiLibrary, source: ArtifactSource, table_name: str, file_format: str = "ipc"
) -> bytes:
    """Exports one catalog table as an Arrow IPC stream or a Parquet file.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        table_name: One of CATALOG_TABLE_NAMES.
        file_format: The format of the table, ipc or parquet.
    """
    export = library.export_parquet if file_format == "parquet" else library.export_ipc
    with open_artifact(source) as artifact:
        return export(artifact.name, artifact.kind_hint, artifact.data, table_name)


def export_catalog(library: BloodPbiLibrary, source: ArtifactSource, file_format: str) -> dict[str, bytes]:
    """Exports every catalog table in one call and gives the contents by table name.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        file_format: The format of the tables, ipc or parquet.
    """
    with open_artifact(source) as artifact:
        output = library.export_all_catalog(artifact.name, artifact.kind_hint, artifact.data, file_format)
    return split_catalog(output)


def release_raw_arrow_stream(raw_stream: RawArrowArrayStream) -> None:
    """Releases an unconsumed ArrowArrayStream structure when its release callback is set.

    Args:
        raw_stream: The stream structure to release.
    """
    if raw_stream.release:
        RELEASE_STREAM_FUNC(raw_stream.release)(ctypes.byref(raw_stream))


def import_arrow_reader(raw_stream: RawArrowArrayStream) -> Any:
    """Imports a RawArrowArrayStream into a PyArrow RecordBatchReader, releasing on failure.

    Args:
        raw_stream: The populated ArrowArrayStream structure to move into PyArrow.
    """
    import pyarrow

    try:
        return pyarrow.RecordBatchReader._import_from_c(ctypes.addressof(raw_stream))
    except Exception:
        release_raw_arrow_stream(raw_stream)
        raise


@contextmanager
def open_catalog_arrow_reader(
    library: BloodPbiLibrary,
    source: ArtifactSource,
    table_name: str,
    *,
    name: str | None = None,
    kind_hint: str = "",
) -> Iterator[Any]:
    """Opens a catalog table as a zero-copy PyArrow RecordBatchReader for a with block.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        table_name: One of CATALOG_TABLE_NAMES.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    with open_artifact(source, name, kind_hint) as artifact:
        raw_stream = library.open_catalog_arrow_stream(artifact.name, artifact.kind_hint, artifact.data, table_name)

    reader = import_arrow_reader(raw_stream)
    try:
        yield reader
    finally:
        reader.close()


@contextmanager
def open_table_arrow_reader(
    library: BloodPbiLibrary,
    source: ArtifactSource,
    table_name: str,
    *,
    columns: Iterable[str] | None = None,
    batch_rows: int = DEFAULT_BATCH_ROWS,
    name: str | None = None,
    kind_hint: str = "",
) -> Iterator[Any]:
    """Maps the source and opens one DataModel table as a zero-copy PyArrow RecordBatchReader.

    Args:
        library: The library to call.
        source: The bytes of an artifact, or the path of a .pbix file or a DataModel.
        table_name: The table of the semantic model, in any case.
        columns: The columns to read in this order, or None for all of them.
        batch_rows: The most rows of a batch, or 0 for the default of the library.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    columns_json = "" if columns is None else json.dumps(list(columns))
    with ExitStack() as resources:
        artifact = resources.enter_context(open_artifact(source, name, kind_hint))
        pinned_data = join_gaps(artifact.data)
        resources.enter_context(borrow_inputs((pinned_data,)))
        raw_stream = library.open_table_arrow_stream(
            artifact.name, artifact.kind_hint, pinned_data, table_name, columns_json, batch_rows
        )
        reader = import_arrow_reader(raw_stream)
        try:
            yield reader
        finally:
            reader.close()


@contextmanager
def open_artifact(source: ArtifactSource, name: str | None = None, kind_hint: str = "") -> Iterator[ArtifactInput]:
    """Maps a single file into memory for a with block and passes bytes through without a copy.

    Args:
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    if isinstance(source, BinaryInput):
        yield ArtifactInput(name or "", kind_hint, source)
        return

    path = Path(source)
    if path.suffix.lower() == PROJECT_SUFFIX or not path.is_file() or path.stat().st_size == 0:
        yield load_artifact(path, name, kind_hint)
        return

    artifact_name = path.absolute().name if name is None else name
    with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as mapping:
        yield ArtifactInput(artifact_name, kind_hint, mapping)


def load_artifact(source: ArtifactSource, name: str | None = None, kind_hint: str = "") -> ArtifactInput:
    """Reads an artifact and packs a project folder or .pbip file as one JSON document.

    Args:
        source: The bytes of an artifact, or the path of a file, project folder or .pbip file.
        name: The artifact name, or None to use the file name.
        kind_hint: The artifact kind, or an empty string to detect it.
    """
    if isinstance(source, BinaryInput):
        return ArtifactInput(name or "", kind_hint, bytes(source))

    path = Path(source)
    artifact_name = path.absolute().name if name is None else name
    if path.is_dir():
        return ArtifactInput(artifact_name, FILES_JSON_KIND, serialize_project_files(path, list_files(path)))
    if path.suffix.lower() == PROJECT_SUFFIX:
        return ArtifactInput(
            artifact_name,
            FILES_JSON_KIND,
            serialize_project_files(path.parent, list_project_files(path)),
        )
    return ArtifactInput(artifact_name, kind_hint, path.read_bytes())


def serialize_project_files(root: Path, file_paths: list[Path]) -> bytes:
    """Encodes files as a JSON list of relative paths and base64 contents.

    Args:
        root: The folder that the stored paths are relative to.
        file_paths: The files to encode.
    """
    if not file_paths:
        raise FileNotFoundError(f"{root} holds no Power BI project files")

    entries = [
        {
            "path": file_path.relative_to(root).as_posix(),
            "base64": base64.b64encode(file_path.read_bytes()).decode("ascii"),
        }
        for file_path in file_paths
    ]
    return json.dumps(entries, ensure_ascii=False).encode("utf-8", "replace")


def list_files(directory: Path) -> list[Path]:
    """Lists the files below a folder in path order, without hidden folders, .pbix files and .pbit files.

    Args:
        directory: The folder to search.
    """
    file_paths: list[Path] = []
    for parent, directory_names, file_names in os.walk(directory):
        directory_names[:] = [entry for entry in directory_names if not entry.startswith(".")]
        file_paths.extend(
            Path(parent, file_name) for file_name in file_names if not file_name.lower().endswith(ARCHIVE_SUFFIXES)
        )
    return sorted(file_paths)


def list_project_files(project_path: Path) -> list[Path]:
    """Lists a .pbip file with the files of its report and semantic model folders.

    Args:
        project_path: The .pbip file.
    """
    root = project_path.parent
    folders = {
        root / f"{project_path.stem}.Report",
        root / f"{project_path.stem}.SemanticModel",
        root / f"{project_path.stem}.Dataset",
    }
    for artifact in read_json_object(project_path).get("artifacts", []):
        folders.add(root / artifact.get("report", {}).get("path", ""))

    for folder in sorted(folders):
        definition_path = folder / "definition.pbir"
        if definition_path.is_file():
            reference = read_json_object(definition_path).get("datasetReference", {})
            model_path = (reference.get("byPath") or {}).get("path", "")
            folders.add(Path(os.path.normpath(folder / model_path)))

    file_paths = [project_path]
    for folder in sorted(folders):
        if folder.parent == root and folder.is_dir():
            file_paths.extend(list_files(folder))
    return file_paths


def split_catalog(framed_tables: bytes) -> dict[str, bytes]:
    """Splits the output of a batch export into the content of each table by table name.

    Args:
        framed_tables: The size and the content of each table in the order of CATALOG_TABLE_NAMES.
    """
    tables: dict[str, bytes] = {}
    position = 0

    for table_name in CATALOG_TABLE_NAMES:
        content_start = position + TABLE_SIZE_BYTES
        content_end = content_start + int.from_bytes(framed_tables[position:content_start], "little")
        if content_end > len(framed_tables):
            raise BloodPbiError(f"the batch export ends inside the table {table_name}")

        tables[table_name] = framed_tables[content_start:content_end]
        position = content_end

    if position != len(framed_tables):
        raise BloodPbiError("the batch export holds more than the known catalog tables")
    return tables


def read_json_object(path: Path) -> dict[str, Any]:
    """Reads a JSON file that may start with a byte order mark.

    Args:
        path: The file to read.
    """
    return json.loads(path.read_text(encoding="utf-8-sig"))
