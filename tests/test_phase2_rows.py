"""Judges decoded table rows against pbixray, DuckDB and Arrow, through every way to export them."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import duckdb
import fixture_builders
import pyarrow
import pytest
from cabi_harness import BloodPbiError, BloodPbiLibrary, ModelSession, TableStream, inspect_artifact
from fixture_builders import EMPTY_TABLE_NAME, ROWS_TABLE_NAME
from table_readers import assert_same_rows, read_ipc
from test_external_judges import run_program, run_webassembly_host
from test_mit_corpus import FILE_NAMES_WITH_MODEL, SAMPLES_DIRECTORY

IDFX_FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "idfx-samples" / "synthetic_idfx_multi.abf"
EXPECTED_TABLE_COUNT = 91
EXPECTED_ROW_COUNT = 891_795
MEASURE_SAMPLE_NAME = "Sales_and_Returns_201912.pbix"
MEASURE_TABLE_NAMES = ("Analysis DAX", "Design DAX")
DECODE_FAILURE_CODE = -2
EXPORT_FAILURE_CODE = -4
CHUNK_ROWS = 997
SYNTHETIC_ROW_COUNT = 3_000
SYNTHETIC_CHUNK_ROWS = 700
SPARSE_ROW_COUNT = 200_000
SPARSE_SEGMENT_ROWS = 50_000
SPARSE_GAP_BLOCKS = 640
GIBIBYTE = 1024**3
MEMORY_LIMIT_BYTES = 256 * 1024**2
DISK_LIMIT_BYTES = 64 * 1024**2
ROWS_SCHEMA = pyarrow.schema(
    [
        ("Key", pyarrow.int64()),
        ("Big", pyarrow.int64()),
        ("Amount", pyarrow.decimal128(38, 4)),
        ("Sold On", pyarrow.timestamp("ns")),
        ("Founded", pyarrow.timestamp("us")),
        ("Is Open", pyarrow.bool_()),
        ("Score", pyarrow.float64()),
        ("Label", pyarrow.large_string()),
        ("Blank", pyarrow.large_string()),
    ]
)


def read_chunks(library: BloodPbiLibrary, source: Path, table_name: str, **options: Any) -> list[bytes]:
    """Reads every chunk of a table through the C ABI.

    Args:
        library: The open library.
        source: The file with the table.
        table_name: The table to read.
        options: The columns, the format and the batch size of the stream.
    """
    with TableStream(library, source, table_name, **options) as stream:
        return list(stream)


def read_table(library: BloodPbiLibrary, source: Path, table_name: str, **options: Any) -> pyarrow.Table:
    """Reads a table through the C ABI as one Arrow IPC stream.

    Args:
        library: The open library.
        source: The file with the table.
        table_name: The table to read.
        options: The columns and the batch size of the stream.
    """
    return read_ipc(b"".join(read_chunks(library, source, table_name, stream_format="ipc", **options)))


def list_table_names(library: BloodPbiLibrary, source: Path) -> list[str]:
    """Lists the tables of a model that have columns.

    Args:
        library: The open library.
        source: The file with the model.
    """
    model = inspect_artifact(library, source)["semantic_model"]
    return [
        table["name"] for table in model["tables"] if any(column["kind"] != "rowNumber" for column in table["columns"])
    ]


def export_with_program(program_path: Path, output_path: Path, source: Path, table_name: str, *options: str) -> bytes:
    """Exports a table with the command line program and reads the file back.

    Args:
        program_path: The program.
        output_path: The file to write.
        source: The file with the table.
        table_name: The table to export.
        options: More command line options.
    """
    result = run_program(program_path, "export-table", "--table", table_name, "--out", output_path, *options, source)
    assert result.returncode == 0, result.stderr
    assert result.stdout.decode("utf-8") == f"{output_path}\n"
    return output_path.read_bytes()


@pytest.fixture(scope="module")
def rows_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Writes a DataModel with rows of every type in several segments and partitions.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
    """
    path = tmp_path_factory.mktemp("rows") / "Rows.abf"
    files = fixture_builders.build_rows_model(SYNTHETIC_ROW_COUNT, segment_rows=400)
    path.write_bytes(fixture_builders.build_abf(files))
    return path


@pytest.fixture(scope="module")
def sparse_model() -> dict[str, bytes]:
    """Builds the files of the DataModel that the sparse archive stores."""
    return fixture_builders.build_rows_model(SPARSE_ROW_COUNT, segment_rows=SPARSE_SEGMENT_ROWS)


@pytest.fixture(scope="module")
def sparse_path(tmp_path_factory: pytest.TempPathFactory, sparse_model: dict[str, bytes]) -> Path:
    """Writes a ZIP64 .pbix file of 10 GiB that takes little space on the disk.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
        sparse_model: The files of the DataModel.
    """
    path = tmp_path_factory.mktemp("sparse") / "Sparse.pbix"
    fixture_builders.write_sparse_pbix(path, sparse_model, SPARSE_GAP_BLOCKS)
    return path


def run_memory_probe(*arguments: str | Path) -> dict[str, Any]:
    """Runs the memory probe in a process of its own.

    Args:
        arguments: The mode of the probe and what it measures.
    """
    probe_path = Path(__file__).with_name("memory_probe.py")
    result = subprocess.run([sys.executable, probe_path, *arguments], capture_output=True, check=False, timeout=300)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_every_sample_row_matches_pbixray(library: BloodPbiLibrary) -> None:
    """All 91 tables of the samples hold the names, types, NULLs and exact values that pbixray finds.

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

        for table_name in table_names:
            place = f"{file_name}: {table_name}"
            table = read_table(library, sample_path, table_name)
            expected = pyarrow.Table.from_pandas(reference.get_table(table_name), preserve_index=False)

            assert table.column_names == expected.column_names, place
            assert table.num_rows == expected.num_rows, place
            for column_name in table.column_names:
                column = table[column_name]
                expected_column = expected[column_name].cast(column.type)
                assert column.null_count == expected_column.null_count, f"{place}[{column_name}]"
                assert column.equals(expected_column), f"{place}[{column_name}]"
            table_count += 1
            row_count += table.num_rows

    assert (table_count, row_count) == (EXPECTED_TABLE_COUNT, EXPECTED_ROW_COUNT)


@pytest.mark.parametrize("file_name", FILE_NAMES_WITH_MODEL)
def test_sample_rows_do_not_depend_on_chunks(file_name: str, library: BloodPbiLibrary) -> None:
    """Every stream format and batch size gives the same rows to Arrow and DuckDB.

    Args:
        file_name: The file name of the sample.
        library: The open library.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    for table_name in list_table_names(library, sample_path):
        whole = read_table(library, sample_path, table_name)
        chunked = read_table(library, sample_path, table_name, batch_rows=CHUNK_ROWS)
        files = read_chunks(library, sample_path, table_name, stream_format="parquet", batch_rows=CHUNK_ROWS)
        batches = read_chunks(library, sample_path, table_name, stream_format="ipc_batches", batch_rows=CHUNK_ROWS)

        assert chunked.equals(whole), table_name
        assert_same_rows(b"".join(files), whole)
        assert len(batches) == -(-whole.num_rows // CHUNK_ROWS)
        if batches:
            assert pyarrow.concat_tables([read_ipc(batch) for batch in batches]).equals(whole), table_name


@pytest.mark.parametrize("file_name", FILE_NAMES_WITH_MODEL)
def test_sample_exports_are_the_same_bytes_everywhere(
    file_name: str, library: BloodPbiLibrary, command_line_path: Path, webassembly_path: Path, tmp_path: Path
) -> None:
    """The program and the WebAssembly module write the bytes that the C ABI gives, for every table.

    Args:
        file_name: The file name of the sample.
        library: The open library.
        command_line_path: The command line program.
        webassembly_path: The WebAssembly module.
        tmp_path: The folder of this test.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    for table_name in list_table_names(library, sample_path):
        for stream_format in ("parquet", "ipc"):
            expected = b"".join(read_chunks(library, sample_path, table_name, stream_format=stream_format))
            output_path = tmp_path / f"table.{stream_format}"
            options = ("--format", stream_format)

            assert export_with_program(command_line_path, output_path, sample_path, table_name, *options) == expected
            streamed = run_webassembly_host(webassembly_path, sample_path, table_name, stream_format)
            assert streamed.returncode == 0, streamed.stderr
            assert streamed.stdout == expected, table_name


def test_every_type_reads_back(library: BloodPbiLibrary, rows_path: Path) -> None:
    """The synthetic table gives the Python values that it was built from, with their types.

    Args:
        library: The open library.
        rows_path: The DataModel with rows.
    """
    table = read_table(library, rows_path, ROWS_TABLE_NAME)
    assert table.schema.equals(ROWS_SCHEMA)
    assert table.to_pydict() == fixture_builders.build_row_values(SYNTHETIC_ROW_COUNT)


@pytest.mark.parametrize("batch_rows", [1, CHUNK_ROWS, 65_536])
def test_row_groups_keep_nulls_and_values(batch_rows: int, library: BloodPbiLibrary, rows_path: Path) -> None:
    """DuckDB reads every type from one or many row groups, and each column is optional in the file.

    Args:
        batch_rows: The most rows of a row group.
        library: The open library.
        rows_path: The DataModel with rows.
    """
    options = {"batch_rows": batch_rows}
    expected = read_table(library, rows_path, ROWS_TABLE_NAME, **options)
    content = b"".join(read_chunks(library, rows_path, ROWS_TABLE_NAME, stream_format="parquet", **options))
    path = rows_path.with_name(f"rows-{batch_rows}.parquet")
    path.write_bytes(content)

    assert expected.to_pydict() == fixture_builders.build_row_values(SYNTHETIC_ROW_COUNT)
    assert_same_rows(path, expected)
    with duckdb.connect() as connection:
        repetitions = connection.execute(
            "SELECT DISTINCT repetition_type FROM parquet_schema($path) WHERE type IS NOT NULL", {"path": str(path)}
        ).fetchall()
        group_count = connection.execute(
            "SELECT count(DISTINCT row_group_id) FROM parquet_metadata($path)", {"path": str(path)}
        ).fetchone()
    assert repetitions == [("OPTIONAL",)]
    assert group_count == (-(-SYNTHETIC_ROW_COUNT // batch_rows),)


def test_batch_files_stand_alone(library: BloodPbiLibrary, rows_path: Path) -> None:
    """DuckDB and Arrow read each chunk of the batch formats as a file of its own.

    Args:
        library: The open library.
        rows_path: The DataModel with rows.
    """
    whole = read_table(library, rows_path, ROWS_TABLE_NAME)
    options = {"batch_rows": SYNTHETIC_CHUNK_ROWS}
    streams = read_chunks(library, rows_path, ROWS_TABLE_NAME, stream_format="ipc_batches", **options)
    files = read_chunks(library, rows_path, ROWS_TABLE_NAME, stream_format="parquet_batches", **options)

    assert len(streams) == len(files) == -(-SYNTHETIC_ROW_COUNT // SYNTHETIC_CHUNK_ROWS)
    for position, (stream, file) in enumerate(zip(streams, files, strict=True)):
        rows = whole.slice(position * SYNTHETIC_CHUNK_ROWS, SYNTHETIC_CHUNK_ROWS)
        assert read_ipc(stream).equals(rows)
        assert_same_rows(file, rows)


@pytest.mark.parametrize("columns", [["Label"], ["Score", "Key", "Founded"], list(reversed(ROWS_SCHEMA.names))])
def test_projection_keeps_its_order(
    columns: list[str], library: BloodPbiLibrary, command_line_path: Path, rows_path: Path, tmp_path: Path
) -> None:
    """The library and the program give the requested columns in the requested order.

    Args:
        columns: The columns to read.
        library: The open library.
        command_line_path: The command line program.
        rows_path: The DataModel with rows.
        tmp_path: The folder of this test.
    """
    expected = read_table(library, rows_path, ROWS_TABLE_NAME).select(columns)
    options = [option for column in columns for option in ("--column", column)]
    options += ["--batch-rows", str(SYNTHETIC_CHUNK_ROWS)]

    projected = read_table(library, rows_path, ROWS_TABLE_NAME, columns=columns, batch_rows=SYNTHETIC_CHUNK_ROWS)
    assert projected.equals(expected)
    for extension in ("parquet", "arrow"):
        export_with_program(command_line_path, tmp_path / f"rows.{extension}", rows_path, ROWS_TABLE_NAME, *options)
    assert_same_rows(tmp_path / "rows.parquet", expected)
    assert read_ipc(tmp_path / "rows.arrow").equals(expected)


def test_empty_table_keeps_its_types(
    library: BloodPbiLibrary, command_line_path: Path, webassembly_path: Path, rows_path: Path, tmp_path: Path
) -> None:
    """A table without rows has all of its columns in both formats, from every exporter.

    Args:
        library: The open library.
        command_line_path: The command line program.
        webassembly_path: The WebAssembly module.
        rows_path: The DataModel with rows.
        tmp_path: The folder of this test.
    """
    empty = read_table(library, rows_path, EMPTY_TABLE_NAME)
    assert empty.num_rows == 0
    assert empty.schema.names == ROWS_SCHEMA.names

    for extension in ("parquet", "ipc"):
        expected = b"".join(read_chunks(library, rows_path, EMPTY_TABLE_NAME, stream_format=extension))
        path = tmp_path / f"empty.{extension}"
        assert export_with_program(command_line_path, path, rows_path, EMPTY_TABLE_NAME) == expected
        assert run_webassembly_host(webassembly_path, rows_path, EMPTY_TABLE_NAME, extension).stdout == expected
    assert_same_rows(tmp_path / "empty.parquet", empty)
    assert read_ipc(tmp_path / "empty.ipc").equals(empty)


@pytest.mark.parametrize("table_name", MEASURE_TABLE_NAMES)
def test_table_without_columns_exports_as_arrow_only(
    table_name: str, library: BloodPbiLibrary, command_line_path: Path, webassembly_path: Path, tmp_path: Path
) -> None:
    """Parquet refuses a table that holds only measures and writes no file, and Arrow IPC keeps it empty.

    Args:
        table_name: The table that holds only measures.
        library: The open library.
        command_line_path: The command line program.
        webassembly_path: The WebAssembly module.
        tmp_path: The folder of this test.
    """
    sample_path = SAMPLES_DIRECTORY / MEASURE_SAMPLE_NAME
    assert table_name not in list_table_names(library, sample_path)

    for stream_format in ("parquet", "parquet_batches"):
        with pytest.raises(BloodPbiError) as refused:
            TableStream(library, sample_path, table_name, stream_format=stream_format)
        assert refused.value.return_code == EXPORT_FAILURE_CODE
    assert run_webassembly_host(webassembly_path, sample_path, table_name, "parquet").returncode != 0

    output_path = tmp_path / "measures.parquet"
    result = run_program(command_line_path, "export-table", "--table", table_name, "--out", output_path, sample_path)
    assert result.returncode == 2
    assert f"table {table_name}: has no columns" in result.stderr.decode("utf-8")
    assert result.stdout == b""
    assert list(tmp_path.iterdir()) == []

    table = read_table(library, sample_path, table_name)
    assert (table.num_columns, table.num_rows) == (0, 0)
    assert read_chunks(library, sample_path, table_name, stream_format="ipc_batches") == []
    exported = export_with_program(command_line_path, tmp_path / "measures.ipc", sample_path, table_name)
    assert read_ipc(exported).equals(table)
    assert run_webassembly_host(webassembly_path, sample_path, table_name, "ipc").stdout == exported


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (("--table", "Nowhere"), "has no table Nowhere"),
        (("--table", ROWS_TABLE_NAME, "--column", "Gone"), "has no column Gone"),
        (("--table", ROWS_TABLE_NAME, "--batch-rows", "0"), "--batch-rows"),
    ],
)
def test_program_refuses_without_an_output(
    options: tuple[str, ...], message: str, command_line_path: Path, rows_path: Path, tmp_path: Path
) -> None:
    """A refused export has status 2, names the reason and leaves the folder empty.

    Args:
        options: The command line options.
        message: The reason in the error message.
        command_line_path: The command line program.
        rows_path: The DataModel with rows.
        tmp_path: The folder of this test.
    """
    result = run_program(command_line_path, "export-table", *options, "--out", tmp_path / "rows.parquet", rows_path)
    assert result.returncode == 2
    assert message in result.stderr.decode("utf-8")
    assert result.stdout == b""
    assert list(tmp_path.iterdir()) == []


def test_sparse_archive_is_larger_than_memory(sparse_path: Path) -> None:
    """The sparse file has the size of a large report and takes little space on the disk.

    Args:
        sparse_path: The archive of 10 GiB.
    """
    status = sparse_path.stat()
    assert status.st_size > 10 * GIBIBYTE
    assert status.st_blocks * 512 < DISK_LIMIT_BYTES


@pytest.mark.parametrize("arguments", [("inspect",), ("export-table", "parquet"), ("export-table", "ipc")])
def test_program_reads_a_large_archive_in_little_memory(
    arguments: tuple[str, ...],
    command_line_path: Path,
    library: BloodPbiLibrary,
    sparse_path: Path,
    sparse_model: dict[str, bytes],
    tmp_path: Path,
    record_property: pytest.RecordProperty,
) -> None:
    """The program inspects and exports a .pbix file of 10 GiB far below 256 MiB.

    Args:
        arguments: The command, and the format of an export.
        command_line_path: The command line program.
        library: The open library.
        sparse_path: The archive of 10 GiB.
        sparse_model: The files of its DataModel.
        tmp_path: The folder of this test.
        record_property: The pytest recorder for the report.
    """
    command, *formats = arguments
    output_path = tmp_path / f"rows.{''.join(formats)}"
    options = ("--table", ROWS_TABLE_NAME, "--out", output_path) if formats else ()
    measurement = run_memory_probe("program", command_line_path, command, *options, sparse_path)
    record_property("peak_bytes", measurement["peak_bytes"])

    assert measurement["status"] == 0
    assert measurement["peak_bytes"] < MEMORY_LIMIT_BYTES
    if formats:
        plain_path = tmp_path / "Plain.abf"
        plain_path.write_bytes(fixture_builders.build_abf(sparse_model))
        expected = read_chunks(library, plain_path, ROWS_TABLE_NAME, stream_format=formats[0])
        assert output_path.read_bytes() == b"".join(expected)


@pytest.mark.parametrize("stream_format", ["ipc", "parquet", "ipc_batches", "parquet_batches"])
def test_library_streams_a_large_archive_in_little_memory(
    stream_format: str,
    library: BloodPbiLibrary,
    sparse_path: Path,
    sparse_model: dict[str, bytes],
    tmp_path: Path,
    record_property: pytest.RecordProperty,
) -> None:
    """The C ABI streams a mapped .pbix file of 10 GiB far below 256 MiB.

    Args:
        stream_format: The content of the chunks.
        library: The open library.
        sparse_path: The archive of 10 GiB.
        sparse_model: The files of its DataModel.
        tmp_path: The folder of this test.
        record_property: The pytest recorder for the report.
    """
    plain_path = tmp_path / "Plain.abf"
    plain_path.write_bytes(fixture_builders.build_abf(sparse_model))
    expected = b"".join(read_chunks(library, plain_path, ROWS_TABLE_NAME, stream_format=stream_format))

    measurement = run_memory_probe("stream", sparse_path, ROWS_TABLE_NAME, stream_format)
    record_property("peak_bytes", measurement["peak_bytes"])
    record_property("added_bytes", measurement["added_bytes"])

    assert measurement["row_count"] == SPARSE_ROW_COUNT
    assert measurement["digest"] == hashlib.sha256(expected).hexdigest()
    assert measurement["peak_bytes"] < MEMORY_LIMIT_BYTES


@pytest.mark.parametrize("file_name", FILE_NAMES_WITH_MODEL)
def test_model_session_and_export_tables_match_single_table_exports(
    file_name: str, library: BloodPbiLibrary, command_line_path: Path, tmp_path: Path
) -> None:
    """ModelSession and export-tables match TableStream byte-for-byte across the MIT corpus.

    Args:
        file_name: The file name of the sample.
        library: The open library.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    expected_names = list_table_names(library, sample_path)

    with ModelSession(library, sample_path) as session:
        ordered_names = session.tables()
        assert sorted(ordered_names) == sorted(expected_names)

        for stream_format in ("parquet", "ipc"):
            output_dir = tmp_path / stream_format
            result = run_program(
                command_line_path,
                "export-tables",
                "--out-dir",
                output_dir,
                "--format",
                stream_format,
                sample_path,
            )
            assert result.returncode == 0, result.stderr
            written_paths = [Path(line) for line in result.stdout.decode("utf-8").splitlines() if line]
            assert len(written_paths) == len(ordered_names)

            for table_name, written_path in zip(ordered_names, written_paths, strict=True):
                expected = b"".join(read_chunks(library, sample_path, table_name, stream_format=stream_format))
                assert session.read_table(table_name, stream_format=stream_format) == expected, table_name
                assert written_path.read_bytes() == expected, table_name


@pytest.mark.parametrize("stream_format", ["parquet", "ipc"])
def test_program_export_tables_reads_large_archive_in_little_memory(
    stream_format: str,
    command_line_path: Path,
    library: BloodPbiLibrary,
    sparse_path: Path,
    sparse_model: dict[str, bytes],
    tmp_path: Path,
    record_property: pytest.RecordProperty,
) -> None:
    """The export-tables command streams all tables of a 10 GiB ZIP64 archive under 256 MiB RSS.

    Args:
        stream_format: Output format for export-tables.
        command_line_path: The command line program.
        library: The open library.
        sparse_path: The archive of 10 GiB.
        sparse_model: The files of its DataModel.
        tmp_path: The folder of this test.
        record_property: The pytest recorder for the report.
    """
    output_dir = tmp_path / f"tables-{stream_format}"
    measurement = run_memory_probe(
        "program",
        command_line_path,
        "export-tables",
        "--out-dir",
        output_dir,
        "--format",
        stream_format,
        sparse_path,
    )
    record_property("peak_bytes", measurement["peak_bytes"])

    assert measurement["status"] == 0
    assert measurement["peak_bytes"] < MEMORY_LIMIT_BYTES

    plain_path = tmp_path / "Plain.abf"
    plain_path.write_bytes(fixture_builders.build_abf(sparse_model))
    with ModelSession(library, sparse_path) as session:
        assert sorted(session.tables()) == sorted([ROWS_TABLE_NAME, EMPTY_TABLE_NAME])
        for table_name in (ROWS_TABLE_NAME, EMPTY_TABLE_NAME):
            expected = b"".join(read_chunks(library, plain_path, table_name, stream_format=stream_format))
            assert session.read_table(table_name, stream_format=stream_format) == expected
            assert (output_dir / f"{table_name}.{stream_format}").read_bytes() == expected


def test_synthetic_idfx_matches_legacy_idf_everywhere(
    library: BloodPbiLibrary,
    command_line_path: Path,
    webassembly_path: Path,
    rows_path: Path,
    tmp_path: Path,
) -> None:
    """Inline-metadata .idfx partitions match separate .idf and .idfmeta files byte-for-byte.

    Args:
        library: The open library.
        command_line_path: The command line program.
        webassembly_path: The WebAssembly module.
        rows_path: The legacy .idf DataModel.
        tmp_path: The folder of this test.
    """
    idfx_path = tmp_path / "RowsIdfx.abf"
    idfx_files = fixture_builders.build_rows_model(SYNTHETIC_ROW_COUNT, segment_rows=400, inline_idfx=True)
    idfx_path.write_bytes(fixture_builders.build_abf(idfx_files))

    legacy_artifact = inspect_artifact(library, rows_path)
    idfx_artifact = inspect_artifact(library, idfx_path)
    assert idfx_artifact["diagnostics"] == []

    legacy_tables = {table["table"]: table for table in legacy_artifact["storage"]["tables"]}
    idfx_tables = {table["table"]: table for table in idfx_artifact["storage"]["tables"]}
    assert set(idfx_tables) == set(legacy_tables)
    assert idfx_tables[ROWS_TABLE_NAME]["row_count"] == SYNTHETIC_ROW_COUNT
    assert idfx_tables[ROWS_TABLE_NAME]["total_bytes"] == legacy_tables[ROWS_TABLE_NAME]["total_bytes"]

    for legacy_col, idfx_col in zip(
        legacy_tables[ROWS_TABLE_NAME]["columns"],
        idfx_tables[ROWS_TABLE_NAME]["columns"],
        strict=True,
    ):
        assert idfx_col["column"] == legacy_col["column"]
        assert idfx_col["data_bytes"] == legacy_col["data_bytes"]
        assert idfx_col["dictionary_bytes"] == legacy_col["dictionary_bytes"]
        assert idfx_col["total_bytes"] == legacy_col["total_bytes"]
        assert idfx_col["physical_encoding"] == legacy_col["physical_encoding"]
        assert idfx_col["segment_count"] == 8
        assert idfx_col["partition_count"] == 2
        assert idfx_col["packed_row_count"] + idfx_col["rle_row_count"] == SYNTHETIC_ROW_COUNT

    for stream_format in ("parquet", "ipc"):
        expected = b"".join(read_chunks(library, rows_path, ROWS_TABLE_NAME, stream_format=stream_format))
        actual = b"".join(read_chunks(library, idfx_path, ROWS_TABLE_NAME, stream_format=stream_format))
        assert actual == expected

        exported = export_with_program(
            command_line_path,
            tmp_path / f"idfx.{stream_format}",
            idfx_path,
            ROWS_TABLE_NAME,
            "--format",
            stream_format,
        )
        assert exported == expected

        streamed = run_webassembly_host(webassembly_path, idfx_path, ROWS_TABLE_NAME, stream_format)
        assert streamed.returncode == 0, streamed.stderr
        assert streamed.stdout == expected


def test_real_microsoft_idfx_fixture_decodes_and_exports_cleanly(
    library: BloodPbiLibrary,
    command_line_path: Path,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """Real Microsoft msmdsrv.exe .idfx archive inspects and exports identically across all frontends.

    Args:
        library: The open library.
        command_line_path: The command line program.
        webassembly_path: The WebAssembly module.
        tmp_path: The folder of this test.
    """
    assert IDFX_FIXTURE_PATH.is_file()
    artifact = inspect_artifact(library, IDFX_FIXTURE_PATH)
    assert artifact["diagnostics"] == []

    tables_by_name = {table["table"]: table for table in artifact["storage"]["tables"]}
    assert set(tables_by_name) == {"Regions", "SyntheticOrders", "EmptyItems"}
    assert tables_by_name["Regions"]["row_count"] == 4
    assert tables_by_name["SyntheticOrders"]["row_count"] == 2500
    assert tables_by_name["SyntheticOrders"]["relationship_bytes"] == 16
    assert tables_by_name["EmptyItems"]["row_count"] == 0

    orders_columns = {column["column"]: column for column in tables_by_name["SyntheticOrders"]["columns"]}
    assert orders_columns["OrderId"]["data_bytes"] == 4152
    assert orders_columns["OrderId"]["segment_count"] == 1
    assert orders_columns["OrderId"]["packed_row_count"] == 2500
    assert orders_columns["OrderId"]["physical_encoding"] == "VALUE"
    assert orders_columns["AccountNumber"]["rle_row_count"] == 147
    assert orders_columns["AccountNumber"]["has_nulls"] is True
    assert orders_columns["Region"]["rle_row_count"] == 2353
    assert orders_columns["Notes"]["physical_encoding"] == "HASH"

    orders = read_table(library, IDFX_FIXTURE_PATH, "SyntheticOrders")
    assert orders.num_rows == 2500
    assert orders.schema.field("OrderDate").type == pyarrow.timestamp("us")
    assert orders.schema.field("Amount").type == pyarrow.decimal128(38, 4)

    rows_by_id = {
        row["OrderId"]: row
        for row in (
            dict(zip(orders.column_names, values, strict=True))
            for values in zip(*(orders[name].to_pylist() for name in orders.column_names), strict=True)
        )
    }
    assert len(rows_by_id) == 2500
    assert rows_by_id[2]["OrderDate"] == datetime(1677, 9, 20)
    assert rows_by_id[5]["OrderDate"] == datetime(2024, 1, 15)
    assert rows_by_id[7]["OrderDate"] == datetime(2262, 4, 12)
    assert rows_by_id[8]["OrderDate"] == datetime(9999, 12, 31)
    assert rows_by_id[17]["AccountNumber"] is None
    assert rows_by_id[17]["Amount"] == Decimal("-41.2500")
    assert rows_by_id[23]["Amount"] is None
    assert rows_by_id[37]["Notes"] is None

    regions = read_table(library, IDFX_FIXTURE_PATH, "Regions")
    assert regions.to_pydict() == {"Region": ["North", "South", "East", "West"], "Zone": [1, 2, 3, 4]}

    empty = read_table(library, IDFX_FIXTURE_PATH, "EmptyItems")
    assert empty.num_rows == 0
    assert empty.column_names == ["Id", "Label"]

    for table_name in ("Regions", "SyntheticOrders", "EmptyItems"):
        expected_parquet = b"".join(read_chunks(library, IDFX_FIXTURE_PATH, table_name, stream_format="parquet"))
        cli_parquet = export_with_program(
            command_line_path,
            tmp_path / f"{table_name}.parquet",
            IDFX_FIXTURE_PATH,
            table_name,
            "--format",
            "parquet",
        )
        assert cli_parquet == expected_parquet
        assert_same_rows(cli_parquet, read_table(library, IDFX_FIXTURE_PATH, table_name))

        wasm_result = run_webassembly_host(webassembly_path, IDFX_FIXTURE_PATH, table_name, "parquet")
        assert wasm_result.returncode == 0, wasm_result.stderr
        assert wasm_result.stdout == expected_parquet


def test_corrupt_idfx_fails_closed(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """Truncated or invalid inline metadata in an .idfx partition is refused cleanly.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    files = fixture_builders.build_rows_model(12, segment_rows=6, inline_idfx=True)
    first_idfx = next(name for name in files if name.endswith(".idfx"))
    files[first_idfx] = b"corrupt-idfx-payload-without-cp-header" + (16).to_bytes(8, "little")
    corrupt_path = tmp_path / "CorruptIdfx.abf"
    corrupt_path.write_bytes(fixture_builders.build_abf(files))

    with pytest.raises(BloodPbiError) as refused:
        TableStream(library, corrupt_path, ROWS_TABLE_NAME)
    assert refused.value.return_code == DECODE_FAILURE_CODE


def test_sparse_idfx_archive_stays_under_memory_limit(
    library: BloodPbiLibrary,
    command_line_path: Path,
    tmp_path: Path,
    record_property: pytest.RecordProperty,
) -> None:
    """A 10 GiB ZIP64 .pbix with .idfx partitions inspects and exports below 256 MiB RSS.

    Args:
        library: The open library.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
        record_property: The pytest recorder for the report.
    """
    idfx_model = fixture_builders.build_rows_model(SPARSE_ROW_COUNT, segment_rows=SPARSE_SEGMENT_ROWS, inline_idfx=True)
    sparse_idfx_path = tmp_path / "SparseIdfx.pbix"
    fixture_builders.write_sparse_pbix(sparse_idfx_path, idfx_model, SPARSE_GAP_BLOCKS)

    inspect_measurement = run_memory_probe("program", command_line_path, "inspect", sparse_idfx_path)
    assert inspect_measurement["status"] == 0
    assert inspect_measurement["peak_bytes"] < MEMORY_LIMIT_BYTES

    output_path = tmp_path / "sparse_idfx.parquet"
    export_measurement = run_memory_probe(
        "program",
        command_line_path,
        "export-table",
        "--table",
        ROWS_TABLE_NAME,
        "--out",
        output_path,
        sparse_idfx_path,
    )
    record_property("peak_bytes", export_measurement["peak_bytes"])
    assert export_measurement["status"] == 0
    assert export_measurement["peak_bytes"] < MEMORY_LIMIT_BYTES

    plain_path = tmp_path / "PlainIdfx.abf"
    plain_path.write_bytes(fixture_builders.build_abf(idfx_model))
    expected = b"".join(read_chunks(library, plain_path, ROWS_TABLE_NAME, stream_format="parquet"))
    assert output_path.read_bytes() == expected


def test_interleaved_large_single_threaded_xpress9_export(
    library: BloodPbiLibrary,
    command_line_path: Path,
    tmp_path: Path,
    record_property: pytest.RecordProperty,
) -> None:
    """A >40 MiB SingleThreaded XPress9 multi-table model exports identically under bounded memory.

    Args:
        library: The open library.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
        record_property: The pytest recorder for the report.
    """
    pytest.importorskip("xpress9")
    files = fixture_builders.build_interleaved_multitable_files(table_count=6, row_count=32)
    plain_image = fixture_builders.build_abf(files)
    assert len(plain_image) > 40 * 1024 * 1024

    plain_path = tmp_path / "InterleavedPlain.abf"
    plain_path.write_bytes(plain_image)
    compressed_path = tmp_path / "InterleavedSingleThreaded.abf"
    compressed_path.write_bytes(fixture_builders.compress_abf(plain_image, is_multithreaded=False))

    inspect_measurement = run_memory_probe("program", command_line_path, "inspect", compressed_path)
    assert inspect_measurement["status"] == 0
    assert inspect_measurement["peak_bytes"] < MEMORY_LIMIT_BYTES

    output_directory = tmp_path / "exported_tables"
    export_measurement = run_memory_probe(
        "program",
        command_line_path,
        "export-tables",
        "--out-dir",
        output_directory,
        "--format",
        "ipc",
        compressed_path,
    )
    record_property("peak_bytes", export_measurement["peak_bytes"])
    assert export_measurement["status"] == 0
    assert export_measurement["peak_bytes"] < MEMORY_LIMIT_BYTES

    with ModelSession(library, compressed_path) as session:
        table_names = session.tables()
        assert len(table_names) == 6
        for table_name in table_names:
            expected = b"".join(read_chunks(library, plain_path, table_name, stream_format="ipc"))
            assert b"".join(session.iter_table(table_name, stream_format="ipc")) == expected
            assert (output_directory / f"{table_name}.ipc").read_bytes() == expected
