"""Differential tests verifying Parquet V2, Zstd, dictionaries, page indexes and CLI stdout."""

from __future__ import annotations

import io
import math
import sqlite3
import struct
import subprocess
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import fixture_builders
import polars
import pyarrow
import pyarrow.ipc
import pyarrow.parquet
import pytest
from fixture_builders import RowColumn
from test_external_judges import run_program

ANALYTICAL_TABLE_NAME = "Analytical"
ANALYTICAL_ROW_COUNT = 46_000
FOUR_PAGE_ROW_COUNT = 65_536
EXPECTED_THREE_PAGE_ROWS = [0, 20_480, 40_960]
EXPECTED_FOUR_PAGE_ROWS = [0, 20_480, 40_960, 61_440]
STAT_TRUNCATE_BYTES = 64


def read_varint(data: bytes, offset: int) -> tuple[int, int]:
    """Reads one unsigned LEB128 varint from data starting at offset.

    Args:
        data: The serialized Thrift bytes.
        offset: The starting byte index.
    """
    value = 0
    shift = 0
    while True:
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            return value, offset
        shift += 7


def zigzag_decode(value: int) -> int:
    """Decodes a Thrift compact zigzag-encoded signed integer.

    Args:
        value: The unsigned zigzag value.
    """
    return (value >> 1) ^ -(value & 1)


def decode_thrift_struct(data: bytes, offset: int = 0) -> tuple[dict[int, Any], int]:
    """Decodes one Thrift compact struct into a mapping of field identifier to value.

    Args:
        data: The serialized Thrift bytes.
        offset: The starting byte index.
    """
    fields: dict[int, Any] = {}
    last_id = 0
    while True:
        header = data[offset]
        offset += 1
        if header == 0:
            return fields, offset
        delta = (header >> 4) & 0x0F
        wire_type = header & 0x0F
        if delta == 0:
            raw_id, offset = read_varint(data, offset)
            field_id = zigzag_decode(raw_id)
        else:
            field_id = last_id + delta
        last_id = field_id
        fields[field_id], offset = decode_thrift_value(data, offset, wire_type)


def decode_thrift_value(data: bytes, offset: int, wire_type: int) -> tuple[Any, int]:
    """Decodes one Thrift compact value of the given wire type.

    Args:
        data: The serialized Thrift bytes.
        offset: The starting byte index.
        wire_type: The Thrift compact wire type code.
    """
    if wire_type == 1:
        return True, offset
    if wire_type == 2:
        return False, offset
    if wire_type in (4, 5, 6):
        raw_value, offset = read_varint(data, offset)
        return zigzag_decode(raw_value), offset
    if wire_type == 8:
        length, offset = read_varint(data, offset)
        return data[offset : offset + length], offset + length
    if wire_type == 9:
        list_header = data[offset]
        offset += 1
        count = (list_header >> 4) & 0x0F
        elem_type = list_header & 0x0F
        if count == 15:
            count, offset = read_varint(data, offset)
        items: list[Any] = []
        for _ in range(count):
            if elem_type in (1, 2):
                items.append(data[offset] == 1)
                offset += 1
            else:
                item, offset = decode_thrift_value(data, offset, elem_type)
                items.append(item)
        return items, offset
    if wire_type == 12:
        return decode_thrift_struct(data, offset)
    raise AssertionError(f"Unsupported Thrift wire type {wire_type}")


def decode_parquet_footer(file_bytes: bytes) -> dict[int, Any]:
    """Decodes the Parquet FileMetaData Thrift struct from raw file bytes.

    Args:
        file_bytes: The complete Parquet file bytes.
    """
    assert file_bytes[:4] == b"PAR1"
    assert file_bytes[-4:] == b"PAR1"
    footer_length = struct.unpack("<I", file_bytes[-8:-4])[0]
    footer_start = len(file_bytes) - 8 - footer_length
    footer, _ = decode_thrift_struct(file_bytes, footer_start)
    return footer


def build_analytical_columns(row_count: int) -> list[RowColumn]:
    """Builds multi-page columns covering V2 dictionary, fallback, NaN, signed zero, decimals and UTF-8.

    Args:
        row_count: The number of rows to generate.
    """
    rows = range(row_count)
    categories = (-500, -10, -1, 0, 1, 42, 9999)
    decimals = (
        Decimal("-999999.1234"),
        Decimal("-0.0001"),
        Decimal("0.0000"),
        Decimal("12345.6789"),
        Decimal("922337203685477.5807"),
    )
    timestamps = (
        datetime(1969, 12, 31, 23, 59, 59),
        datetime(1970, 1, 1, 0, 0, 0),
        datetime(2024, 2, 29, 18, 30, 0),
        datetime(2026, 12, 29, 10, 0, 0),
    )
    long_prefix = "Gr\N{LATIN SMALL LETTER O WITH DIAERESIS}\N{LATIN SMALL LETTER SHARP S}e-" + ("x" * 62)
    long_strings = tuple(
        f"{long_prefix}-{index:02d}-\N{GRINNING FACE}" for index in range(6)
    )
    unique_suffix = "y" * 70
    unique_strings = tuple(f"u-{row:06d}-{unique_suffix}" for row in rows)

    category_positions = tuple(
        None if 20_480 <= row < 40_960 else row % len(categories) for row in rows
    )
    decimal_positions = tuple(None if row % 13 == 5 else row % len(decimals) for row in rows)
    time_positions = tuple(None if row % 17 == 3 else row % len(timestamps) for row in rows)
    flag_positions = tuple(None if row % 11 == 2 else row % 2 for row in rows)
    score_values = (-0.0, 0.0, -12.5, 42.25)
    score_positions = tuple(None if row % 19 == 7 else row % len(score_values) for row in rows)
    nan_values = (-1.0, float("nan"), 1.0)
    nan_positions = tuple(row % len(nan_values) for row in rows)
    long_positions = tuple(None if row % 23 == 4 else row % len(long_strings) for row in rows)

    return [
        RowColumn("RowKey", "int64", range(-23_000, row_count - 23_000), tuple(rows)),
        RowColumn("CategoryId", "int64", categories, category_positions),
        RowColumn("DecimalVal", "decimal", decimals, decimal_positions),
        RowColumn("EventTime", "dateTime", timestamps, time_positions),
        RowColumn("FlagVal", "boolean", (False, True), flag_positions),
        RowColumn("ScoreVal", "double", score_values, score_positions),
        RowColumn("NanScore", "double", nan_values, nan_positions),
        RowColumn("LongUtf8", "string", long_strings, long_positions),
        RowColumn("UniqueLongText", "string", unique_strings, tuple(rows)),
        RowColumn("AllNullText", "string", (), tuple(None for _ in rows)),
    ]


def build_custom_abf(table_name: str, columns: list[RowColumn], segment_rows: int = 20_000) -> bytes:
    """Builds an uncompressed ABF model containing one custom table plus a zero-column measure table.

    Args:
        table_name: The data table name.
        columns: The columns to store in the table.
        segment_rows: Maximum rows per VertiPaq segment.
    """
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA page_size = 4096")
    connection.executescript(fixture_builders.METADATA_SCHEMA + fixture_builders.ROWS_SCHEMA)
    connection.execute("INSERT INTO [Model] (ID, Name, Culture) VALUES (1, 'Model', 'en-US')")
    connection.execute(
        "INSERT INTO [Table] (ID, ModelID, Name, SystemFlags) VALUES (2, 1, ?, 0)", (table_name,)
    )
    for partition in range(fixture_builders.ROWS_PARTITION_COUNT):
        identifier = 20 + partition
        connection.execute(
            "INSERT INTO [Partition] (ID, TableID, Name, Type, PartitionStorageID) VALUES (?, 2, ?, 4, ?)",
            (identifier, f"Part {partition}", identifier),
        )
        connection.execute(
            "INSERT INTO [PartitionStorage] VALUES (?, ?, ?)",
            (identifier, identifier, fixture_builders.ROWS_PARTITION_COUNT - partition),
        )

    files: dict[str, bytes] = {}
    for position, column in enumerate(columns):
        fixture_builders.add_row_column(connection, files, 2, position, column, segment_rows)

    connection.execute(
        "INSERT INTO [Table] (ID, ModelID, Name, SystemFlags) VALUES (3, 1, ?, 0)",
        (fixture_builders.MEASURE_TABLE_NAME,),
    )
    connection.commit()
    metadata = connection.serialize()
    connection.close()

    model_files = {
        f"{fixture_builders.DATABASE_NAME}.db.xml": fixture_builders.build_database_xml(
            fixture_builders.COMPATIBILITY_LEVEL
        ),
        "metadata.sqlitedb": metadata,
        **files,
    }
    return fixture_builders.build_abf(model_files)


@pytest.fixture(scope="module")
def analytical_abf_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Writes a 46,000-row multi-page synthetic ABF covering all analytical Parquet V2 features.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
    """
    path = tmp_path_factory.mktemp("analytical") / "Analytical.abf"
    path.write_bytes(build_custom_abf(ANALYTICAL_TABLE_NAME, build_analytical_columns(ANALYTICAL_ROW_COUNT)))
    return path


@pytest.fixture(scope="module")
def analytical_parquet_path(
    tmp_path_factory: pytest.TempPathFactory, command_line_path: Path, analytical_abf_path: Path
) -> Path:
    """Exports the 46,000-row synthetic table to a Parquet V2 file with a single 65,536-row batch.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
        command_line_path: The built bloodpbi binary.
        analytical_abf_path: The synthetic ABF path.
    """
    output_path = tmp_path_factory.mktemp("analytical_parquet") / "Analytical.parquet"
    result = run_program(
        command_line_path,
        "export-table",
        "--table",
        ANALYTICAL_TABLE_NAME,
        "--out",
        output_path,
        "--batch-rows",
        "65536",
        analytical_abf_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.decode("utf-8") == f"{output_path}\n"
    return output_path


def test_parquet_v2_metadata_compression_dictionaries_and_statistics(analytical_parquet_path: Path) -> None:
    """Parquet V2 writes version 2, Zstd, RLE_DICTIONARY on low-cardinality columns, and exact statistics.

    Args:
        analytical_parquet_path: The exported 46,000-row Parquet V2 file.
    """
    parquet_file = pyarrow.parquet.ParquetFile(analytical_parquet_path)
    metadata = parquet_file.metadata

    assert metadata.format_version.startswith("2.")
    assert metadata.num_row_groups == 1
    assert metadata.num_rows == ANALYTICAL_ROW_COUNT

    row_group = metadata.row_group(0)
    columns_by_name = {
        row_group.column(index).path_in_schema: row_group.column(index)
        for index in range(row_group.num_columns)
    }

    for name, column in columns_by_name.items():
        assert column.compression == "ZSTD", name
        assert column.statistics is not None, name

    dictionary_columns = ("CategoryId", "DecimalVal", "EventTime", "ScoreVal", "NanScore", "LongUtf8")
    plain_columns = ("RowKey", "FlagVal", "UniqueLongText", "AllNullText")

    for name in dictionary_columns:
        column = columns_by_name[name]
        assert column.has_dictionary_page, name
        assert "RLE_DICTIONARY" in column.encodings, name
        assert column.statistics.has_distinct_count, name

    for name in plain_columns:
        column = columns_by_name[name]
        assert not column.has_dictionary_page, name
        assert "RLE_DICTIONARY" not in column.encodings, name

    assert columns_by_name["RowKey"].statistics.min == -23_000
    assert columns_by_name["RowKey"].statistics.max == ANALYTICAL_ROW_COUNT - 23_001
    assert columns_by_name["CategoryId"].statistics.null_count == 20_480
    assert columns_by_name["CategoryId"].statistics.distinct_count == 7
    assert columns_by_name["CategoryId"].statistics.min == -500
    assert columns_by_name["CategoryId"].statistics.max == 9999
    assert columns_by_name["DecimalVal"].statistics.min == Decimal("-999999.1234")
    assert columns_by_name["DecimalVal"].statistics.max == Decimal("922337203685477.5807")
    assert columns_by_name["FlagVal"].statistics.min is False
    assert columns_by_name["FlagVal"].statistics.max is True
    assert columns_by_name["ScoreVal"].statistics.min == -12.5
    assert columns_by_name["ScoreVal"].statistics.max == 42.25
    assert not columns_by_name["NanScore"].statistics.has_min_max
    assert not columns_by_name["AllNullText"].statistics.has_min_max
    assert columns_by_name["AllNullText"].statistics.null_count == ANALYTICAL_ROW_COUNT

    long_stats = columns_by_name["LongUtf8"].statistics
    assert long_stats.has_min_max
    assert len(long_stats.min_raw) <= STAT_TRUNCATE_BYTES
    assert len(long_stats.max_raw) <= STAT_TRUNCATE_BYTES
    min_text = long_stats.min_raw.decode("utf-8")
    max_text = long_stats.max_raw.decode("utf-8")
    table = pyarrow.parquet.read_table(analytical_parquet_path, columns=["LongUtf8"])
    non_null_texts = [value for value in table["LongUtf8"].to_pylist() if value is not None]
    assert min_text <= min(non_null_texts)
    assert max_text >= max(non_null_texts)


def test_parquet_v2_column_index_and_offset_index_structure(
    analytical_parquet_path: Path, command_line_path: Path, tmp_path: Path
) -> None:
    """ColumnIndex and OffsetIndex record valid spans, boundary order, null pages and 20,480-row boundaries.

    Args:
        analytical_parquet_path: The 46,000-row Parquet V2 file.
        command_line_path: The built bloodpbi binary.
        tmp_path: Temporary test directory.
    """
    file_bytes = analytical_parquet_path.read_bytes()
    footer = decode_parquet_footer(file_bytes)
    assert footer[1] == 2

    chunks = footer[4][0][1]
    for column_chunk in chunks:
        meta = column_chunk[3]
        column_name = meta[3][0].decode("utf-8")
        offset_index_offset = column_chunk[4]
        offset_index_length = column_chunk[5]
        offset_index, _ = decode_thrift_struct(file_bytes, offset_index_offset)
        locations = offset_index[1]
        assert len(locations) >= 3, column_name
        assert locations[0][1] == meta[9], column_name
        if column_name != "UniqueLongText":
            assert [location[3] for location in locations] == EXPECTED_THREE_PAGE_ROWS, column_name

        chunk_start = meta.get(11, meta[9])
        chunk_end = chunk_start + meta[7]
        for location in locations:
            assert location[1] >= chunk_start
            assert location[1] + location[2] <= chunk_end
            page_header, payload_start = decode_thrift_struct(file_bytes, location[1])
            v2_header = page_header[8]
            def_len = v2_header.get(5, 0)
            is_compressed = v2_header.get(7, True)
            if is_compressed and location[2] > (payload_start - location[1]) + def_len:
                zstd_start = payload_start + def_len
                assert struct.unpack_from("<I", file_bytes, zstd_start)[0] == 0xFD2FB528
                frame_header_descriptor = file_bytes[zstd_start + 4]
                assert (frame_header_descriptor & 0x04) == 0, column_name

        if column_name == "NanScore":
            assert 6 not in column_chunk
            assert 7 not in column_chunk
            continue

        column_index, _ = decode_thrift_struct(file_bytes, column_chunk[6])
        assert len(column_index[1]) == len(locations), column_name
        assert len(column_index[5]) == len(locations), column_name
        if column_name == "RowKey":
            assert column_index[4] == 1
        if column_name == "CategoryId":
            assert column_index[1] == [False, True, False]
            assert column_index[5] == [0, 20_480, 0]
        if column_name == "LongUtf8":
            for min_bytes, max_bytes in zip(column_index[2], column_index[3], strict=True):
                assert len(min_bytes) <= STAT_TRUNCATE_BYTES
                assert len(max_bytes) <= STAT_TRUNCATE_BYTES
                min_bytes.decode("utf-8")
                max_bytes.decode("utf-8")

    four_page_abf = tmp_path / "FourPage.abf"
    four_page_columns = [RowColumn("Id", "int64", range(FOUR_PAGE_ROW_COUNT), tuple(range(FOUR_PAGE_ROW_COUNT)))]
    four_page_abf.write_bytes(build_custom_abf("FourPage", four_page_columns, segment_rows=32_768))
    four_page_parquet = tmp_path / "FourPage.parquet"
    result = run_program(
        command_line_path,
        "export-table",
        "--table",
        "FourPage",
        "--out",
        four_page_parquet,
        "--batch-rows",
        "65536",
        four_page_abf,
    )
    assert result.returncode == 0, result.stderr
    four_bytes = four_page_parquet.read_bytes()
    four_footer = decode_parquet_footer(four_bytes)
    four_chunk = four_footer[4][0][1][0]
    four_offset_index, _ = decode_thrift_struct(four_bytes, four_chunk[4])
    assert [location[3] for location in four_offset_index[1]] == EXPECTED_FOUR_PAGE_ROWS


def test_parquet_v2_filters_agree_across_duckdb_pyarrow_and_polars(analytical_parquet_path: Path) -> None:
    """Filtered queries against page indexes agree identically across DuckDB, PyArrow and Polars.

    Args:
        analytical_parquet_path: The 46,000-row Parquet V2 file.
    """
    full_arrow = pyarrow.parquet.read_table(analytical_parquet_path)
    full_polars = polars.read_parquet(analytical_parquet_path)
    assert full_arrow.num_rows == ANALYTICAL_ROW_COUNT
    assert full_polars.height == ANALYTICAL_ROW_COUNT

    with duckdb.connect() as connection:
        file_meta = connection.execute(
            "SELECT format_version, num_rows, num_row_groups FROM parquet_file_metadata($path)",
            {"path": str(analytical_parquet_path)},
        ).fetchone()
        assert file_meta == (2, ANALYTICAL_ROW_COUNT, 1)

        codecs = connection.execute(
            "SELECT DISTINCT compression FROM parquet_metadata($path)",
            {"path": str(analytical_parquet_path)},
        ).fetchall()
        assert codecs == [("ZSTD",)]

        duckdb_rows = connection.execute(
            "SELECT RowKey, CategoryId, DecimalVal, FlagVal, ScoreVal, LongUtf8 "
            "FROM read_parquet($path) "
            "WHERE RowKey >= 18000 AND RowKey < 22000 AND CategoryId = -500 AND FlagVal = true",
            {"path": str(analytical_parquet_path)},
        ).fetchall()

        duckdb_null_page_count = connection.execute(
            "SELECT count(*) FROM read_parquet($path) WHERE CategoryId IS NULL",
            {"path": str(analytical_parquet_path)},
        ).fetchone()
        assert duckdb_null_page_count == (20_480,)

        duckdb_decimal_min = connection.execute(
            "SELECT min(DecimalVal), max(DecimalVal) FROM read_parquet($path) WHERE DecimalVal < 0",
            {"path": str(analytical_parquet_path)},
        ).fetchone()
        assert duckdb_decimal_min == (Decimal("-999999.1234"), Decimal("-0.0001"))

        duckdb_nan_count = connection.execute(
            "SELECT count(*) FROM read_parquet($path) WHERE isnan(NanScore)",
            {"path": str(analytical_parquet_path)},
        ).fetchone()
        assert duckdb_nan_count == (ANALYTICAL_ROW_COUNT // 3,)

        duckdb_utf8_count = connection.execute(
            "SELECT count(*) FROM read_parquet($path) WHERE LongUtf8 LIKE '%-05-%'",
            {"path": str(analytical_parquet_path)},
        ).fetchone()

    arrow_filtered = pyarrow.parquet.read_table(
        analytical_parquet_path,
        columns=["RowKey", "CategoryId", "DecimalVal", "FlagVal", "ScoreVal", "LongUtf8"],
        filters=[("RowKey", ">=", 18_000), ("RowKey", "<", 22_000), ("CategoryId", "=", -500), ("FlagVal", "=", True)],
    )
    polars_filtered = (
        polars.scan_parquet(analytical_parquet_path)
        .filter(
            (polars.col("RowKey") >= 18_000)
            & (polars.col("RowKey") < 22_000)
            & (polars.col("CategoryId") == -500)
            & (polars.col("FlagVal") == True)
        )
        .select(["RowKey", "CategoryId", "DecimalVal", "FlagVal", "ScoreVal", "LongUtf8"])
        .collect()
    )

    assert len(duckdb_rows) == arrow_filtered.num_rows == polars_filtered.height
    assert len(duckdb_rows) > 0
    assert arrow_filtered.to_pydict() == polars_filtered.to_dict(as_series=False)

    polars_utf8_count = (
        polars.scan_parquet(analytical_parquet_path)
        .filter(polars.col("LongUtf8").str.contains("-05-"))
        .select(polars.len())
        .collect()
        .item()
    )
    assert duckdb_utf8_count == (polars_utf8_count,)
    assert polars_utf8_count > 0

    signed_zero_bits = {
        struct.unpack("<Q", struct.pack("<d", value))[0]
        for value in full_arrow["ScoreVal"].to_pylist()
        if value is not None and value == 0.0
    }
    assert signed_zero_bits == {0x0000_0000_0000_0000, 0x8000_0000_0000_0000}
    nan_count = sum(1 for value in full_arrow["NanScore"].to_pylist() if value is not None and math.isnan(value))
    assert nan_count == ANALYTICAL_ROW_COUNT // 3


def test_catalog_parquet_v2_roundtrip(
    command_line_path: Path, artifact_paths: dict[str, Path], tmp_path: Path
) -> None:
    """Catalog exports write Parquet V2 with Zstd and REQUIRED columns readable by PyArrow, DuckDB and Polars.

    Args:
        command_line_path: The built bloodpbi binary.
        artifact_paths: The shared fixture artifacts.
        tmp_path: Temporary test directory.
    """
    output_dir = tmp_path / "catalog"
    result = run_program(command_line_path, "export-catalog", "--out-dir", output_dir, artifact_paths["pbix"])
    assert result.returncode == 0, result.stderr

    parquet_files = sorted(output_dir.glob("*.parquet"))
    assert len(parquet_files) > 0
    for parquet_path in parquet_files:
        parquet_file = pyarrow.parquet.ParquetFile(parquet_path)
        assert parquet_file.metadata.format_version.startswith("2."), parquet_path.name
        if parquet_file.metadata.num_row_groups > 0:
            row_group = parquet_file.metadata.row_group(0)
            for index in range(row_group.num_columns):
                assert row_group.column(index).compression == "ZSTD", parquet_path.name
        arrow_table = pyarrow.parquet.read_table(parquet_path)
        polars_frame = polars.read_parquet(parquet_path)
        assert polars_frame.height == arrow_table.num_rows
        with duckdb.connect() as connection:
            duck_count = connection.execute(
                "SELECT count(*) FROM read_parquet($path)", {"path": str(parquet_path)}
            ).fetchone()
            assert duck_count == (arrow_table.num_rows,)


def test_cli_stdout_streaming_ipc_parquet_broken_pipe_and_validation(
    command_line_path: Path, analytical_abf_path: Path, analytical_parquet_path: Path, tmp_path: Path
) -> None:
    """CLI --out - streams Arrow IPC by default, honors --format parquet, handles broken pipe and validates first.

    Args:
        command_line_path: The built bloodpbi binary.
        analytical_abf_path: The 46,000-row synthetic ABF path.
        analytical_parquet_path: The reference Parquet V2 file.
        tmp_path: Temporary working directory.
    """
    expected_table = pyarrow.parquet.read_table(analytical_parquet_path)

    default_ipc = subprocess.run(
        [
            str(command_line_path),
            "export-table",
            "--table",
            ANALYTICAL_TABLE_NAME,
            "--out",
            "-",
            str(analytical_abf_path),
        ],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert default_ipc.returncode == 0, default_ipc.stderr
    assert default_ipc.stderr == b""
    assert not (tmp_path / "-").exists()
    ipc_arrow = pyarrow.ipc.open_stream(io.BytesIO(default_ipc.stdout)).read_all()
    ipc_polars = polars.read_ipc_stream(io.BytesIO(default_ipc.stdout))
    assert ipc_arrow.num_rows == expected_table.num_rows
    assert ipc_polars.height == expected_table.num_rows

    explicit_ipc = subprocess.run(
        [
            str(command_line_path),
            "export-table",
            "--table",
            ANALYTICAL_TABLE_NAME,
            "--out",
            "-",
            "--format",
            "ipc",
            str(analytical_abf_path),
        ],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert explicit_ipc.returncode == 0, explicit_ipc.stderr
    assert explicit_ipc.stdout == default_ipc.stdout

    stdout_parquet = subprocess.run(
        [
            str(command_line_path),
            "export-table",
            "--table",
            ANALYTICAL_TABLE_NAME,
            "--out",
            "-",
            "--format",
            "parquet",
            str(analytical_abf_path),
        ],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert stdout_parquet.returncode == 0, stdout_parquet.stderr
    assert stdout_parquet.stderr == b""
    assert not (tmp_path / "-").exists()
    assert stdout_parquet.stdout == analytical_parquet_path.read_bytes()
    assert polars.read_parquet(io.BytesIO(stdout_parquet.stdout)).height == ANALYTICAL_ROW_COUNT

    process = subprocess.Popen(
        [
            str(command_line_path),
            "export-table",
            "--table",
            ANALYTICAL_TABLE_NAME,
            "--out",
            "-",
            "--batch-rows",
            "1024",
            str(analytical_abf_path),
        ],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout is not None
    assert process.stderr is not None
    first_chunk = process.stdout.read(64)
    assert len(first_chunk) == 64
    process.stdout.close()
    stderr_output = process.stderr.read()
    process.stderr.close()
    return_code = process.wait(timeout=30)
    assert return_code == 0, stderr_output
    assert stderr_output == b""

    invalid_cases = (
        ("--table", "MissingTable"),
        ("--table", ANALYTICAL_TABLE_NAME, "--column", "MissingColumn"),
        ("--table", ANALYTICAL_TABLE_NAME, "--batch-rows", "0"),
        ("--table", fixture_builders.MEASURE_TABLE_NAME, "--format", "parquet"),
    )
    for extra_args in invalid_cases:
        failed = subprocess.run(
            [str(command_line_path), "export-table", *extra_args, "--out", "-", str(analytical_abf_path)],
            cwd=tmp_path,
            capture_output=True,
            check=False,
        )
        assert failed.returncode == 2
        assert failed.stdout == b""
        assert failed.stderr != b""
        assert not (tmp_path / "-").exists()
