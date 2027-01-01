"""Verifies the zero-copy Apache Arrow C Stream Interface across PyArrow, Polars, DuckDB and pbixray."""

from __future__ import annotations

import ctypes
import gc
import json
import mmap
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import duckdb
import fixture_builders
import polars
import pyarrow
import pytest
from cabi_harness import (
    CATALOG_TABLE_NAMES,
    BloodPbiError,
    BloodPbiLibrary,
    ModelSession,
    RawArrowArrayStream,
    export_catalog,
    open_catalog_arrow_reader,
    open_table_arrow_reader,
)
from fixture_builders import EMPTY_TABLE_NAME, ROWS_TABLE_NAME
from table_readers import read_ipc
from test_external_judges import CONTAINER_KINDS
from test_mit_corpus import FILE_NAMES_WITH_MODEL, SAMPLES_DIRECTORY
from test_phase2_rows import (
    EXPECTED_ROW_COUNT,
    EXPECTED_TABLE_COUNT,
    MEASURE_SAMPLE_NAME,
    MEASURE_TABLE_NAMES,
    MEMORY_LIMIT_BYTES,
    ROWS_SCHEMA,
    SPARSE_GAP_BLOCKS,
    SPARSE_ROW_COUNT,
    SPARSE_SEGMENT_ROWS,
    SYNTHETIC_CHUNK_ROWS,
    SYNTHETIC_ROW_COUNT,
    list_table_names,
)

ABANDON_BATCH_ROWS = 500
ABANDON_CYCLES = 12
SENTINEL_ADDRESS = 0xDEADBEEF
SPARSE_PROBE_CODE = """
import ctypes
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from cabi_harness import BloodPbiLibrary, ModelSession, open_table_arrow_reader

mode = sys.argv[2]
source_path = sys.argv[3]
table_name = sys.argv[4]


class ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint32),
        ("page_fault_count", ctypes.c_uint32),
        ("peak_working_set_bytes", ctypes.c_size_t),
        ("other_counters", ctypes.c_size_t * 7),
    ]


def read_peak_bytes() -> int:
    if sys.platform == "win32":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        counters = ProcessMemoryCounters(size=ctypes.sizeof(ProcessMemoryCounters))
        if not kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.size):
            raise ctypes.WinError(ctypes.get_last_error())
        return counters.peak_working_set_bytes

    status = Path("/proc/self/status").read_text(encoding="ascii")
    peak_line = next(line for line in status.splitlines() if line.startswith("VmHWM:"))
    return int(peak_line.split()[1]) * 1024


row_count = 0
batch_count = 0
digest = hashlib.sha256()

with BloodPbiLibrary() as library:
    if mode == "table":
        with open_table_arrow_reader(library, source_path, table_name, batch_rows=16_384) as reader:
            for batch in reader:
                batch.validate(full=True)
                row_count += batch.num_rows
                batch_count += 1
                digest.update(str(batch.column(0)[0].as_py()).encode("utf-8"))
    else:
        with ModelSession(library, source_path) as session:
            with session.open_arrow_reader(table_name, batch_rows=16_384) as reader:
                for batch in reader:
                    batch.validate(full=True)
                    row_count += batch.num_rows
                    batch_count += 1
                    digest.update(str(batch.column(0)[0].as_py()).encode("utf-8"))

payload = {
    "row_count": row_count,
    "batch_count": batch_count,
    "digest": digest.hexdigest(),
    "peak_bytes": read_peak_bytes(),
}
sys.stdout.write(json.dumps(payload))
"""


@pytest.fixture(scope="module")
def synthetic_rows_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Writes a DataModel with rows of every supported type across multiple segments.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
    """
    path = tmp_path_factory.mktemp("arrow_c_rows") / "Rows.abf"
    files = fixture_builders.build_rows_model(SYNTHETIC_ROW_COUNT, segment_rows=400)
    path.write_bytes(fixture_builders.build_abf(files))
    return path


@pytest.fixture(scope="module")
def deflated_pbix_path(tmp_path_factory: pytest.TempPathFactory, synthetic_rows_path: Path) -> Path:
    """Writes a .pbix archive whose DataModel entry is deflate-compressed.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
        synthetic_rows_path: The raw ABF DataModel bytes.
    """
    path = tmp_path_factory.mktemp("arrow_c_deflated") / "Deflated.pbix"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Version", "1.28", compress_type=zipfile.ZIP_STORED)
        archive.writestr("DataModel", synthetic_rows_path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    return path


@pytest.fixture(scope="module")
def sparse_arrow_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Writes a 10 GiB sparse ZIP64 .pbix file for streaming memory verification.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
    """
    path = tmp_path_factory.mktemp("arrow_c_sparse") / "Sparse.pbix"
    files = fixture_builders.build_rows_model(SPARSE_ROW_COUNT, segment_rows=SPARSE_SEGMENT_ROWS)
    fixture_builders.write_sparse_pbix(path, files, SPARSE_GAP_BLOCKS)
    return path


def build_sentinel_stream() -> RawArrowArrayStream:
    """Builds a RawArrowArrayStream populated with non-zero sentinels to verify zeroing on failure."""
    return RawArrowArrayStream(
        get_schema=SENTINEL_ADDRESS,
        get_next=SENTINEL_ADDRESS,
        get_last_error=SENTINEL_ADDRESS,
        release=SENTINEL_ADDRESS,
        private_data=SENTINEL_ADDRESS,
    )


def assert_table_matches_pbixray(table: pyarrow.Table, expected: pyarrow.Table, place: str) -> None:
    """Asserts that an imported Arrow table matches a pbixray reference table cell-for-cell.

    Args:
        table: The Arrow table imported through the C Stream Interface.
        expected: The Arrow table converted from pbixray.
        place: The sample and table label for assertion diagnostics.
    """
    table.validate(full=True)
    assert table.column_names == expected.column_names, place
    assert table.num_rows == expected.num_rows, place

    for column_name in table.column_names:
        column = table[column_name]
        expected_column = expected[column_name].cast(column.type)
        assert column.null_count == expected_column.null_count, f"{place}[{column_name}]"
        assert column.equals(expected_column), f"{place}[{column_name}]"


@pytest.mark.parametrize("kind", (*CONTAINER_KINDS, "dataflow", "dataflow_gen2"))
def test_catalog_arrow_stream_matches_ipc_polars_and_duckdb(
    kind: str, artifact_paths: dict[str, Path], library: BloodPbiLibrary
) -> None:
    """All 12 catalog tables import via ArrowArrayStream and agree across PyArrow, Polars and DuckDB.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    source = artifact_paths[kind]
    ipc_streams = export_catalog(library, source, "ipc")

    with duckdb.connect() as connection:
        for table_name in CATALOG_TABLE_NAMES:
            expected = read_ipc(ipc_streams[table_name])
            with open_catalog_arrow_reader(library, source, table_name) as reader:
                schema = reader.schema
                imported = reader.read_all()

            imported.validate(full=True)
            assert schema.equals(expected.schema), table_name
            assert imported.schema.equals(expected.schema), table_name
            assert not any(field.nullable for field in imported.schema), table_name
            assert imported.equals(expected), table_name

            dataframe = polars.from_arrow(imported)
            assert isinstance(dataframe, polars.DataFrame)
            assert dataframe.columns == expected.column_names
            assert dataframe.height == expected.num_rows

            view_name = f"catalog_{table_name}"
            connection.register(view_name, imported)
            count_rows = connection.execute(f"SELECT count(*) FROM {view_name}").fetchall()
            assert count_rows == [(expected.num_rows,)], table_name
            connection.unregister(view_name)


def test_catalog_zero_row_table_yields_schema_and_no_batches(
    library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """A catalog table with zero rows exposes its full non-nullable schema and yields zero batches.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    model_path = tmp_path / "model.bim"
    model_path.write_text(fixture_builders.encode_json(fixture_builders.build_database_definition()), encoding="utf-8")

    with open_catalog_arrow_reader(library, model_path, "visuals") as reader:
        schema = reader.schema
        batches = list(reader)

    assert len(schema) > 0
    assert not any(field.nullable for field in schema)
    assert batches == []


def test_every_mit_sample_table_matches_pbixray_via_table_and_model_streams(library: BloodPbiLibrary) -> None:
    """All 91 MIT corpus tables (891,795 rows) match pbixray via both table and model ArrowArrayStreams.

    Args:
        library: The open library.
    """
    pbixray = pytest.importorskip("pbixray")
    table_count = 0
    row_count = 0

    for file_name in FILE_NAMES_WITH_MODEL:
        sample_path = SAMPLES_DIRECTORY / file_name
        reference = pbixray.PBIXRay(str(sample_path))
        table_names = [str(table_name) for table_name in reference.tables]
        assert sorted(table_names) == sorted(list_table_names(library, sample_path))

        with ModelSession(library, sample_path) as session:
            for table_name in session.tables():
                place = f"{file_name}: {table_name}"
                expected = pyarrow.Table.from_pandas(reference.get_table(table_name), preserve_index=False)

                with session.open_arrow_reader(table_name) as model_reader:
                    model_table = model_reader.read_all()
                assert_table_matches_pbixray(model_table, expected, f"model {place}")

                with open_table_arrow_reader(library, sample_path, table_name) as table_reader:
                    direct_table = table_reader.read_all()
                assert_table_matches_pbixray(direct_table, expected, f"table {place}")
                assert direct_table.equals(model_table), place

                table_count += 1
                row_count += model_table.num_rows

    assert (table_count, row_count) == (EXPECTED_TABLE_COUNT, EXPECTED_ROW_COUNT)


def test_child_column_stealing_survives_reader_session_mmap_close_and_gc(
    library: BloodPbiLibrary, synthetic_rows_path: Path
) -> None:
    """Imported Arrow tables, single surviving columns and Polars frames outlive reader, session and mmap.

    Args:
        library: The open library.
        synthetic_rows_path: The synthetic ABF file with all supported data types.
    """
    expected_values = fixture_builders.build_row_values(SYNTHETIC_ROW_COUNT)

    with synthetic_rows_path.open("rb") as file_handle:
        mapping = mmap.mmap(file_handle.fileno(), 0, access=mmap.ACCESS_READ)
        session = ModelSession(library, mapping, name=synthetic_rows_path.name)
        reader = session.open_arrow_reader(ROWS_TABLE_NAME, batch_rows=SYNTHETIC_CHUNK_ROWS)
        imported_table = reader.read_all()
        surviving_label = imported_table.column("Label")
        dataframe = polars.from_arrow(imported_table)

        reader.close()
        del reader
        session.close()
        del session
        mapping.close()
        del mapping

    gc.collect()

    imported_table.validate(full=True)
    assert imported_table.schema.equals(ROWS_SCHEMA)
    assert imported_table.to_pydict() == expected_values
    assert isinstance(dataframe, polars.DataFrame)
    assert dataframe.height == SYNTHETIC_ROW_COUNT
    assert dataframe["Label"].to_list() == expected_values["Label"]

    del imported_table
    del dataframe
    gc.collect()

    surviving_label.validate(full=True)
    assert surviving_label.to_pylist() == expected_values["Label"]


def test_early_stream_abandonment_is_safe(library: BloodPbiLibrary, synthetic_rows_path: Path) -> None:
    """Reading only the first batch and closing the stream early leaks nothing and never crashes.

    Args:
        library: The open library.
        synthetic_rows_path: The synthetic ABF file with 3,000 rows.
    """
    for _ in range(ABANDON_CYCLES):
        with open_table_arrow_reader(
            library, synthetic_rows_path, ROWS_TABLE_NAME, batch_rows=ABANDON_BATCH_ROWS
        ) as reader:
            first_batch = reader.read_next_batch()
            first_batch.validate(full=True)
            assert first_batch.num_rows == ABANDON_BATCH_ROWS

    with ModelSession(library, synthetic_rows_path) as session:
        for _ in range(ABANDON_CYCLES):
            with session.open_arrow_reader(ROWS_TABLE_NAME, batch_rows=ABANDON_BATCH_ROWS) as reader:
                first_batch = reader.read_next_batch()
                first_batch.validate(full=True)
                assert first_batch.num_rows == ABANDON_BATCH_ROWS

        with session.open_arrow_reader(ROWS_TABLE_NAME, batch_rows=ABANDON_BATCH_ROWS) as reader:
            full_table = reader.read_all()
        full_table.validate(full=True)
        assert full_table.num_rows == SYNTHETIC_ROW_COUNT


def test_zero_row_zero_column_projection_and_deflated_archive(
    library: BloodPbiLibrary, synthetic_rows_path: Path, deflated_pbix_path: Path
) -> None:
    """Empty tables, measure-only tables, projected columns and deflated .pbix archives all stream cleanly.

    Args:
        library: The open library.
        synthetic_rows_path: The synthetic ABF file.
        deflated_pbix_path: The deflate-compressed .pbix file.
    """
    with open_table_arrow_reader(library, synthetic_rows_path, EMPTY_TABLE_NAME) as empty_reader:
        empty_table = empty_reader.read_all()
    empty_table.validate(full=True)
    assert empty_table.num_rows == 0
    assert empty_table.schema.names == ROWS_SCHEMA.names

    measure_sample = SAMPLES_DIRECTORY / MEASURE_SAMPLE_NAME
    for table_name in MEASURE_TABLE_NAMES:
        with open_table_arrow_reader(library, measure_sample, table_name) as measure_reader:
            measure_schema = measure_reader.schema
            measure_batches = list(measure_reader)
        assert len(measure_schema) == 0
        assert measure_batches == []

        with ModelSession(library, measure_sample) as session:
            with session.open_arrow_reader(table_name) as model_measure_reader:
                assert len(model_measure_reader.schema) == 0
                assert list(model_measure_reader) == []

    projected_columns = ["Label", "Score", "Key", "Amount"]
    expected = fixture_builders.build_row_values(SYNTHETIC_ROW_COUNT)
    for source in (synthetic_rows_path, deflated_pbix_path):
        with open_table_arrow_reader(
            library, source, ROWS_TABLE_NAME, columns=projected_columns, batch_rows=SYNTHETIC_CHUNK_ROWS
        ) as reader:
            projected = reader.read_all()
        projected.validate(full=True)
        assert projected.column_names == projected_columns
        assert projected.to_pydict() == {name: expected[name] for name in projected_columns}

        with ModelSession(library, source) as session:
            with session.open_arrow_reader(
                ROWS_TABLE_NAME, columns=projected_columns, batch_rows=SYNTHETIC_CHUNK_ROWS
            ) as model_reader:
                model_projected = model_reader.read_all()
        model_projected.validate(full=True)
        assert model_projected.equals(projected)


def test_error_codes_leave_stream_release_null(
    library: BloodPbiLibrary, artifact_paths: dict[str, Path], synthetic_rows_path: Path
) -> None:
    """Every error return code leaves out_stream->release NULL even when pre-filled with sentinels.

    Args:
        library: The open library.
        artifact_paths: The fixture artifacts.
        synthetic_rows_path: The synthetic ABF file.
    """
    model_bytes = synthetic_rows_path.read_bytes()
    pbit_bytes = artifact_paths["pbit"].read_bytes()
    mashup_bytes = fixture_builders.build_data_mashup()

    catalog_cases: list[tuple[tuple[str, str, bytes, str], int]] = [
        (("x", "spreadsheet", b"{}", "tables"), -1),
        (("x", "", b"not a Power BI file", "tables"), -2),
        (("Sales.pbit", "", pbit_bytes, "calendars"), -3),
    ]
    for arguments, expected_code in catalog_cases:
        sentinel = build_sentinel_stream()
        with pytest.raises(BloodPbiError) as error:
            library.open_catalog_arrow_stream(*arguments, raw_stream=sentinel)
        assert error.value.return_code == expected_code
        assert sentinel.release is None

    table_cases: list[tuple[tuple[str, str, bytes, str, str, int], int]] = [
        (("Rows.abf", "xlsx", model_bytes, ROWS_TABLE_NAME, "", 0), -1),
        (("Rows.abf", "", model_bytes, ROWS_TABLE_NAME, "[]", 0), -1),
        (("Rows.abf", "", b"?", ROWS_TABLE_NAME, "", 0), -2),
        (("Rows.abf", "", model_bytes, "Nowhere", "", 0), -3),
        (("DataMashup", "dataMashup", mashup_bytes, ROWS_TABLE_NAME, "", 0), -5),
        (("Rows.abf", "", model_bytes, ROWS_TABLE_NAME, '["Key","Gone"]', 0), -6),
    ]
    for arguments, expected_code in table_cases:
        sentinel = build_sentinel_stream()
        with pytest.raises(BloodPbiError) as error:
            library.open_table_arrow_stream(*arguments, raw_stream=sentinel)
        assert error.value.return_code == expected_code
        assert sentinel.release is None

    with ModelSession(library, synthetic_rows_path) as session:
        model_cases: list[tuple[tuple[int, bytes, str, str, int], int]] = [
            ((0, model_bytes, ROWS_TABLE_NAME, "", 0), -1),
            ((session._handle, model_bytes[1:], ROWS_TABLE_NAME, "", 0), -1),
            ((session._handle, model_bytes, "Nowhere", "", 0), -3),
            ((session._handle, model_bytes, ROWS_TABLE_NAME, '["Gone"]', 0), -6),
        ]
        for arguments, expected_code in model_cases:
            sentinel = build_sentinel_stream()
            with pytest.raises(BloodPbiError) as error:
                library.open_model_arrow_stream(*arguments, raw_stream=sentinel)
            assert error.value.return_code == expected_code
            assert sentinel.release is None


def test_stale_model_arrow_stream_fails_cleanly_without_corrupting_state(
    library: BloodPbiLibrary, synthetic_rows_path: Path
) -> None:
    """Switching tables or closing a ModelSession invalidates any prior ArrowArrayStream cleanly.

    Args:
        library: The open library.
        synthetic_rows_path: The synthetic ABF file.
    """
    with ModelSession(library, synthetic_rows_path) as session:
        first_reader = session.open_arrow_reader(ROWS_TABLE_NAME, batch_rows=ABANDON_BATCH_ROWS)
        first_batch = first_reader.read_next_batch()
        assert first_batch.num_rows == ABANDON_BATCH_ROWS

        second_reader = session.open_arrow_reader(EMPTY_TABLE_NAME)
        with pytest.raises(pyarrow.ArrowInvalid, match="switched to another table"):
            first_reader.read_next_batch()
        first_reader.close()

        assert second_reader.read_all().num_rows == 0
        second_reader.close()

    session = ModelSession(library, synthetic_rows_path)
    dangling_reader = session.open_arrow_reader(ROWS_TABLE_NAME, batch_rows=ABANDON_BATCH_ROWS)
    session.close()
    with pytest.raises(pyarrow.ArrowInvalid, match="closed or invalid"):
        dangling_reader.read_next_batch()
    dangling_reader.close()


@pytest.mark.parametrize("mode", ["table", "model"])
def test_sparse_ten_gib_pbix_streams_under_memory_limit(
    mode: str,
    sparse_arrow_path: Path,
    record_property: pytest.RecordProperty,
) -> None:
    """Streaming a 10 GiB sparse ZIP64 .pbix via ArrowArrayStream stays far below 256 MiB peak RSS.

    Args:
        mode: Whether to stream through table_arrow_stream_open or model_arrow_stream_open.
        sparse_arrow_path: The 10 GiB sparse .pbix archive.
        record_property: The pytest recorder for peak memory telemetry.
    """
    tests_directory = str(Path(__file__).resolve().parent)
    result = subprocess.run(
        [sys.executable, "-c", SPARSE_PROBE_CODE, tests_directory, mode, str(sparse_arrow_path), ROWS_TABLE_NAME],
        capture_output=True,
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")

    measurement: dict[str, Any] = json.loads(result.stdout)
    record_property("peak_bytes", measurement["peak_bytes"])
    assert measurement["row_count"] == SPARSE_ROW_COUNT
    assert measurement["batch_count"] == -(-SPARSE_ROW_COUNT // 16_384)
    assert measurement["peak_bytes"] < MEMORY_LIMIT_BYTES
    assert ctypes.sizeof(RawArrowArrayStream) == 5 * ctypes.sizeof(ctypes.c_void_p)


def test_duckdb_and_polars_consume_table_arrow_stream_directly(
    library: BloodPbiLibrary, synthetic_rows_path: Path
) -> None:
    """DuckDB and Polars consume the VertiPaq ArrowArrayStream directly without IPC serialization.

    Args:
        library: The open library.
        synthetic_rows_path: The synthetic ABF file.
    """
    expected = fixture_builders.build_row_values(SYNTHETIC_ROW_COUNT)

    with duckdb.connect() as connection:
        with open_table_arrow_reader(
            library, synthetic_rows_path, ROWS_TABLE_NAME, batch_rows=SYNTHETIC_CHUNK_ROWS
        ) as reader:
            connection.register("readings_stream", reader)
            summary = connection.execute(
                'SELECT count(*), min("Key"), max("Key") FROM readings_stream'
            ).fetchall()
            connection.unregister("readings_stream")

    assert summary == [(SYNTHETIC_ROW_COUNT, min(expected["Key"]), max(expected["Key"]))]

    with ModelSession(library, synthetic_rows_path) as session:
        with (
            session.open_arrow_reader(ROWS_TABLE_NAME, batch_rows=SYNTHETIC_CHUNK_ROWS) as model_reader,
            duckdb.connect() as connection,
        ):
            connection.register("model_readings_stream", model_reader)
            model_summary = connection.execute(
                'SELECT count(*), min("Key"), max("Key") FROM model_readings_stream'
            ).fetchall()
            connection.unregister("model_readings_stream")

        assert model_summary == [(SYNTHETIC_ROW_COUNT, min(expected["Key"]), max(expected["Key"]))]

        with session.open_arrow_reader(ROWS_TABLE_NAME, batch_rows=SYNTHETIC_CHUNK_ROWS) as reader:
            dataframe = polars.from_arrow(reader.read_all())
    assert isinstance(dataframe, polars.DataFrame)
    assert dataframe.height == SYNTHETIC_ROW_COUNT
    assert dataframe.columns == ROWS_SCHEMA.names
