"""Reads exported tables with DuckDB and with the Arrow C++ library."""

from __future__ import annotations

import io
from pathlib import Path

import duckdb
import pyarrow
import pyarrow.ipc

DUCKDB_TYPES = {
    pyarrow.int64(): "BIGINT",
    pyarrow.float64(): "DOUBLE",
    pyarrow.bool_(): "BOOLEAN",
    pyarrow.string(): "VARCHAR",
    pyarrow.large_string(): "VARCHAR",
    pyarrow.decimal128(38, 4): "DECIMAL(38,4)",
    pyarrow.timestamp("ns"): "TIMESTAMP_NS",
    pyarrow.timestamp("us"): "TIMESTAMP",
}


def read_ipc(content: bytes | Path) -> pyarrow.Table:
    """Reads an Arrow IPC stream and checks that its batches are valid.

    Args:
        content: The bytes or the path of the stream.
    """
    source = pyarrow.BufferReader(content) if isinstance(content, bytes) else pyarrow.OSFile(str(content))
    with source, pyarrow.ipc.open_stream(source) as reader:
        table = reader.read_all()
    table.validate(full=True)
    return table


def read_parquet(content: bytes | Path) -> tuple[pyarrow.Table, list[str]]:
    """Reads a Parquet file with DuckDB and gives its rows and the DuckDB type of each column.

    Args:
        content: The bytes or the path of the file.
    """
    source = io.BytesIO(content) if isinstance(content, bytes) else str(content)
    with duckdb.connect() as connection:
        relation = connection.read_parquet(source)
        column_types = [str(column_type) for column_type in relation.types]
        return relation.to_arrow_table(), column_types


def assert_same_rows(parquet_content: bytes | Path, expected: pyarrow.Table) -> None:
    """Checks that DuckDB finds the columns, types, NULLs and rows of an Arrow table in a Parquet file.

    Args:
        parquet_content: The bytes or the path of the Parquet file.
        expected: The rows that the file has to hold.
    """
    table, column_types = read_parquet(parquet_content)
    assert table.column_names == expected.column_names
    assert column_types == [DUCKDB_TYPES[column_type] for column_type in expected.schema.types]
    assert table.num_rows == expected.num_rows
    assert [column.null_count for column in table.columns] == [column.null_count for column in expected.columns]
    assert table.cast(expected.schema).equals(expected)
