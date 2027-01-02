"""Benchmarks bloodpbi against pbixray on large multi-million-row .pbix corpora."""

from __future__ import annotations

import argparse
import gc
import json
import os
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import benchmark_pbixray

FACTORY_ARTIFACTS_ROOT = Path.home() / "Windows" / "pbi-bench-factory" / "artifacts"
DEFAULT_LARGE_CORPUS_PATH = FACTORY_ARTIFACTS_ROOT / "weather-22m" / "Weather_22M.pbix"
DEFAULT_NYC_TAXI_PATH = FACTORY_ARTIFACTS_ROOT / "nyc-taxi-38m" / "NYCTaxi_38M.pbix"
LARGE_CORPUS_ENV_VAR = "BLOODPBI_LARGE_CORPUS"
KIBIBYTE = 1024
MEBIBYTE = 1024 * 1024


@dataclass(frozen=True)
class DefaultCorpusTarget:
    """Default external large-corpus .pbix target and projection columns.

    Args:
        path: Path to the external .pbix archive.
        table: Primary fact table name.
        one_col: Single-column projection name.
        two_cols: Comma-separated two-column projection names.
    """

    path: Path
    table: str
    one_col: str
    two_cols: str


DEFAULT_CORPUS_TARGETS = (
    DefaultCorpusTarget(
        path=DEFAULT_LARGE_CORPUS_PATH,
        table="FactWeather",
        one_col="average_temperature_celsius",
        two_cols="date_key,average_temperature_celsius",
    ),
    DefaultCorpusTarget(
        path=DEFAULT_NYC_TAXI_PATH,
        table="FactTrips",
        one_col="total_amount",
        two_cols="pickup_date_key,total_amount",
    ),
)


def resolve_large_corpus_path(explicit_path: Path | None = None) -> Path:
    """Resolves a single target large .pbix path from CLI flag, environment variable, or default location.

    Args:
        explicit_path: Optional path supplied via --path.
    """
    if explicit_path is not None:
        return explicit_path.expanduser().resolve()
    env_value = os.environ.get(LARGE_CORPUS_ENV_VAR, "").strip()
    if env_value:
        return Path(env_value).expanduser().resolve()
    return DEFAULT_LARGE_CORPUS_PATH


def discover_default_targets(explicit_path: Path | None = None) -> list[DefaultCorpusTarget]:
    """Resolves all existing default large-corpus targets, or a single explicit/env target.

    Args:
        explicit_path: Optional path supplied via --path.
    """
    if explicit_path is not None:
        return [DefaultCorpusTarget(path=explicit_path.expanduser().resolve(), table="", one_col="", two_cols="")]
    env_value = os.environ.get(LARGE_CORPUS_ENV_VAR, "").strip()
    if env_value:
        return [DefaultCorpusTarget(path=Path(env_value).expanduser().resolve(), table="", one_col="", two_cols="")]
    return [target for target in DEFAULT_CORPUS_TARGETS if target.path.is_file()]


def release_python_memory() -> None:
    """Reclaims Python objects and unused PyArrow memory pool buffers between iterations."""
    gc.collect()
    if "pyarrow" in sys.modules:
        import pyarrow

        pyarrow.default_memory_pool().release_unused()


def select_projection_spec(
    library: Any,
    pbix_path: Path,
    table_override: str | None,
    one_col_override: str | None,
    two_cols_override: str | None,
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Selects the primary fact table and projection columns from explicit flags or model metadata.

    Args:
        library: Open BloodPbiLibrary handle.
        pbix_path: Path to the large .pbix archive.
        table_override: Optional table name override.
        one_col_override: Optional single column name override.
        two_cols_override: Optional comma-separated two-column override.
    """
    from cabi_harness import inspect_artifact

    artifact = inspect_artifact(library, pbix_path)
    semantic_model = artifact["semantic_model"]
    storage = artifact.get("storage") or {}
    row_counts = {
        entry["table"]: int(entry.get("row_count", 0))
        for entry in storage.get("tables", [])
    }

    data_tables = [
        table
        for table in semantic_model["tables"]
        if any(column["kind"] != "rowNumber" for column in table["columns"])
    ]
    if not data_tables:
        raise RuntimeError(f"No data tables found in {pbix_path}")

    if table_override:
        matches = [table for table in data_tables if table["name"] == table_override]
        if not matches:
            raise RuntimeError(f"Table {table_override!r} not found in {pbix_path}")
        selected_table = matches[0]
    else:
        selected_table = max(data_tables, key=lambda table: row_counts.get(table["name"], 0))

    table_name = selected_table["name"]
    column_names = [
        column["name"]
        for column in selected_table["columns"]
        if column["kind"] != "rowNumber"
    ]
    column_types = {
        column["name"]: column.get("data_type", "")
        for column in selected_table["columns"]
        if column["kind"] != "rowNumber"
    }

    if one_col_override:
        one_col = (one_col_override,)
    elif "total_amount" in column_names:
        one_col = ("total_amount",)
    elif "average_temperature_celsius" in column_names:
        one_col = ("average_temperature_celsius",)
    else:
        numeric_cols = [name for name in column_names if column_types.get(name) in ("double", "int64", "decimal")]
        one_col = (numeric_cols[-1] if numeric_cols else column_names[0],)

    if two_cols_override:
        parsed_two = tuple(part.strip() for part in two_cols_override.split(",") if part.strip())
        if len(parsed_two) != 2:
            raise ValueError(f"--two-cols must contain exactly two comma-separated column names, got {two_cols_override!r}")
        two_cols = parsed_two
    elif "pickup_date_key" in column_names and one_col[0] != "pickup_date_key":
        two_cols = ("pickup_date_key", one_col[0])
    elif "date_key" in column_names and one_col[0] != "date_key":
        two_cols = ("date_key", one_col[0])
    else:
        other_cols = [name for name in column_names if name != one_col[0]]
        two_cols = (other_cols[0], one_col[0]) if other_cols else (one_col[0],)

    return table_name, one_col, two_cols


def time_callable(
    action: Callable[[], Any],
    warmup_count: int,
    iteration_count: int,
) -> dict[str, Any]:
    """Runs warmup and timed iterations for a callable and reclaims memory between runs.

    Args:
        action: Callable executed once per iteration.
        warmup_count: Number of unrecorded warmup runs.
        iteration_count: Number of timed runs.
    """
    last_result: Any = None
    for _ in range(warmup_count):
        last_result = action()
        release_python_memory()

    durations_seconds: list[float] = []
    for _ in range(iteration_count):
        start_time = time.perf_counter()
        last_result = action()
        durations_seconds.append(time.perf_counter() - start_time)
        release_python_memory()

    median_seconds = statistics.median(durations_seconds)
    return {
        "iterations": iteration_count,
        "warmup": warmup_count,
        "median_ms": round(median_seconds * 1000.0, 3),
        "min_ms": round(min(durations_seconds) * 1000.0, 3),
        "max_ms": round(max(durations_seconds) * 1000.0, 3),
        "median_seconds": median_seconds,
        "last_result": last_result,
    }


def run_probe_subprocess(probe_arguments: list[str], timeout_seconds: int = 900) -> dict[str, Any]:
    """Executes one isolated child-process workload or memory probe.

    Args:
        probe_arguments: Probe mode and arguments serialized as JSON.
        timeout_seconds: Maximum wall-clock seconds before terminating the child process.
    """
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--probe-json",
        json.dumps(probe_arguments),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout_seconds)
    if completed.returncode != 0:
        if completed.returncode in (-9, 137):
            return {
                "status": "oom",
                "exit_code": completed.returncode,
                "error_message": "Child process terminated by SIGKILL (OOM)",
            }
        raise RuntimeError(f"Probe {probe_arguments} failed with {completed.returncode}: {completed.stderr}")
    return json.loads(completed.stdout)


def benchmark_large_metadata(
    library: Any,
    command_line_path: Path,
    pbix_path: Path,
    warmup_count: int,
    iteration_count: int,
    include_pbixray: bool,
) -> dict[str, Any]:
    """Benchmarks metadata and catalog extraction on the large .pbix archive.

    Args:
        library: Open BloodPbiLibrary handle.
        command_line_path: Path to the bloodpbi CLI executable.
        pbix_path: Path to the large .pbix archive.
        warmup_count: Warmup runs per runner.
        iteration_count: Timed runs per runner.
        include_pbixray: Whether to measure pbixray metadata extraction.
    """
    from cabi_harness import open_artifact

    file_bytes = pbix_path.stat().st_size
    file_megabytes = file_bytes / 1_000_000.0

    def run_cabi_inspect() -> int:
        """Decodes metadata via C ABI mmap inspect_bytes."""
        with open_artifact(pbix_path) as artifact:
            return len(library.inspect_bytes(artifact.name, artifact.kind_hint, artifact.data))

    def run_cabi_catalog() -> int:
        """Exports all 13 catalog tables as Arrow IPC over mmap."""
        with open_artifact(pbix_path) as artifact:
            return len(library.export_all_catalog(artifact.name, artifact.kind_hint, artifact.data, "ipc"))

    def run_cli_inspect() -> int:
        """Runs the bloodpbi inspect CLI subprocess."""
        completed = subprocess.run([str(command_line_path), "inspect", str(pbix_path)], capture_output=True, check=True)
        return len(completed.stdout)

    runners: list[tuple[str, str, Callable[[], int]]] = [
        ("bloodpbi_cabi_inspect", "bloodpbi C ABI (mmap inspect_bytes)", run_cabi_inspect),
        ("bloodpbi_cabi_catalog_ipc", "bloodpbi C ABI (13-table Arrow catalog)", run_cabi_catalog),
        ("bloodpbi_cli_inspect", "bloodpbi CLI (inspect)", run_cli_inspect),
    ]

    if include_pbixray:
        import pbixray

        def run_pbixray_metadata() -> int:
            """Reads all nine metadata properties from pbixray."""
            reference = pbixray.PBIXRay(str(pbix_path))
            count = 0
            for attribute_name in benchmark_pbixray.PBIXRAY_METADATA_ATTRIBUTES:
                if hasattr(reference, attribute_name):
                    _ = getattr(reference, attribute_name)
                    count += 1
            del reference
            return count

        runners.append(("pbixray_metadata", "pbixray (PBIXRay + 9 metadata properties)", run_pbixray_metadata))

    measurements: dict[str, dict[str, Any]] = {}
    for key, label, runner in runners:
        timing = time_callable(runner, warmup_count, iteration_count)
        throughput = round(file_megabytes / timing["median_seconds"], 2) if timing["median_seconds"] > 0.0 else 0.0
        measurements[key] = {
            "label": label,
            "median_ms": timing["median_ms"],
            "min_ms": timing["min_ms"],
            "max_ms": timing["max_ms"],
            "throughput_mb_per_s": throughput,
        }

    if include_pbixray:
        baseline_ms = measurements["pbixray_metadata"]["median_ms"]
        for entry in measurements.values():
            entry["speedup_vs_pbixray"] = benchmark_pbixray.compute_speedup(baseline_ms, entry["median_ms"])

    return {
        "file_name": pbix_path.name,
        "file_bytes": file_bytes,
        "file_megabytes": round(file_megabytes, 2),
        "results": measurements,
    }


def execute_timed_full_export_runner(
    runner_key: str,
    command_line_path_str: str,
    pbix_path_str: str,
    warmup_str: str,
    iterations_str: str,
) -> dict[str, Any]:
    """Executes one full-export benchmark runner inside an isolated process to avoid allocator bloat.

    Args:
        runner_key: Identifier of the export runner to execute.
        command_line_path_str: Path to the bloodpbi CLI executable.
        pbix_path_str: Path to the target .pbix archive.
        warmup_str: Number of warmup iterations as text.
        iterations_str: Number of timed iterations as text.
    """
    pbix_path = Path(pbix_path_str)
    command_line_path = Path(command_line_path_str)
    warmup_count = int(warmup_str)
    iteration_count = int(iterations_str)

    if runner_key == "bloodpbi_arrow_stream_pyarrow":
        from cabi_harness import BloodPbiLibrary, ModelSession

        with BloodPbiLibrary() as library:
            def run_pyarrow() -> tuple[int, int]:
                """Streams all tables via ArrowArrayStream into PyArrow Tables."""
                table_count = 0
                row_count = 0
                with ModelSession(library, pbix_path) as session:
                    for table_name in session.tables():
                        with session.open_arrow_reader(table_name) as reader:
                            arrow_table = reader.read_all()
                        table_count += 1
                        row_count += arrow_table.num_rows
                        del arrow_table
                return table_count, row_count

            timing = time_callable(run_pyarrow, warmup_count, iteration_count)

    elif runner_key == "bloodpbi_arrow_stream_polars":
        import polars
        from cabi_harness import BloodPbiLibrary, ModelSession

        with BloodPbiLibrary() as library:
            def run_polars() -> tuple[int, int]:
                """Streams all tables via ArrowArrayStream into Polars DataFrames."""
                table_count = 0
                row_count = 0
                with ModelSession(library, pbix_path) as session:
                    for table_name in session.tables():
                        with session.open_arrow_reader(table_name) as reader:
                            dataframe = polars.from_arrow(reader.read_all())
                        assert isinstance(dataframe, polars.DataFrame)
                        table_count += 1
                        row_count += dataframe.height
                        del dataframe
                return table_count, row_count

            timing = time_callable(run_polars, warmup_count, iteration_count)

    elif runner_key == "bloodpbi_arrow_stream_duckdb":
        import duckdb
        from cabi_harness import BloodPbiLibrary, ModelSession

        with BloodPbiLibrary() as library:
            def run_duckdb() -> tuple[int, int]:
                """Streams all tables via ArrowArrayStream directly into DuckDB."""
                connection = duckdb.connect(":memory:")
                table_count = 0
                row_count = 0
                with ModelSession(library, pbix_path) as session:
                    for table_name in session.tables():
                        with session.open_arrow_reader(table_name) as reader:
                            connection.register("stream_view", reader)
                            count = int(connection.execute("SELECT COUNT(*) FROM stream_view").fetchall()[0][0])
                            connection.unregister("stream_view")
                        table_count += 1
                        row_count += count
                connection.close()
                return table_count, row_count

            timing = time_callable(run_duckdb, warmup_count, iteration_count)

    elif runner_key == "bloodpbi_cli_zstd_parquet":
        import pyarrow.parquet

        def run_cli_parquet() -> tuple[int, int]:
            """Exports all tables to Zstd Parquet V2 via bloodpbi export-tables."""
            with tempfile.TemporaryDirectory(prefix="bloodpbi-large-pq-") as temp_dir:
                subprocess.run(
                    [
                        str(command_line_path),
                        "export-tables",
                        "--format",
                        "parquet",
                        "--out-dir",
                        temp_dir,
                        str(pbix_path),
                    ],
                    capture_output=True,
                    check=True,
                )
                parquet_paths = sorted(Path(temp_dir).glob("*.parquet"))
                total_rows = sum(pyarrow.parquet.read_metadata(path).num_rows for path in parquet_paths)
                return len(parquet_paths), total_rows

        timing = time_callable(run_cli_parquet, warmup_count, iteration_count)

    elif runner_key == "pbixray_pandas":
        import pbixray

        def run_pbixray_pandas() -> tuple[int, int]:
            """Extracts all tables with pbixray get_table."""
            reference = pbixray.PBIXRay(str(pbix_path))
            table_count = 0
            row_count = 0
            for table_name in reference.tables:
                dataframe = reference.get_table(str(table_name))
                table_count += 1
                row_count += len(dataframe)
                del dataframe
            del reference
            return table_count, row_count

        timing = time_callable(run_pbixray_pandas, warmup_count, iteration_count)

    elif runner_key == "pbixray_to_pyarrow":
        import pbixray
        import pyarrow

        def run_pbixray_pyarrow() -> tuple[int, int]:
            """Extracts all tables with pbixray and converts each to PyArrow."""
            reference = pbixray.PBIXRay(str(pbix_path))
            table_count = 0
            row_count = 0
            for table_name in reference.tables:
                dataframe = reference.get_table(str(table_name))
                arrow_table = pyarrow.Table.from_pandas(dataframe, preserve_index=False)
                del dataframe
                table_count += 1
                row_count += arrow_table.num_rows
                del arrow_table
            del reference
            return table_count, row_count

        timing = time_callable(run_pbixray_pyarrow, warmup_count, iteration_count)

    elif runner_key == "pbixray_zstd_parquet":
        import pbixray
        import pyarrow
        import pyarrow.parquet

        def run_pbixray_parquet() -> tuple[int, int]:
            """Extracts all tables with pbixray and writes Zstd Parquet files."""
            reference = pbixray.PBIXRay(str(pbix_path))
            with tempfile.TemporaryDirectory(prefix="pbixray-large-pq-") as temp_dir:
                table_count = 0
                row_count = 0
                for table_name in reference.tables:
                    dataframe = reference.get_table(str(table_name))
                    arrow_table = pyarrow.Table.from_pandas(dataframe, preserve_index=False)
                    del dataframe
                    out_path = Path(temp_dir) / f"{table_name}.parquet"
                    pyarrow.parquet.write_table(arrow_table, out_path, compression="zstd")
                    table_count += 1
                    row_count += arrow_table.num_rows
                    del arrow_table
            del reference
            return table_count, row_count

        timing = time_callable(run_pbixray_parquet, warmup_count, iteration_count)

    else:
        raise ValueError(f"Unknown full-export runner key: {runner_key}")

    table_count, row_count = timing["last_result"]
    rows_per_second = round(row_count / timing["median_seconds"]) if timing["median_seconds"] > 0.0 else 0
    return {
        "status": "ok",
        "median_ms": timing["median_ms"],
        "min_ms": timing["min_ms"],
        "max_ms": timing["max_ms"],
        "rows_per_second": rows_per_second,
        "table_count": table_count,
        "row_count": row_count,
    }


def benchmark_large_full_export(
    command_line_path: Path,
    pbix_path: Path,
    warmup_count: int,
    iteration_count: int,
    include_pbixray: bool,
) -> dict[str, Any]:
    """Benchmarks full multi-million-row extraction to Arrow, Polars, DuckDB, and Zstd Parquet.

    Args:
        command_line_path: Path to the bloodpbi CLI executable.
        pbix_path: Path to the large .pbix archive.
        warmup_count: Warmup runs per runner.
        iteration_count: Timed runs per runner.
        include_pbixray: Whether to benchmark pbixray full extraction and Parquet write.
    """
    runner_specs: list[tuple[str, str]] = [
        ("bloodpbi_arrow_stream_pyarrow", "bloodpbi C ABI (ArrowArrayStream -> PyArrow)"),
        ("bloodpbi_arrow_stream_polars", "bloodpbi C ABI (ArrowArrayStream -> Polars)"),
        ("bloodpbi_arrow_stream_duckdb", "bloodpbi C ABI (ArrowArrayStream -> DuckDB)"),
        ("bloodpbi_cli_zstd_parquet", "bloodpbi CLI (export-tables -> Zstd Parquet V2)"),
    ]
    if include_pbixray:
        runner_specs.extend(
            [
                ("pbixray_pandas", "pbixray (get_table -> pandas)"),
                ("pbixray_to_pyarrow", "pbixray (get_table -> PyArrow)"),
                ("pbixray_zstd_parquet", "pbixray (get_table -> Zstd Parquet)"),
            ]
        )

    measurements: dict[str, dict[str, Any]] = {}
    verified_tables = 0
    verified_rows = 0

    for key, label in runner_specs:
        result = run_probe_subprocess(
            ["bench-full", key, str(command_line_path), str(pbix_path), str(warmup_count), str(iteration_count)]
        )
        result["label"] = label
        if result["status"] == "ok":
            table_count = int(result["table_count"])
            row_count = int(result["row_count"])
            if verified_tables == 0:
                verified_tables = table_count
                verified_rows = row_count
            elif (table_count, row_count) != (verified_tables, verified_rows):
                raise RuntimeError(
                    f"Row count mismatch in {key}: got {(table_count, row_count)} vs {(verified_tables, verified_rows)}"
                )
        measurements[key] = result

    if include_pbixray:
        pandas_entry = measurements.get("pbixray_pandas", {})
        arrow_entry = measurements.get("pbixray_to_pyarrow", {})
        parquet_entry = measurements.get("pbixray_zstd_parquet", {})
        for entry in measurements.values():
            if entry.get("status") != "ok":
                continue
            if pandas_entry.get("status") == "ok":
                entry["speedup_vs_pbixray_pandas"] = benchmark_pbixray.compute_speedup(
                    pandas_entry["median_ms"], entry["median_ms"]
                )
            if arrow_entry.get("status") == "ok":
                entry["speedup_vs_pbixray_arrow"] = benchmark_pbixray.compute_speedup(
                    arrow_entry["median_ms"], entry["median_ms"]
                )
            if parquet_entry.get("status") == "ok":
                entry["speedup_vs_pbixray_parquet"] = benchmark_pbixray.compute_speedup(
                    parquet_entry["median_ms"], entry["median_ms"]
                )

    return {
        "table_count": verified_tables,
        "row_count": verified_rows,
        "results": measurements,
    }


def execute_timed_projection_runner(
    engine: str,
    command_line_path_str: str,
    pbix_path_str: str,
    table_name: str,
    columns_json: str,
    warmup_str: str,
    iterations_str: str,
) -> dict[str, Any]:
    """Executes one column-projection timing case inside an isolated process.

    Args:
        engine: Target runner engine (bloodpbi_polars, bloodpbi_parquet, or pbixray).
        command_line_path_str: Path to the bloodpbi CLI executable.
        pbix_path_str: Path to the target .pbix archive.
        table_name: Fact table name.
        columns_json: JSON-encoded list of columns or null for all columns.
        warmup_str: Warmup count as text.
        iterations_str: Iteration count as text.
    """
    pbix_path = Path(pbix_path_str)
    command_line_path = Path(command_line_path_str)
    parsed_columns = json.loads(columns_json)
    columns = tuple(parsed_columns) if parsed_columns is not None else None
    warmup_count = int(warmup_str)
    iteration_count = int(iterations_str)

    if engine == "bloodpbi_polars":
        import polars
        from cabi_harness import BloodPbiLibrary, open_table_arrow_reader

        with BloodPbiLibrary() as library:
            def run_polars() -> tuple[int, int]:
                """Streams projected columns into Polars via ArrowArrayStream."""
                with open_table_arrow_reader(library, pbix_path, table_name, columns=columns) as reader:
                    dataframe = polars.from_arrow(reader.read_all())
                assert isinstance(dataframe, polars.DataFrame)
                shape = (dataframe.height, dataframe.width)
                del dataframe
                return shape

            timing = time_callable(run_polars, warmup_count, iteration_count)

    elif engine == "bloodpbi_parquet":
        import pyarrow.parquet

        def run_parquet() -> tuple[int, int]:
            """Exports projected columns to Zstd Parquet V2 via CLI."""
            with tempfile.TemporaryDirectory(prefix="bloodpbi-proj-pq-") as temp_dir:
                out_path = Path(temp_dir) / "projected.parquet"
                command = [
                    str(command_line_path),
                    "export-table",
                    "--table",
                    table_name,
                    "--format",
                    "parquet",
                    "--out",
                    str(out_path),
                ]
                if columns is not None:
                    for column_name in columns:
                        command.extend(["--column", column_name])
                command.append(str(pbix_path))
                subprocess.run(command, capture_output=True, check=True)
                metadata = pyarrow.parquet.read_metadata(out_path)
                return metadata.num_rows, metadata.num_columns

        timing = time_callable(run_parquet, warmup_count, iteration_count)

    elif engine == "pbixray":
        import pbixray

        def run_pbixray() -> tuple[int, int]:
            """Decodes the table via pbixray and slices columns."""
            reference = pbixray.PBIXRay(str(pbix_path))
            dataframe = reference.get_table(table_name)
            if columns is not None:
                dataframe = dataframe[list(columns)]
            shape = (len(dataframe), len(dataframe.columns))
            del dataframe
            del reference
            return shape

        timing = time_callable(run_pbixray, warmup_count, iteration_count)

    else:
        raise ValueError(f"Unknown projection engine: {engine}")

    row_count, column_count = timing["last_result"]
    return {
        "status": "ok",
        "median_ms": timing["median_ms"],
        "min_ms": timing["min_ms"],
        "max_ms": timing["max_ms"],
        "row_count": row_count,
        "column_count": column_count,
    }


def benchmark_large_projection(
    command_line_path: Path,
    pbix_path: Path,
    table_name: str,
    one_col: tuple[str, ...],
    two_cols: tuple[str, ...],
    warmup_count: int,
    iteration_count: int,
    include_pbixray: bool,
) -> dict[str, Any]:
    """Benchmarks full fact table decode against 1-column and 2-column projections.

    Args:
        command_line_path: Path to the bloodpbi CLI executable.
        pbix_path: Path to the large .pbix archive.
        table_name: Fact table name.
        one_col: Single-column projection tuple.
        two_cols: Two-column projection tuple.
        warmup_count: Warmup runs per case.
        iteration_count: Timed runs per case.
        include_pbixray: Whether to benchmark pbixray projection slicing.
    """
    cases = (
        ("full", None),
        ("one_column", one_col),
        ("two_columns", two_cols),
    )
    case_results: dict[str, dict[str, Any]] = {}
    full_rows = 0
    full_columns = 0

    for case_key, columns in cases:
        columns_json = json.dumps(list(columns) if columns is not None else None)
        blood_polars = run_probe_subprocess(
            [
                "bench-proj",
                "bloodpbi_polars",
                str(command_line_path),
                str(pbix_path),
                table_name,
                columns_json,
                str(warmup_count),
                str(iteration_count),
            ]
        )
        blood_parquet = run_probe_subprocess(
            [
                "bench-proj",
                "bloodpbi_parquet",
                str(command_line_path),
                str(pbix_path),
                table_name,
                columns_json,
                str(warmup_count),
                str(iteration_count),
            ]
        )
        row_count = int(blood_polars["row_count"])
        column_count = int(blood_polars["column_count"])
        if (blood_parquet["row_count"], blood_parquet["column_count"]) != (row_count, column_count):
            raise RuntimeError(
                f"Projection shape mismatch on {table_name} ({case_key}): "
                f"Arrow {(row_count, column_count)} vs Parquet {(blood_parquet['row_count'], blood_parquet['column_count'])}"
            )
        if case_key == "full":
            full_rows = row_count
            full_columns = column_count

        case_entry: dict[str, Any] = {
            "columns": list(columns) if columns is not None else "all",
            "column_count": column_count,
            "bloodpbi_polars_ms": blood_polars["median_ms"],
            "bloodpbi_parquet_ms": blood_parquet["median_ms"],
        }

        if include_pbixray:
            pbixray_res = run_probe_subprocess(
                [
                    "bench-proj",
                    "pbixray",
                    str(command_line_path),
                    str(pbix_path),
                    table_name,
                    columns_json,
                    str(warmup_count),
                    str(iteration_count),
                ]
            )
            if pbixray_res["status"] == "ok":
                if (pbixray_res["row_count"], pbixray_res["column_count"]) != (row_count, column_count):
                    raise RuntimeError(
                        f"pbixray shape mismatch on {table_name} ({case_key}): "
                        f"{(pbixray_res['row_count'], pbixray_res['column_count'])} vs {(row_count, column_count)}"
                    )
                case_entry["pbixray_ms"] = pbixray_res["median_ms"]
                case_entry["speedup_vs_pbixray"] = benchmark_pbixray.compute_speedup(
                    pbixray_res["median_ms"], blood_polars["median_ms"]
                )
            else:
                case_entry["pbixray_status"] = pbixray_res["status"]

        case_results[case_key] = case_entry

    full_polars_ms = case_results["full"]["bloodpbi_polars_ms"]
    full_parquet_ms = case_results["full"]["bloodpbi_parquet_ms"]
    for key in ("one_column", "two_columns"):
        case_results[key]["bloodpbi_polars_speedup_vs_full"] = benchmark_pbixray.compute_speedup(
            full_polars_ms, case_results[key]["bloodpbi_polars_ms"]
        )
        case_results[key]["bloodpbi_parquet_speedup_vs_full"] = benchmark_pbixray.compute_speedup(
            full_parquet_ms, case_results[key]["bloodpbi_parquet_ms"]
        )

    return {
        "table_name": table_name,
        "row_count": full_rows,
        "total_columns": full_columns,
        "cases": case_results,
    }


def benchmark_large_memory(
    command_line_path: Path,
    pbix_path: Path,
    table_name: str,
    one_col: tuple[str, ...],
    include_pbixray: bool,
) -> dict[str, Any]:
    """Measures isolated child-process peak RSS across bloodpbi and pbixray on the large archive.

    Args:
        command_line_path: Path to the bloodpbi CLI executable.
        pbix_path: Path to the large .pbix archive.
        table_name: Fact table name for projected export probes.
        one_col: Single-column projection tuple.
        include_pbixray: Whether to measure pbixray peak RSS.
    """
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="bloodpbi-large-mem-") as temp_dir:
        tables_dir = Path(temp_dir) / "tables"
        proj_parquet = Path(temp_dir) / "one_col.parquet"

        results["bloodpbi_cli_inspect"] = run_probe_subprocess(
            ["cli", str(command_line_path), "inspect", str(pbix_path)]
        )
        results["bloodpbi_cli_export_tables_parquet"] = run_probe_subprocess(
            [
                "cli",
                str(command_line_path),
                "export-tables",
                "--format",
                "parquet",
                "--out-dir",
                str(tables_dir),
                str(pbix_path),
            ]
        )
        results["bloodpbi_cli_export_one_col_parquet"] = run_probe_subprocess(
            [
                "cli",
                str(command_line_path),
                "export-table",
                "--table",
                table_name,
                "--column",
                one_col[0],
                "--format",
                "parquet",
                "--out",
                str(proj_parquet),
                str(pbix_path),
            ]
        )

    results["bloodpbi_cabi_arrow_stream_batches"] = run_probe_subprocess(["cabi-arrow-stream", str(pbix_path)])
    results["bloodpbi_cabi_arrow_polars"] = run_probe_subprocess(["cabi-arrow-polars", str(pbix_path)])

    if include_pbixray:
        results["pbixray_all_tables"] = run_probe_subprocess(["pbixray-all", str(pbix_path)])

    return {"results": results}


def execute_probe_cli(command_arguments: list[str]) -> dict[str, Any]:
    """Runs a CLI command and records child peak RSS and elapsed time.

    Args:
        command_arguments: CLI executable and arguments.
    """
    start_time = time.perf_counter()
    completed = subprocess.run(command_arguments, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
    elapsed_seconds = time.perf_counter() - start_time
    peak_bytes = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * KIBIBYTE
    return {
        "status": "ok" if completed.returncode == 0 else "failed",
        "exit_code": completed.returncode,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def execute_probe_cabi_arrow_stream(pbix_path_str: str) -> dict[str, Any]:
    """Streams all tables batch-by-batch via zero-copy ArrowArrayStream and measures peak RSS.

    Args:
        pbix_path_str: Path string to the .pbix archive.
    """
    from cabi_harness import BloodPbiLibrary, ModelSession

    start_time = time.perf_counter()
    table_count = 0
    row_count = 0
    batch_count = 0
    with BloodPbiLibrary() as library, ModelSession(library, Path(pbix_path_str)) as session:
        for table_name in session.tables():
            with session.open_arrow_reader(table_name) as reader:
                for batch in reader:
                    row_count += batch.num_rows
                    batch_count += 1
            table_count += 1
    elapsed_seconds = time.perf_counter() - start_time
    peak_bytes = benchmark_pbixray.read_peak_rss_bytes()
    return {
        "status": "ok",
        "table_count": table_count,
        "row_count": row_count,
        "batch_count": batch_count,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def execute_probe_cabi_arrow_polars(pbix_path_str: str) -> dict[str, Any]:
    """Materializes each table into Polars sequentially via ArrowArrayStream and measures peak RSS.

    Args:
        pbix_path_str: Path string to the .pbix archive.
    """
    import polars
    from cabi_harness import BloodPbiLibrary, ModelSession

    start_time = time.perf_counter()
    table_count = 0
    row_count = 0
    with BloodPbiLibrary() as library, ModelSession(library, Path(pbix_path_str)) as session:
        for table_name in session.tables():
            with session.open_arrow_reader(table_name) as reader:
                dataframe = polars.from_arrow(reader.read_all())
            assert isinstance(dataframe, polars.DataFrame)
            table_count += 1
            row_count += dataframe.height
            del dataframe
    elapsed_seconds = time.perf_counter() - start_time
    peak_bytes = benchmark_pbixray.read_peak_rss_bytes()
    return {
        "status": "ok",
        "table_count": table_count,
        "row_count": row_count,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def execute_probe_pbixray_all(pbix_path_str: str) -> dict[str, Any]:
    """Extracts every table using pbixray get_table inside an isolated child process.

    Args:
        pbix_path_str: Path string to the .pbix archive.
    """
    import pbixray

    start_time = time.perf_counter()
    reference = pbixray.PBIXRay(pbix_path_str)
    table_count = 0
    row_count = 0
    for table_name in reference.tables:
        dataframe = reference.get_table(str(table_name))
        table_count += 1
        row_count += len(dataframe)
        del dataframe
    elapsed_seconds = time.perf_counter() - start_time
    peak_bytes = benchmark_pbixray.read_peak_rss_bytes()
    return {
        "status": "ok",
        "table_count": table_count,
        "row_count": row_count,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def dispatch_probe(probe_arguments: list[str]) -> dict[str, Any]:
    """Dispatches an isolated child-process workload or memory probe.

    Args:
        probe_arguments: Mode identifier followed by mode arguments.
    """
    mode = probe_arguments[0]
    rest = probe_arguments[1:]
    if mode == "bench-full":
        return execute_timed_full_export_runner(*rest)
    if mode == "bench-proj":
        return execute_timed_projection_runner(*rest)
    if mode == "cli":
        return execute_probe_cli(rest)
    if mode == "cabi-arrow-stream":
        return execute_probe_cabi_arrow_stream(*rest)
    if mode == "cabi-arrow-polars":
        return execute_probe_cabi_arrow_polars(*rest)
    if mode == "pbixray-all":
        return execute_probe_pbixray_all(*rest)
    raise ValueError(f"Unknown probe mode: {mode}")


def run_large_benchmark(
    pbix_path: Path,
    iterations: int,
    warmup: int,
    table_override: str | None = None,
    one_col_override: str | None = None,
    two_cols_override: str | None = None,
    include_pbixray: bool = True,
) -> dict[str, Any]:
    """Runs metadata, full export, projection, and peak memory benchmarks on a large .pbix archive.

    Args:
        pbix_path: Path to the large .pbix archive.
        iterations: Number of timed iterations per workload.
        warmup: Number of warmup iterations per workload.
        table_override: Optional fact table name override.
        one_col_override: Optional 1-column projection override.
        two_cols_override: Optional comma-separated 2-column projection override.
        include_pbixray: Whether to run pbixray comparisons.
    """
    from cabi_harness import BloodPbiLibrary

    if not pbix_path.is_file():
        raise FileNotFoundError(f"Large corpus archive not found: {pbix_path}")

    environment = benchmark_pbixray.collect_environment_metadata()
    command_line_path = benchmark_pbixray.resolve_command_line_binary()

    with BloodPbiLibrary() as library:
        table_name, one_col, two_cols = select_projection_spec(
            library, pbix_path, table_override, one_col_override, two_cols_override
        )
        metadata = benchmark_large_metadata(
            library, command_line_path, pbix_path, warmup, iterations, include_pbixray
        )

    full_export = benchmark_large_full_export(
        command_line_path, pbix_path, warmup, iterations, include_pbixray
    )
    projection = benchmark_large_projection(
        command_line_path,
        pbix_path,
        table_name,
        one_col,
        two_cols,
        warmup,
        iterations,
        include_pbixray,
    )
    memory = benchmark_large_memory(command_line_path, pbix_path, table_name, one_col, include_pbixray)
    return {
        "environment": environment,
        "configuration": {
            "pbix_file": pbix_path.name,
            "iterations": iterations,
            "warmup": warmup,
            "include_pbixray": include_pbixray,
        },
        "metadata": metadata,
        "full_export": full_export,
        "projection": projection,
        "memory": memory,
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    """Formats large-corpus benchmark output into a concise Markdown report.

    Args:
        report: Output dictionary returned by run_large_benchmark.
    """
    environment = report["environment"]
    packages = environment["packages"]
    metadata = report["metadata"]
    full_export = report["full_export"]
    projection = report["projection"]
    memory = report["memory"]["results"]

    lines = [
        f"# Large-Corpus Benchmark Report ({metadata['file_name']})",
        "",
        f"- File size: {metadata['file_megabytes']:.2f} MB ({metadata['file_bytes']:,} bytes)",
        f"- Tables / rows: {full_export['table_count']} tables, {full_export['row_count']:,} rows",
        f"- CPU: {environment['cpu_model']} ({environment['architecture']}, {environment['logical_cpus']} logical CPUs)",
        f"- OS: {environment['operating_system']}",
        f"- Blood: {environment['blood_version']}",
        (
            f"- Python: {environment['python_version']} "
            f"(pbixray {packages['pbixray']}, polars {packages['polars']}, "
            f"pyarrow {packages['pyarrow']}, duckdb {packages['duckdb']})"
        ),
        "",
        "## Metadata Decode",
        "",
        "| Runner | Median (ms) | Throughput (MB/s) | vs pbixray |",
        "| --- | ---: | ---: | ---: |",
    ]

    for key, entry in metadata["results"].items():
        if key.startswith("pbixray_"):
            speedup = "baseline"
        elif "speedup_vs_pbixray" in entry:
            speedup = f"{entry['speedup_vs_pbixray']:.2f}x"
        else:
            speedup = "-"
        lines.append(
            f"| {entry['label']} | {entry['median_ms']:.2f} | {entry['throughput_mb_per_s']:.2f} | {speedup} |"
        )

    lines.extend(
        [
            "",
            f"## Full Export ({full_export['row_count']:,} rows)",
            "",
            "| Runner | Median (ms) | Rows/s | vs pbixray |",
            "| --- | ---: | ---: | ---: |",
        ]
    )

    for key, entry in full_export["results"].items():
        if entry.get("status") != "ok":
            lines.append(f"| {entry['label']} | {entry.get('status', 'failed')} | - | - |")
            continue
        if key.startswith("pbixray_"):
            comparison = "baseline"
        elif key == "bloodpbi_cli_zstd_parquet" and "speedup_vs_pbixray_parquet" in entry:
            comparison = f"{entry['speedup_vs_pbixray_parquet']:.2f}x vs Parquet"
        elif "speedup_vs_pbixray_arrow" in entry:
            comparison = f"{entry['speedup_vs_pbixray_arrow']:.2f}x vs Arrow"
        else:
            comparison = "-"
        lines.append(
            f"| {entry['label']} | {entry['median_ms']:.2f} | {entry['rows_per_second']:,} | {comparison} |"
        )

    lines.extend(
        [
            "",
            f"## Column Projection ({projection['table_name']}, {projection['row_count']:,} rows)",
            "",
            "| Projection | bloodpbi Polars (ms) | bloodpbi Parquet (ms) | pbixray (ms) | vs pbixray | vs Full (Polars) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    cases = projection["cases"]
    for case_key, label in (
        ("full", f"All ({projection['total_columns']} cols)"),
        ("one_column", f"1 col ({', '.join(cases['one_column']['columns'])})"),
        ("two_columns", f"2 cols ({', '.join(cases['two_columns']['columns'])})"),
    ):
        case = cases[case_key]
        if "pbixray_ms" in case:
            pbixray_ms = f"{case['pbixray_ms']:.2f}"
        elif "pbixray_status" in case:
            pbixray_ms = str(case["pbixray_status"])
        else:
            pbixray_ms = "-"
        vs_pbixray = f"{case['speedup_vs_pbixray']:.2f}x" if "speedup_vs_pbixray" in case else "-"
        vs_full = (
            f"{case['bloodpbi_polars_speedup_vs_full']:.2f}x"
            if "bloodpbi_polars_speedup_vs_full" in case
            else "1.00x"
        )
        lines.append(
            f"| {label} | {case['bloodpbi_polars_ms']:.2f} | {case['bloodpbi_parquet_ms']:.2f} | "
            f"{pbixray_ms} | {vs_pbixray} | {vs_full} |"
        )

    lines.extend(
        [
            "",
            "## Peak RSS Memory (Isolated Subprocesses)",
            "",
            "| Runner | Status | Elapsed (ms) | Peak RSS (MiB) |",
            "| --- | --- | ---: | ---: |",
        ]
    )

    for key, entry in memory.items():
        if entry.get("status") != "ok":
            lines.append(f"| {key} | {entry.get('status', 'failed')} | - | - |")
            continue
        lines.append(
            f"| {key} | {entry['status']} | {entry['elapsed_ms']:.2f} | {entry['peak_mib']:.2f} |"
        )
    lines.append("")
    return "\n".join(lines)


def parse_arguments(argument_list: list[str] | None = None) -> argparse.Namespace:
    """Parses command line arguments for benchmark_large_corpus.py.

    Args:
        argument_list: Optional explicit argument list overriding sys.argv.
    """
    parser = argparse.ArgumentParser(description="Benchmark bloodpbi vs pbixray on large multi-million-row .pbix files.")
    parser.add_argument("--path", type=Path, default=None, help="Path to one specific large .pbix archive.")
    parser.add_argument("--table", type=str, default=None, help="Primary fact table name override.")
    parser.add_argument("--one-col", type=str, default=None, help="Single-column projection override.")
    parser.add_argument("--two-cols", type=str, default=None, help="Comma-separated two-column projection override.")
    parser.add_argument("--iterations", type=int, default=None, help="Timed iterations per workload.")
    parser.add_argument("--warmup", type=int, default=None, help="Warmup iterations per workload.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON output.")
    parser.add_argument("--quick", action="store_true", help="Run 1 timed iteration with 0 warmup.")
    parser.add_argument("--skip-pbixray", action="store_true", help="Skip pbixray baseline measurements.")
    parser.add_argument("--probe-json", default=None, help="Internal child-process workload or memory probe JSON.")
    return parser.parse_args(argument_list)


def main(argument_list: list[str] | None = None) -> int:
    """Runs the large-corpus benchmark suite across configured archives or an isolated child probe.

    Args:
        argument_list: Optional explicit argument list overriding sys.argv.
    """
    arguments = parse_arguments(argument_list)
    if arguments.probe_json is not None:
        measurement = dispatch_probe(json.loads(arguments.probe_json))
        sys.stdout.write(json.dumps(measurement))
        return 0

    targets = discover_default_targets(arguments.path)
    existing_targets = [target for target in targets if target.path.is_file()]
    if not existing_targets:
        missing_target = resolve_large_corpus_path(arguments.path)
        sys.stderr.write(
            f"Large corpus archive not found at {missing_target}; set {LARGE_CORPUS_ENV_VAR} or pass --path.\n"
        )
        return 0

    default_iterations = 1 if arguments.quick else 3
    default_warmup = 0 if arguments.quick else 1
    iterations = default_iterations if arguments.iterations is None else max(arguments.iterations, 1)
    warmup = default_warmup if arguments.warmup is None else max(arguments.warmup, 0)

    reports: list[dict[str, Any]] = []
    for target in existing_targets:
        reports.append(
            run_large_benchmark(
                pbix_path=target.path,
                iterations=iterations,
                warmup=warmup,
                table_override=arguments.table or target.table or None,
                one_col_override=arguments.one_col or target.one_col or None,
                two_cols_override=arguments.two_cols or target.two_cols or None,
                include_pbixray=not arguments.skip_pbixray,
            )
        )

    if arguments.as_json:
        payload: Any = reports[0] if len(reports) == 1 else {"corpora": reports}
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
    else:
        sys.stdout.write("\n".join(format_markdown_report(report) for report in reports))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
