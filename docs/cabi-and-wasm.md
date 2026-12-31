# C Library and WebAssembly

In addition to the `bloodpbi` CLI, `just release` (and every GitHub Release archive) ships two embeddable library targets:

- **C11 shared library (`libbloodpbi.so` on Linux, `libbloodpbi.dylib` on macOS, `bloodpbi.dll` on Windows, and `bloodpbi.h`)**: exports 26 `bloodpbi_*` functions for JSON inspection, 13-table catalog export, offline `.vpax` export, TMDL and TMSL `model.bim` conversion, lossless PBIR report rewriting, semantic model diffing, streaming table cursors, and zero-copy Apache Arrow C Streams (`struct ArrowArrayStream`).
- **WebAssembly module (`bloodpbi.wasm`)**: compiled for `wasm32-unknown-unknown` with zero host imports so browser apps, Web Workers, and Node.js services can decode Power BI files in memory and feed `duckdb-wasm` or Arrow JS.

For standard CLI, Parquet, DuckDB, and Polars usage without FFI code, see [DuckDB and Polars](duckdb-and-polars.md).

## Python `ctypes` and `mmap` (`libbloodpbi`)

Calling `./build/libbloodpbi.so` through `ctypes` and read-only `mmap` reads `.pbix` archives without temporary files or copying archive bytes into Python `bytes`. Because `ctypes.c_char.from_buffer` rejects read-only `mmap` views, the helper borrows the raw pointer through the Python C buffer protocol (`PyObject_GetBuffer` and `PyBuffer_Release`).

The following self-contained helper registers the calling thread with `blood_thread_enter()`, verifies `bloodpbi_abi_version() == 1`, streams VertiPaq tables directly into Polars or DuckDB, unpacks all 13 catalog tables in a single decode pass via `bloodpbi_export_all_catalog_into`, and calls `blood_thread_leave()` on exit:

```python
from __future__ import annotations

import ctypes
import json
import mmap
import struct
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType

import polars

CATALOG_TABLE_NAMES = (
    "tables", "columns", "measures", "relationships", "partitions", "roles",
    "mashup_queries", "pages", "visuals", "field_refs", "storage_footprints", "audit_findings", "expressions",
)
RESIZE_OFFSET = 1000
HANDLE_BYTES = 8
INITIAL_BUFFER_BYTES = 1_048_576


class PyBufferView(ctypes.Structure):
    """CPython Py_buffer structure for borrowing read-only mmap memory without copies."""

    _fields_ = (
        ("address", ctypes.c_void_p), ("owner", ctypes.c_void_p), ("size", ctypes.c_ssize_t),
        ("item_size", ctypes.c_ssize_t), ("readonly", ctypes.c_int), ("ndim", ctypes.c_int),
        ("format", ctypes.c_void_p), ("shape", ctypes.c_void_p), ("strides", ctypes.c_void_p),
        ("suboffsets", ctypes.c_void_p), ("internal", ctypes.c_void_p),
    )


ACQUIRE_BUFFER = ctypes.PYFUNCTYPE(ctypes.c_int, ctypes.py_object, ctypes.POINTER(PyBufferView), ctypes.c_int)(
    ("PyObject_GetBuffer", ctypes.pythonapi)
)
RELEASE_BUFFER = ctypes.PYFUNCTYPE(None, ctypes.POINTER(PyBufferView))(("PyBuffer_Release", ctypes.pythonapi))


@contextmanager
def borrow_read_only_mmap(artifact_path: Path) -> Iterator[tuple[int | None, int]]:
    """Maps a file read-only and yields its raw pointer and byte length without copying.

    Args:
        artifact_path: Path to the Power BI file to memory-map.
    """
    with artifact_path.open("rb") as file_handle, mmap.mmap(file_handle.fileno(), 0, access=mmap.ACCESS_READ) as mapping:
        buffer_view = PyBufferView()
        ACQUIRE_BUFFER(mapping, ctypes.byref(buffer_view), 0)
        try:
            yield (buffer_view.address if buffer_view.size else None, buffer_view.size)
        finally:
            RELEASE_BUFFER(ctypes.byref(buffer_view))


class BloodPbiSession:
    """Thread-scoped C11 ABI session over build/libbloodpbi.so."""

    def __init__(self, library_path: Path = Path("./build/libbloodpbi.so")) -> None:
        """Loads libbloodpbi.so, enters the calling thread, and verifies ABI version 1.

        Args:
            library_path: Path to libbloodpbi.so.
        """
        self._library = ctypes.CDLL(str(library_path))
        slice_pair = (ctypes.c_void_p, ctypes.c_size_t)
        signatures = {
            "blood_thread_enter": ([], ctypes.c_int32),
            "blood_thread_leave": ([], None),
            "blood_last_trap_code": ([], ctypes.c_int32),
            "blood_last_trap_msg": ([], ctypes.c_char_p),
            "bloodpbi_abi_version": ([], ctypes.c_uint32),
            "bloodpbi_export_all_catalog_into": ([*slice_pair * 5], ctypes.c_int64),
            "bloodpbi_table_stream_open": ([*slice_pair * 6, ctypes.c_uint64, *slice_pair], ctypes.c_int64),
            "bloodpbi_table_stream_next_into": ([ctypes.c_uint64, *slice_pair * 2], ctypes.c_int64),
            "bloodpbi_table_stream_close": ([ctypes.c_uint64], ctypes.c_int32),
        }
        for symbol_name, (argument_types, return_type) in signatures.items():
            function = getattr(self._library, symbol_name)
            function.argtypes = argument_types
            function.restype = return_type

        if self._library.blood_thread_enter() != 0:
            raise RuntimeError("blood_thread_enter failed")

        self._is_open = True
        if self._library.bloodpbi_abi_version() != 1:
            self.close()
            raise RuntimeError("Unsupported bloodpbi ABI version")

    def __enter__(self) -> BloodPbiSession:
        """Returns the open session for a with block."""
        return self

    def __exit__(self, exception_type: type[BaseException] | None, exception: BaseException | None, traceback: TracebackType | None) -> None:
        """Releases thread state when leaving a with block.

        Args:
            exception_type: Exception class raised inside the block, if any.
            exception: Exception instance raised inside the block, if any.
            traceback: Traceback object for the exception, if any.
        """
        self.close()

    def close(self) -> None:
        """Calls blood_thread_leave once for the current thread."""
        if not self._is_open:
            return

        self._is_open = False
        self._library.blood_thread_leave()

    def stream_table_chunks(
        self, artifact_path: Path, table_name: str, columns: Sequence[str] | None = None,
        stream_format: str = "ipc", batch_rows: int = 0,
    ) -> Iterator[bytes]:
        """Streams encoded chunks of one VertiPaq table from a read-only mmap slice.

        Args:
            artifact_path: Path to the .pbix or ABF DataModel file.
            table_name: Name of the table in the semantic model.
            columns: Optional ordered column names to project.
            stream_format: One of ipc, parquet, ipc_batches, or parquet_batches.
            batch_rows: Maximum rows per batch, or 0 for the default of 65,536.
        """
        name_bytes = artifact_path.name.encode("utf-8")
        table_bytes = table_name.encode("utf-8")
        columns_bytes = b"" if columns is None else json.dumps(list(columns)).encode("utf-8")
        format_bytes = stream_format.encode("utf-8")
        handle_buffer = ctypes.create_string_buffer(HANDLE_BYTES)

        with borrow_read_only_mmap(artifact_path) as (input_address, input_size):
            status = self._library.bloodpbi_table_stream_open(
                name_bytes, len(name_bytes), None, 0, input_address, input_size, table_bytes, len(table_bytes),
                columns_bytes or None, len(columns_bytes), format_bytes, len(format_bytes), batch_rows,
                handle_buffer, HANDLE_BYTES,
            )
            self._check_trap("bloodpbi_table_stream_open")
            if status != HANDLE_BYTES:
                raise RuntimeError(f"bloodpbi_table_stream_open failed with code {status}")

            stream_handle = struct.unpack("<Q", handle_buffer.raw)[0]
            try:
                while chunk := self._call_resized("bloodpbi_table_stream_next_into", stream_handle, input_address, input_size):
                    yield chunk
            finally:
                self._library.bloodpbi_table_stream_close(stream_handle)

    def read_table_polars(
        self, artifact_path: Path, table_name: str, columns: Sequence[str] | None = None, batch_rows: int = 0,
    ) -> polars.DataFrame:
        """Streams one table as an Arrow IPC stream directly into a Polars DataFrame.

        Args:
            artifact_path: Path to the .pbix or ABF DataModel file.
            table_name: Name of the table in the semantic model.
            columns: Optional ordered column names to project.
            batch_rows: Maximum rows per batch, or 0 for the default of 65,536.
        """
        ipc_stream = b"".join(self.stream_table_chunks(artifact_path, table_name, columns, "ipc", batch_rows))

        return polars.read_ipc_stream(ipc_stream)

    def read_catalog_polars(self, artifact_path: Path) -> dict[str, polars.DataFrame]:
        """Exports all thirteen catalog tables in one decode pass into Polars DataFrames.

        Args:
            artifact_path: Path to the Power BI artifact file.
        """
        name_bytes = artifact_path.name.encode("utf-8")

        with borrow_read_only_mmap(artifact_path) as (input_address, input_size):
            framed_bytes = self._call_resized(
                "bloodpbi_export_all_catalog_into", name_bytes, len(name_bytes), None, 0, input_address, input_size, b"ipc", 3,
            )

        catalog_tables: dict[str, polars.DataFrame] = {}
        offset = 0
        for table_name in CATALOG_TABLE_NAMES:
            payload_length = struct.unpack_from("<Q", framed_bytes, offset)[0]
            offset += 8
            catalog_tables[table_name] = polars.read_ipc_stream(framed_bytes[offset : offset + payload_length])
            offset += payload_length

        return catalog_tables

    def _call_resized(self, symbol_name: str, *arguments: object) -> bytes:
        """Calls a bloodpbi_*_into function with the two-attempt buffer resize contract.

        Args:
            symbol_name: Exported C function name.
            arguments: C arguments preceding the output buffer pointer and length.
        """
        function = getattr(self._library, symbol_name)
        buffer_size = INITIAL_BUFFER_BYTES

        for _ in range(2):
            output_buffer = ctypes.create_string_buffer(buffer_size)
            return_code = function(*arguments, output_buffer, buffer_size)
            self._check_trap(symbol_name)
            if 0 <= return_code <= buffer_size:
                return ctypes.string_at(output_buffer, return_code)
            if return_code >= -RESIZE_OFFSET:
                raise RuntimeError(f"{symbol_name} failed with code {return_code}")
            buffer_size = -return_code - RESIZE_OFFSET
        raise RuntimeError(f"{symbol_name} exceeded two buffer resize attempts")

    def _check_trap(self, symbol_name: str) -> None:
        """Raises RuntimeError if the last native call recorded a Blood runtime trap.

        Args:
            symbol_name: Exported C function name for diagnostic context.
        """
        trap_code = self._library.blood_last_trap_code()
        if trap_code == 0:
            return

        message = (self._library.blood_last_trap_msg() or b"").decode("utf-8", "replace")
        raise RuntimeError(f"{symbol_name} trapped ({trap_code}): {message}")
```

### Arrow IPC Streams

With `BloodPbiSession`, stream a projected VertiPaq table directly into Polars via `format="ipc"`, process batch-by-batch Arrow IPC chunks via `format="ipc_batches"` into `polars.read_ipc_stream` or `pyarrow.ipc.open_stream` and DuckDB, or register all thirteen catalog tables in DuckDB from one decode pass:

```python
from pathlib import Path

import duckdb
import polars
import pyarrow
import pyarrow.ipc


def query_in_memory_table_and_catalog(
    session: BloodPbiSession,
    sales_artifact_path: Path,
    rls_artifact_path: Path,
) -> tuple[polars.DataFrame, polars.DataFrame, polars.DataFrame]:
    """Loads a projected table into Polars, reads ipc_batches into DuckDB, and registers all 13 catalog tables.

    Args:
        session: Open BloodPbiSession bound to the current thread.
        sales_artifact_path: Path to Adventure_Works_DW_2020.pbix.
        rls_artifact_path: Path to rls_sample_report.pbix.
    """
    sales_dataframe = session.read_table_polars(
        sales_artifact_path,
        "Sales",
        columns=["OrderDateKey", "SalesTerritoryKey", "Order Quantity", "Sales Amount"],
        batch_rows=32_768,
    )

    batch_frames = [
        polars.read_ipc_stream(chunk)
        for chunk in session.stream_table_chunks(
            sales_artifact_path,
            "Sales",
            columns=["SalesTerritoryKey", "Sales Amount"],
            stream_format="ipc_batches",
            batch_rows=32_768,
        )
    ]
    concatenated_sales = polars.concat(batch_frames)

    arrow_tables = [
        pyarrow.ipc.open_stream(pyarrow.BufferReader(chunk)).read_all()
        for chunk in session.stream_table_chunks(
            sales_artifact_path,
            "Sales",
            columns=["SalesTerritoryKey", "Sales Amount"],
            stream_format="ipc_batches",
            batch_rows=32_768,
        )
    ]
    combined_arrow_table = pyarrow.concat_tables(arrow_tables)

    catalog_frames = session.read_catalog_polars(rls_artifact_path)

    with duckdb.connect() as connection:
        connection.register("sales_stream", combined_arrow_table)
        territory_totals = connection.sql(
            """
            SELECT SalesTerritoryKey, SUM("Sales Amount") AS total_sales_amount
            FROM sales_stream
            GROUP BY SalesTerritoryKey
            ORDER BY SalesTerritoryKey
            """
        ).pl()

        for table_name, catalog_dataframe in catalog_frames.items():
            connection.register(table_name, catalog_dataframe)

        role_summary = connection.sql(
            """
            SELECT roles.role_name, roles.table_name, roles.filter_expression, tables.column_count
            FROM roles
            LEFT JOIN tables
                ON roles.artifact_name = tables.artifact_name
                AND roles.table_name = tables.table_name
            ORDER BY roles.role_name, roles.table_name
            """
        ).pl()

    assert sales_dataframe.height == concatenated_sales.height
    return sales_dataframe, territory_totals, role_summary
```

### Arrow C Stream (`struct ArrowArrayStream`)

To skip even the in-memory Arrow IPC byte serialization buffer, `libbloodpbi.so` exports three functions conforming to the official Apache Arrow C Data Interface and C Stream Interface (`struct ArrowSchema`, `struct ArrowArray`, and `struct ArrowArrayStream`, 40 bytes on 64-bit targets):

- `bloodpbi_catalog_arrow_stream_open`: opens any of the 13 catalog tables as an `ArrowArrayStream`.
- `bloodpbi_table_arrow_stream_open`: opens one projected VertiPaq table over a pinned `input` slice.
- `bloodpbi_model_arrow_stream_open`: opens one projected VertiPaq table on a shared `ModelSession` handle (`bloodpbi_model_open`).

Each column child array holds its own atomic reference to the decoded `arrow.RecordBatch` (`std.sync.Shared<arrow.RecordBatch>`), so `pyarrow.RecordBatchReader._import_from_c`, `polars.from_arrow`, and multi-threaded DuckDB scanners can move individual column pointers out of the parent struct and outlive the stream or `ModelSession` handle safely:

```python
import ctypes
import json
import struct
from pathlib import Path
from typing import Sequence

import duckdb
import polars
import pyarrow


class RawArrowArrayStream(ctypes.Structure):
    """C11 struct ArrowArrayStream layout (5 pointers, 40 bytes on 64-bit hosts)."""

    _fields_ = (
        ("get_schema", ctypes.c_void_p),
        ("get_next", ctypes.c_void_p),
        ("get_last_error", ctypes.c_void_p),
        ("release", ctypes.c_void_p),
        ("private_data", ctypes.c_void_p),
    )


def query_arrow_c_stream(
    library_path: Path,
    artifact_path: Path,
    table_name: str,
    columns: Sequence[str] | None = None,
) -> tuple[polars.DataFrame, polars.DataFrame]:
    """Imports a VertiPaq table through ArrowArrayStream into Polars and DuckDB without IPC serialization.

    Args:
        library_path: Path to build/libbloodpbi.so.
        artifact_path: Path to the .pbix or ABF DataModel file.
        table_name: Name of the table to stream.
        columns: Optional ordered column subset to project.
    """
    library = ctypes.CDLL(str(library_path))
    slice_pair = (ctypes.c_void_p, ctypes.c_size_t)
    library.blood_thread_enter.argtypes = []
    library.blood_thread_enter.restype = ctypes.c_int32
    library.blood_thread_leave.argtypes = []
    library.blood_thread_leave.restype = None
    library.bloodpbi_model_open.argtypes = [*slice_pair * 3, ctypes.c_void_p, ctypes.c_size_t]
    library.bloodpbi_model_open.restype = ctypes.c_int64
    library.bloodpbi_model_arrow_stream_open.argtypes = [
        ctypes.c_uint64,
        *slice_pair * 3,
        ctypes.c_uint64,
        ctypes.c_void_p,
    ]
    library.bloodpbi_model_arrow_stream_open.restype = ctypes.c_int64
    library.bloodpbi_model_close.argtypes = [ctypes.c_uint64]
    library.bloodpbi_model_close.restype = ctypes.c_int32

    if library.blood_thread_enter() != 0:
        raise RuntimeError("blood_thread_enter failed")

    try:
        name_bytes = artifact_path.name.encode("utf-8")
        table_bytes = table_name.encode("utf-8")
        columns_bytes = b"" if columns is None else json.dumps(list(columns)).encode("utf-8")
        handle_buffer = ctypes.create_string_buffer(8)

        with borrow_read_only_mmap(artifact_path) as (input_address, input_size):
            open_code = library.bloodpbi_model_open(
                name_bytes, len(name_bytes), None, 0, input_address, input_size, handle_buffer, 8
            )
            if open_code != 8:
                raise RuntimeError(f"bloodpbi_model_open failed with code {open_code}")

            model_handle = struct.unpack("<Q", handle_buffer.raw)[0]
            try:
                polars_stream = RawArrowArrayStream()
                status = library.bloodpbi_model_arrow_stream_open(
                    model_handle,
                    input_address,
                    input_size,
                    table_bytes,
                    len(table_bytes),
                    columns_bytes or None,
                    len(columns_bytes),
                    0,
                    ctypes.byref(polars_stream),
                )
                if status != 0:
                    raise RuntimeError(f"bloodpbi_model_arrow_stream_open failed with code {status}")

                with pyarrow.RecordBatchReader._import_from_c(ctypes.addressof(polars_stream)) as reader:
                    polars_frame = polars.from_arrow(reader.read_all())
                assert isinstance(polars_frame, polars.DataFrame)

                duckdb_stream = RawArrowArrayStream()
                status = library.bloodpbi_model_arrow_stream_open(
                    model_handle,
                    input_address,
                    input_size,
                    table_bytes,
                    len(table_bytes),
                    columns_bytes or None,
                    len(columns_bytes),
                    0,
                    ctypes.byref(duckdb_stream),
                )
                if status != 0:
                    raise RuntimeError(f"bloodpbi_model_arrow_stream_open failed with code {status}")

                with (
                    pyarrow.RecordBatchReader._import_from_c(ctypes.addressof(duckdb_stream)) as reader,
                    duckdb.connect() as connection,
                ):
                    connection.register("live_stream", reader)
                    duckdb_summary = connection.sql("SELECT COUNT(*) AS row_count FROM live_stream").pl()
            finally:
                library.bloodpbi_model_close(model_handle)

        return polars_frame, duckdb_summary
    finally:
        library.blood_thread_leave()
```

## C11 ABI Contract

### Thread Lifecycle and Traps

Every native host embedding `./build/libbloodpbi.so` follows four runtime rules declared in `./build/bloodpbi.h`:

1. **Thread registration**: Call `int32_t blood_thread_enter(void)` once on each foreign thread before calling any `bloodpbi_*` symbol. A return value of `0` indicates success, and the thread arena is adopted on its first allocation. Call `void blood_thread_leave(void)` before the thread exits or unloads the library.
2. **Thread affinity and Arrow C Stream worker threads**: Handles returned by `bloodpbi_table_stream_open` belong to the thread that opened them and must be read and closed on that thread. `ModelSession` (`bloodpbi_model_open`) and all `struct ArrowArrayStream` objects (`bloodpbi_*_arrow_stream_open`) use shared handles (`std.hot.box_new_shared`) so multi-threaded engines such as DuckDB can pull `get_next` and call `release` from worker threads (with access to any single stream or session serialized per the Apache Arrow C Stream specification).
3. **Trap inspection**: A native call that triggers a Blood runtime trap returns a zero sentinel and records thread-local trap state. Inspect `int32_t blood_last_trap_code(void)` (zero means no trap) and `const char *blood_last_trap_msg(void)` after each call (`int32_t blood_cdylib_last_trap(void)` is also exported as a compatibility trap accessor). In WebAssembly, a runtime trap throws a `WebAssembly.RuntimeError`.
4. **Pointer aliasing contract**: Non-null read-only `const uint8_t *` input slices may overlap each other, provided no other pointer or thread modifies them during the call. Non-null mutable output slices (`uint8_t *out_ptr`) require exclusive access, and entry wrappers trap pairwise overlap involving any writable slice.

### Buffers and Error Codes

Every `bloodpbi_*_into` function accepts an output buffer `(uint8_t *out_ptr, size_t out_len)` and returns a signed `int64_t`:

- **`return_code >= 0`**: Number of bytes written to `out_ptr`, or the selected table row count for `bloodpbi_model_open_table`. For `bloodpbi_table_stream_next_into` and `bloodpbi_model_next_into`, a return value of `0` signals end-of-stream. For `bloodpbi_table_stream_open` and `bloodpbi_model_open`, success always writes `8` bytes (a little-endian `uint64_t` handle) and returns `8`.
- **`return_code < -1000`**: Output buffer was too small. Nothing was written, and the exact required byte count is `needed = -return_code - 1000`. Allocate at least `needed` bytes and retry once. For `bloodpbi_table_stream_next_into` and `bloodpbi_model_next_into`, the encoded chunk stays cached inside the session so the retry copies it without re-decoding VertiPaq segments.
- **`-6 <= return_code <= -1`**: Typed failure codes:

| Return code | Variant | Meaning |
|---|---|---|
| `-1` | `BadArgument` | Invalid UTF-8 in a text argument, unknown `kind_hint`, unknown format string, empty JSON column array, `out_handle_len < 8`, mismatched `input_len` on `bloodpbi_table_stream_next_into`, or invalid or already-closed stream handle |
| `-2` | `Decode` | Input bytes are truncated, corrupt, unsupported, or failed ZIP, XPress9, ABF, or VertiPaq decoding |
| `-3` | `UnknownTable` | Requested catalog table name is not in `CATALOG_TABLE_NAMES`, or the semantic model contains no table with the requested name |
| `-4` | `Export` | Table cannot be encoded in the requested format, such as exporting a zero-column table to Parquet or exceeding format size limits |
| `-5` | `NoModel` | Input decoded cleanly, but holds no semantic model (for TMDL or `model.bim` conversion) or no stored `DataModel` ABF (for table row streaming) |
| `-6` | `UnknownColumn` | One or more column names in `columns_json` do not exist on the requested table |

### `kind_hint`

Every decoding entry point accepts `(const uint8_t *kind_hint_ptr, size_t kind_hint_len)`:

- **`""` (empty slice)**: Auto-detects the artifact format from `name` and magic bytes.
- **Explicit artifact kind** (ASCII case-insensitive): `"pbix"`, `"pbit"`, `"pbip"`, `"bim"`, `"tmdl"`, `"pbir"`, `"reportLayout"`, `"rdl"` (or `"paginatedReport"`), `"dataMashup"`, `"dataflow"`, `"abf"`, `"metadataSqlite"`, or `"vpax"`.
- **`"files_json"`**: Interprets `input` as a UTF-8 JSON array representing a multi-file `.pbip` project, `*.Dataflow` folder, `definition/*.tmdl` directory, or Tabular Editor `SaveToFolder` (`database.json`) directory. Each JSON object provides `"path"` and exactly one of `"text"` (UTF-8 string) or `"base64"` (standard Base64-encoded bytes):

```json
[
  {"path": "definition/model.tmdl", "text": "model Model\n"},
  {"path": "definition/tables/Sales.tmdl", "text": "table Sales\n"},
  {"path": "Report/Layout", "base64": "eyJzZWN0aW9ucyI6W119"}
]
```

### Exported Functions

Every byte-slice parameter is passed as a `(pointer, length)` pair.

| Function | Output format and behavior |
|---|---|
| `uint32_t bloodpbi_abi_version(void)` | Returns the C ABI version (`1`). |
| `int64_t bloodpbi_inspect_bytes_into(name, kind_hint, input, out)` | Writes the full canonical artifact inspection payload as one RFC 8259 JSON object. |
| `int64_t bloodpbi_audit_bytes_into(name, kind_hint, input, out)` | Runs all model, report, and VertiPaq health rules and writes the audit report as one JSON object. |
| `int64_t bloodpbi_expressions_jsonl_into(name, kind_hint, input, out)` | Writes all extracted M, DAX, and native SQL expressions as JSON Lines (empty output when none exist). |
| `int64_t bloodpbi_export_ipc_into(name, kind_hint, input, table_name, out)` | Writes one catalog table from `CATALOG_TABLE_NAMES` as an Arrow IPC stream. |
| `int64_t bloodpbi_export_parquet_into(name, kind_hint, input, table_name, out)` | Writes one catalog table from `CATALOG_TABLE_NAMES` as a Zstd-compressed Parquet V2 file. |
| `int64_t bloodpbi_export_all_catalog_into(name, kind_hint, input, format, out)` | Decodes the artifact once and writes all 13 catalog tables in `CATALOG_TABLE_NAMES` order (`format` is `"ipc"` or `"parquet"`), each prefixed by its little-endian `uint64_t` byte length. |
| `int64_t bloodpbi_catalog_arrow_stream_open(name, kind_hint, input, table_name, uint8_t *out_stream)` | Populates a caller-allocated `struct ArrowArrayStream` (`out_stream`) for one catalog table (`0` on success, `-1` to `-6` with `out_stream->release == NULL` on failure). |
| `int64_t bloodpbi_convert_tmdl_json_into(name, kind_hint, input, out)` | Converts the semantic model to a JSON array of `{"path", "text"}` TMDL file entries, returning `-5` when no semantic model exists. |
| `int64_t bloodpbi_convert_bim_into(name, kind_hint, input, out)` | Converts the semantic model to a canonical 2-space-indented TMSL `model.bim` JSON document, returning `-5` when no semantic model exists. |
| `int64_t bloodpbi_export_vpax_into(name, kind_hint, input, out)` | Exports the semantic model and VertiPaq storage metrics as an offline `.vpax` ZIP archive (`DaxModel.json`, `DaxVpaView.json`, and `Model.bim`), returning `-5` when neither a semantic model nor storage exists. |
| `int64_t bloodpbi_diff_bytes_into(before_name, before_kind, before_input, after_name, after_kind, after_input, out)` | Decodes two artifacts and writes structural and storage footprint differences as one JSON object. |
| `int64_t bloodpbi_rewrite_pbir_json_into(files_json, map_json, out)` | Rewrites a PBIR report `files_json` virtual file list using a JSON `map_json` rename map (`tables`, `fields`, `dataset_reference`) and writes the rewritten JSON file list into `out`, returning `-1` on invalid JSON or map schema and `-2` on PBIR rewrite errors. |
| `int64_t bloodpbi_table_stream_open(name, kind_hint, input, table_name, columns_json, format, batch_rows, out_handle)` | Opens a streaming VertiPaq table cursor, writes a little-endian `uint64_t` handle into `out_handle`, and returns `8`. Empty `columns_json` selects every non-RowNumber column, and `batch_rows == 0` selects 65,536 rows. |
| `int64_t bloodpbi_table_stream_row_count(uint64_t handle)` | Returns the total row count of the open table stream, or `-1` for an invalid handle. |
| `int64_t bloodpbi_table_stream_schema_ipc_into(uint64_t handle, out)` | Writes the Arrow schema of the open table stream as a zero-row Arrow IPC stream. |
| `int64_t bloodpbi_table_stream_next_into(uint64_t handle, input, out)` | Writes the next encoded chunk into `out` and returns bytes written, `0` at end-of-stream, or `-(needed + 1000)` to request a larger buffer. |
| `int32_t bloodpbi_table_stream_close(uint64_t handle)` | Drops the open stream session and returns `0`, or `-1` for an invalid handle. |
| `int64_t bloodpbi_table_arrow_stream_open(name, kind_hint, input, table_name, columns_json, batch_rows, uint8_t *out_stream)` | Populates a caller-allocated `struct ArrowArrayStream` for one VertiPaq table. The caller keeps `input` pinned at the same `(input_ptr, input_len)` until `out_stream->release` runs. |
| `int64_t bloodpbi_model_open(name, kind_hint, input, out_handle)` | Opens a `.pbix` or ABF `DataModel` once with a retained 32 MiB ABF tail window, shared forward `CatalogCursor`, and parsed `TablePlanner`, writing a little-endian `uint64_t` session handle into `out_handle` and returning `8`. |
| `int64_t bloodpbi_model_tables_json_into(uint64_t handle, out)` | Writes a JSON array of visible data-bearing table names ordered by ascending minimum ABF byte offset. |
| `int64_t bloodpbi_model_open_table(uint64_t handle, input, table_name, columns_json, format, batch_rows)` | Clears any previously active table and pending chunk on the model session, opens `table_name` in `format`, and returns its row count (`>= 0`) or a failure code (`-1` to `-6`). |
| `int64_t bloodpbi_model_schema_ipc_into(uint64_t handle, out)` | Writes the Arrow schema of the currently active table on the model session as a zero-row Arrow IPC stream, or returns `-1` when no table is open. |
| `int64_t bloodpbi_model_next_into(uint64_t handle, input, out)` | Writes the next encoded chunk of the active table on the model session, returning bytes written, `0` at end of table, `-(needed + 1000)` on resize, or `-1` when no table is open. |
| `int64_t bloodpbi_model_arrow_stream_open(uint64_t handle, input, table_name, columns_json, batch_rows, uint8_t *out_stream)` | Populates a caller-allocated `struct ArrowArrayStream` for `table_name` on an open `ModelSession`. The caller keeps `input` pinned until `out_stream->release` runs. |
| `int32_t bloodpbi_model_close(uint64_t handle)` | Drops the open model session and returns `0`, or `-1` for an invalid handle. |

### Stream Formats

Neither `TableStream` nor `ModelSession` stores a raw pointer to `input_ptr` across FFI calls. Both record the archive byte range (unpacking only a deflated `DataModel` entry once if compressed) and require the caller to pass the same borrowed `input` slice into each read call (`bloodpbi_table_stream_next_into`, `bloodpbi_model_open_table`, and `bloodpbi_model_next_into`). For multi-table extraction from one archive, prefer `bloodpbi_model_*` (wrapped by `ModelSession` in `tests/cabi_harness.py`) and iterate tables in the ascending ABF offset order returned by `bloodpbi_model_tables_json_into`.

| `format` value | Chunk structure | Typical consumer |
|---|---|---|
| `"ipc"` | Pieces of one continuous Arrow IPC stream: schema header first, one record batch message per batch, and the Arrow end-of-stream continuation marker last | Concatenating chunks into one `.ipc` file or feeding one streaming Arrow IPC reader |
| `"parquet"` | Pieces of one multi-row-group Parquet V2 file: `PAR1` magic first, one Zstd-compressed row group per batch, and page indexes plus footer and trailing `PAR1` last (refuses zero-column tables with `-4`) | Writing a multi-row-group `.parquet` file sequentially to disk or object storage |
| `"ipc_batches"` | One complete Arrow IPC stream per chunk, containing the schema and one batch | Per-batch `polars.read_ipc_stream`, `pyarrow.ipc.open_stream`, or `duckdb-wasm` `insertArrowFromIPCStream` |
| `"parquet_batches"` | One complete Parquet V2 file per chunk (refuses zero-column tables with `-4`) | Partitioned object-storage uploads or independent parallel workers |

## WebAssembly (`bloodpbi.wasm`)

`./build/bloodpbi.wasm` compiles `bloodpbi.cabi` to `wasm32-unknown-unknown` with no host imports (`new WebAssembly.Instance(module, {})`). Call `exports.__wasm_call_ctors?.()` once after instantiation, allocate and free guest linear memory with `exports.blood_alloc(byteCount, 16) >>> 0` and `exports.blood_free(pointer, byteCount)`, and recreate `Uint8Array` or `DataView` views over `exports.memory.buffer` after every call because linear memory may grow.

The standalone Node.js script below loads `./build/bloodpbi.wasm` with `{}` imports, opens a `TableStream` on `Sales` in `"ipc_batches"` format, reads every Arrow IPC batch out of linear memory, and frees all guest allocations:

```javascript
import { readFileSync } from "node:fs";
import { basename } from "node:path";

const RESIZE_OFFSET = 1000;
const HANDLE_BYTES = 8;
const ALIGNMENT = 16;

const moduleBytes = readFileSync("./build/bloodpbi.wasm");
const artifactPath = "fixtures/mit-samples/Adventure_Works_DW_2020.pbix";
const artifactBytes = readFileSync(artifactPath);

const { exports } = new WebAssembly.Instance(new WebAssembly.Module(moduleBytes), {});
exports.__wasm_call_ctors?.();

if (exports.bloodpbi_abi_version() !== 1) {
  throw new Error("Unsupported bloodpbi WebAssembly ABI version");
}

function allocate(byteCount) {
  const pointer = exports.blood_alloc(byteCount, ALIGNMENT) >>> 0;
  if (pointer === 0) {
    throw new Error(`blood_alloc failed for ${byteCount} bytes`);
  }
  return pointer;
}

function freeSlice(pointer, byteCount) {
  if (pointer !== 0 && byteCount > 0) {
    exports.blood_free(pointer, byteCount);
  }
}

function copyBytesIn(bytes) {
  const pointer = allocate(bytes.length);
  new Uint8Array(exports.memory.buffer, pointer, bytes.length).set(bytes);
  return [pointer, bytes.length];
}

function copyTextIn(text) {
  return copyBytesIn(new TextEncoder().encode(text));
}

function callResized(symbolName, ...argumentsBeforeOut) {
  let bufferBytes = 65_536;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const outputPointer = allocate(bufferBytes);
    const returnCode = Number(exports[symbolName](...argumentsBeforeOut, outputPointer, bufferBytes));
    if (returnCode >= 0) {
      const result = new Uint8Array(exports.memory.buffer, outputPointer, returnCode).slice();
      freeSlice(outputPointer, bufferBytes);
      return result;
    }
    freeSlice(outputPointer, bufferBytes);
    if (returnCode >= -RESIZE_OFFSET) {
      throw new Error(`${symbolName} failed with code ${returnCode}`);
    }
    bufferBytes = -returnCode - RESIZE_OFFSET;
  }
  throw new Error(`${symbolName} exceeded two buffer resize attempts`);
}

const nameSlice = copyTextIn(basename(artifactPath));
const inputSlice = copyBytesIn(artifactBytes);
const tableSlice = copyTextIn("Sales");
const columnsSlice = copyTextIn(JSON.stringify(["OrderDateKey", "SalesTerritoryKey", "Sales Amount"]));
const formatSlice = copyTextIn("ipc_batches");
const handlePointer = allocate(HANDLE_BYTES);

let streamHandle = 0n;
const ipcBatches = [];
let totalRowCount = 0;

try {
  const openStatus = Number(
    exports.bloodpbi_table_stream_open(
      ...nameSlice,
      0,
      0,
      ...inputSlice,
      ...tableSlice,
      ...columnsSlice,
      ...formatSlice,
      32_768n,
      handlePointer,
      HANDLE_BYTES,
    ),
  );
  if (openStatus !== HANDLE_BYTES) {
    throw new Error(`bloodpbi_table_stream_open failed with code ${openStatus}`);
  }

  streamHandle = new DataView(exports.memory.buffer).getBigUint64(handlePointer, true);
  totalRowCount = Number(exports.bloodpbi_table_stream_row_count(streamHandle));

  for (;;) {
    const batchBytes = callResized("bloodpbi_table_stream_next_into", streamHandle, ...inputSlice);
    if (batchBytes.length === 0) {
      break;
    }
    ipcBatches.push(batchBytes);
  }
} finally {
  if (streamHandle !== 0n) {
    exports.bloodpbi_table_stream_close(streamHandle);
  }
  freeSlice(handlePointer, HANDLE_BYTES);
  freeSlice(...formatSlice);
  freeSlice(...columnsSlice);
  freeSlice(...tableSlice);
  freeSlice(...inputSlice);
  freeSlice(...nameSlice);
}

process.stdout.write(
  JSON.stringify({ row_count: totalRowCount, batch_count: ipcBatches.length, total_ipc_bytes: ipcBatches.reduce((sum, batch) => sum + batch.length, 0) }) + "\n",
);
```

In a browser or Web Worker, replace `readFileSync` with `WebAssembly.instantiateStreaming(fetch("bloodpbi.wasm"), {})` and `new Uint8Array(await file.arrayBuffer())`. Each `Uint8Array` in `ipcBatches` is a valid Arrow IPC stream ready for `apache-arrow` (`tableFromIPC(batchBytes)`) or `duckdb-wasm` (`await connection.insertArrowFromIPCStream(batchBytes, { name: "sales" })`).
