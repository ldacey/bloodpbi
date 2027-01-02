"""Benchmarks bloodpbi against pbixray across metadata, row extraction, projection and memory scaling."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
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

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SAMPLES_DIRECTORY = REPOSITORY_ROOT / "fixtures" / "mit-samples"
BUILD_DIRECTORY = REPOSITORY_ROOT / "build"
MANIFEST_PATH = SAMPLES_DIRECTORY / "manifest.json"
EXCLUDED_SAMPLES = ("live_connection_pbiservice.pbix",)
QUICK_SAMPLE_NAMES = ("2026_Revenue_Opportunities.pbix", "rls_sample_report.pbix")

PBIXRAY_METADATA_ATTRIBUTES = (
    "tables",
    "schema",
    "dax_measures",
    "dax_columns",
    "power_query",
    "m_parameters",
    "statistics",
    "relationships",
    "rls",
)

KIBIBYTE = 1024
MEBIBYTE = 1024 * 1024
GIBIBYTE = 1024 * 1024 * 1024
SPARSE_GAP_BLOCKS = 640
SPARSE_FULL_ROWS = 200_000
SPARSE_FULL_SEGMENT_ROWS = 50_000
SPARSE_QUICK_ROWS = 2_000
SPARSE_QUICK_SEGMENT_ROWS = 500
PBIXRAY_VIRTUAL_CAP_BYTES = 512 * MEBIBYTE
SPARSE_TABLE_NAME = "Readings"


@dataclass(frozen=True)
class ProjectionTarget:
    """One fact table benchmarked for full decode versus column projection.

    Args:
        sample_file: File name inside fixtures/mit-samples.
        table_name: Table name inside the semantic model.
        one_column: Single-column projection list.
        two_columns: Two-column projection list.
    """

    sample_file: str
    table_name: str
    one_column: tuple[str, ...]
    two_columns: tuple[str, ...]


PROJECTION_TARGETS = (
    ProjectionTarget(
        "Adventure_Works_DW_2020.pbix",
        "Sales",
        ("Sales Amount",),
        ("OrderDateKey", "Sales Amount"),
    ),
    ProjectionTarget(
        "2026_AdventureWorks_Sales.pbix",
        "Sales",
        ("Sales Amount",),
        ("OrderDateKey", "Sales Amount"),
    ),
    ProjectionTarget(
        "Sales_and_Returns_201912.pbix",
        "Customer",
        ("Amount",),
        ("ID", "Amount"),
    ),
    ProjectionTarget(
        "2026_Regional_Sales.pbix",
        "Opportunities",
        ("Value",),
        ("OpportunitySeq", "Value"),
    ),
)

QUICK_PROJECTION_TARGETS = (PROJECTION_TARGETS[2],)


def read_peak_rss_bytes() -> int:
    """Reads VmHWM from proc status using raw bytes without triggering codec imports."""
    descriptor = os.open("/proc/self/status", os.O_RDONLY)
    try:
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 4096)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(descriptor)

    raw_status = b"".join(chunks)
    for line in raw_status.splitlines():
        if line.startswith(b"VmHWM:"):
            return int(line.split()[1]) * KIBIBYTE
    raise RuntimeError("VmHWM line not found in /proc/self/status")


def read_cpu_model_name() -> str:
    """Reads the processor model name from proc cpuinfo."""
    cpuinfo_path = Path("/proc/cpuinfo")
    if not cpuinfo_path.is_file():
        return platform.processor() or "unknown"

    for line in cpuinfo_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.lower().startswith("model name"):
            parts = line.split(":", 1)
            if len(parts) == 2:
                return parts[1].strip()
    return platform.processor() or "unknown"


def read_package_version(package_name: str) -> str:
    """Reads the installed distribution version for a Python package.

    Args:
        package_name: Distribution name to query.
    """
    try:
        return importlib.metadata.version(package_name)
    except importlib.metadata.PackageNotFoundError:
        return "not-installed"


def read_blood_compiler_version() -> str:
    """Reads the installed Blood compiler version or falls back to the repository version."""
    candidate_paths = (
        Path.home() / ".blood" / "bin" / "blood",
        Path.home() / ".local" / "blood" / "blood",
    )
    for candidate_path in candidate_paths:
        if candidate_path.is_file() and os.access(candidate_path, os.X_OK):
            completed = subprocess.run(
                [str(candidate_path), "--version"],
                capture_output=True,
                text=True,
                check=False,
            )
            if completed.returncode == 0 and completed.stdout.strip():
                return completed.stdout.strip()
    return "v0.0.30"


def collect_environment_metadata() -> dict[str, Any]:
    """Collects host hardware, OS, compiler and library versions."""
    return {
        "cpu_model": read_cpu_model_name(),
        "architecture": platform.machine(),
        "logical_cpus": os.cpu_count() or 0,
        "operating_system": f"{platform.system()} {platform.release()}",
        "blood_version": read_blood_compiler_version(),
        "python_version": platform.python_version(),
        "packages": {
            "pbixray": read_package_version("pbixray"),
            "polars": read_package_version("polars"),
            "pyarrow": read_package_version("pyarrow"),
            "duckdb": read_package_version("duckdb"),
        },
    }


def load_model_sample_paths(quick_mode: bool) -> list[Path]:
    """Loads the ordered list of model-bearing MIT sample paths.

    Args:
        quick_mode: Whether to return the fast two-file subset.
    """
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if quick_mode:
        selected_names = list(QUICK_SAMPLE_NAMES)
    else:
        selected_names = [
            entry["file"] for entry in manifest["samples"] if entry["file"] not in EXCLUDED_SAMPLES
        ]
    return [SAMPLES_DIRECTORY / file_name for file_name in selected_names]


def resolve_command_line_binary() -> Path:
    """Finds the prebuilt bloodpbi command line binary."""
    binary_name = "bloodpbi.exe" if sys.platform == "win32" else "bloodpbi"
    binary_path = BUILD_DIRECTORY / binary_name
    if not binary_path.is_file():
        raise FileNotFoundError(f"Missing CLI binary at {binary_path}; run just cli first.")
    return binary_path


def list_model_tables(library: Any, sample_path: Path) -> list[str]:
    """Lists tables with data columns in a semantic model.

    Args:
        library: Open BloodPbiLibrary handle.
        sample_path: Path to the sample archive.
    """
    from cabi_harness import inspect_artifact

    artifact = inspect_artifact(library, sample_path)
    semantic_model = artifact["semantic_model"]
    return [
        table["name"]
        for table in semantic_model["tables"]
        if any(column["kind"] != "rowNumber" for column in table["columns"])
    ]


def discover_corpus_tables(library: Any, sample_paths: list[Path]) -> list[tuple[Path, list[str]]]:
    """Discovers every data-bearing table for each sample file.

    Args:
        library: Open BloodPbiLibrary handle.
        sample_paths: Paths to the sample archives.
    """
    return [(sample_path, list_model_tables(library, sample_path)) for sample_path in sample_paths]


def time_callable(
    action: Callable[[], Any],
    warmup_count: int,
    iteration_count: int,
) -> dict[str, Any]:
    """Runs warmup and timed iterations for a benchmark callable.

    Args:
        action: Callable executed once per iteration.
        warmup_count: Number of unrecorded warmup iterations.
        iteration_count: Number of timed iterations.
    """
    last_result: Any = None
    for _ in range(warmup_count):
        last_result = action()

    durations_seconds: list[float] = []
    for _ in range(iteration_count):
        start_time = time.perf_counter()
        last_result = action()
        elapsed_seconds = time.perf_counter() - start_time
        durations_seconds.append(elapsed_seconds)

    median_seconds = statistics.median(durations_seconds)
    return {
        "iterations": iteration_count,
        "warmup": warmup_count,
        "median_ms": round(median_seconds * 1000.0, 3),
        "min_ms": round(min(durations_seconds) * 1000.0, 3),
        "max_ms": round(max(durations_seconds) * 1000.0, 3),
        "samples_ms": [round(duration * 1000.0, 3) for duration in durations_seconds],
        "median_seconds": median_seconds,
        "last_result": last_result,
    }


def compute_speedup(baseline_ms: float, candidate_ms: float) -> float:
    """Computes speedup factor relative to a baseline duration.

    Args:
        baseline_ms: Reference duration in milliseconds.
        candidate_ms: Candidate duration in milliseconds.
    """
    if candidate_ms <= 0.0:
        return 0.0
    return round(baseline_ms / candidate_ms, 2)


def benchmark_workload_metadata(
    library: Any,
    command_line_path: Path,
    sample_paths: list[Path],
    warmup_count: int,
    iteration_count: int,
) -> dict[str, Any]:
    """Benchmarks metadata and catalog decoding across the corpus.

    Args:
        library: Open BloodPbiLibrary handle.
        command_line_path: Path to the bloodpbi CLI executable.
        sample_paths: Model-bearing sample archive paths.
        warmup_count: Warmup iterations per implementation.
        iteration_count: Timed iterations per implementation.
    """
    import pbixray
    from cabi_harness import open_artifact

    total_bytes = sum(sample_path.stat().st_size for sample_path in sample_paths)
    total_megabytes = total_bytes / 1_000_000.0

    def run_cabi_inspect() -> int:
        """Decodes every sample with C ABI inspect_bytes over mmap."""
        output_bytes = 0
        for sample_path in sample_paths:
            with open_artifact(sample_path) as artifact:
                payload = library.inspect_bytes(artifact.name, artifact.kind_hint, artifact.data)
                output_bytes += len(payload)
        return output_bytes

    def run_cabi_catalog_ipc() -> int:
        """Exports all thirteen catalog tables as Arrow IPC over mmap."""
        output_bytes = 0
        for sample_path in sample_paths:
            with open_artifact(sample_path) as artifact:
                payload = library.export_all_catalog(artifact.name, artifact.kind_hint, artifact.data, "ipc")
                output_bytes += len(payload)
        return output_bytes

    def run_cli_inspect() -> int:
        """Runs the bloodpbi inspect CLI subprocess on every sample."""
        output_bytes = 0
        for sample_path in sample_paths:
            completed = subprocess.run(
                [str(command_line_path), "inspect", str(sample_path)],
                capture_output=True,
                check=True,
            )
            output_bytes += len(completed.stdout)
        return output_bytes

    def run_pbixray_metadata() -> int:
        """Opens every sample with pbixray and reads all metadata properties."""
        accessed_properties = 0
        for sample_path in sample_paths:
            reference = pbixray.PBIXRay(str(sample_path))
            for attribute_name in PBIXRAY_METADATA_ATTRIBUTES:
                if hasattr(reference, attribute_name):
                    _ = getattr(reference, attribute_name)
                    accessed_properties += 1
        return accessed_properties

    runners = (
        ("bloodpbi_cabi_inspect", "bloodpbi C ABI (mmap + inspect_bytes)", run_cabi_inspect),
        (
            "bloodpbi_cabi_export_all_catalog_ipc",
            "bloodpbi C ABI (mmap + export_all_catalog IPC)",
            run_cabi_catalog_ipc,
        ),
        ("bloodpbi_cli_inspect", "bloodpbi CLI (inspect subprocess x file)", run_cli_inspect),
        ("pbixray_metadata", "pbixray (PBIXRay + 9 metadata properties)", run_pbixray_metadata),
    )

    measurements: dict[str, dict[str, Any]] = {}
    for key, label, runner in runners:
        timing = time_callable(runner, warmup_count, iteration_count)
        throughput_mb_per_second = (
            round(total_megabytes / timing["median_seconds"], 2) if timing["median_seconds"] > 0.0 else 0.0
        )
        measurements[key] = {
            "label": label,
            "median_ms": timing["median_ms"],
            "min_ms": timing["min_ms"],
            "max_ms": timing["max_ms"],
            "throughput_mb_per_s": throughput_mb_per_second,
            "result_metric": timing["last_result"],
        }

    baseline_ms = measurements["pbixray_metadata"]["median_ms"]
    for measurement in measurements.values():
        measurement["speedup_vs_pbixray"] = compute_speedup(baseline_ms, measurement["median_ms"])

    return {
        "file_count": len(sample_paths),
        "total_bytes": total_bytes,
        "total_megabytes": round(total_megabytes, 2),
        "results": measurements,
    }


def benchmark_workload_rows(
    library: Any,
    corpus_tables: list[tuple[Path, list[str]]],
    warmup_count: int,
    iteration_count: int,
) -> dict[str, Any]:
    """Benchmarks full VertiPaq row extraction across all corpus tables.

    Args:
        library: Open BloodPbiLibrary handle.
        corpus_tables: Pairs of sample paths and table names.
        warmup_count: Warmup iterations per implementation.
        iteration_count: Timed iterations per implementation.
    """
    import pbixray
    import polars
    import pyarrow
    import pyarrow.ipc
    from cabi_harness import ModelSession, TableStream

    def run_bloodpbi_arrow_stream_pyarrow() -> tuple[int, int]:
        """Streams all tables per model via zero-copy ArrowArrayStream into PyArrow Tables."""
        table_count = 0
        row_count = 0
        for sample_path, _ in corpus_tables:
            with ModelSession(library, sample_path) as session:
                for table_name in session.tables():
                    with session.open_arrow_reader(table_name) as reader:
                        arrow_table = reader.read_all()
                    table_count += 1
                    row_count += arrow_table.num_rows
        return table_count, row_count

    def run_bloodpbi_arrow_stream_polars() -> tuple[int, int]:
        """Streams all tables per model via zero-copy ArrowArrayStream into Polars DataFrames."""
        table_count = 0
        row_count = 0
        for sample_path, _ in corpus_tables:
            with ModelSession(library, sample_path) as session:
                for table_name in session.tables():
                    with session.open_arrow_reader(table_name) as reader:
                        dataframe = polars.from_arrow(reader.read_all())
                    assert isinstance(dataframe, polars.DataFrame)
                    table_count += 1
                    row_count += dataframe.height
        return table_count, row_count

    def run_bloodpbi_model_polars() -> tuple[int, int]:
        """Streams all tables per model via one ModelSession into Polars DataFrames."""
        table_count = 0
        row_count = 0
        for sample_path, _ in corpus_tables:
            with ModelSession(library, sample_path) as session:
                for table_name in session.tables():
                    ipc_bytes = session.read_table(table_name, stream_format="ipc")
                    dataframe = polars.read_ipc_stream(ipc_bytes)
                    table_count += 1
                    row_count += dataframe.height
        return table_count, row_count

    def run_bloodpbi_model_pyarrow() -> tuple[int, int]:
        """Streams all tables per model via one ModelSession into PyArrow Tables."""
        table_count = 0
        row_count = 0
        for sample_path, _ in corpus_tables:
            with ModelSession(library, sample_path) as session:
                for table_name in session.tables():
                    ipc_bytes = session.read_table(table_name, stream_format="ipc")
                    with pyarrow.ipc.open_stream(pyarrow.BufferReader(ipc_bytes)) as reader:
                        arrow_table = reader.read_all()
                    table_count += 1
                    row_count += arrow_table.num_rows
        return table_count, row_count

    def run_bloodpbi_polars() -> tuple[int, int]:
        """Streams every table independently via stateless TableStream into Polars DataFrames."""
        table_count = 0
        row_count = 0
        for sample_path, table_names in corpus_tables:
            for table_name in table_names:
                with TableStream(library, sample_path, table_name, stream_format="ipc") as stream:
                    ipc_bytes = b"".join(stream)
                dataframe = polars.read_ipc_stream(ipc_bytes)
                table_count += 1
                row_count += dataframe.height
        return table_count, row_count

    def run_pbixray_raw() -> tuple[int, int]:
        """Extracts every table using pbixray get_table."""
        table_count = 0
        row_count = 0
        for sample_path, table_names in corpus_tables:
            reference = pbixray.PBIXRay(str(sample_path))
            for table_name in table_names:
                dataframe = reference.get_table(table_name)
                table_count += 1
                row_count += len(dataframe)
        return table_count, row_count

    def run_pbixray_arrow() -> tuple[int, int]:
        """Extracts every table using pbixray and converts each DataFrame to PyArrow."""
        table_count = 0
        row_count = 0
        for sample_path, table_names in corpus_tables:
            reference = pbixray.PBIXRay(str(sample_path))
            for table_name in table_names:
                dataframe = reference.get_table(table_name)
                arrow_table = pyarrow.Table.from_pandas(dataframe, preserve_index=False)
                table_count += 1
                row_count += arrow_table.num_rows
        return table_count, row_count

    file_count = len(corpus_tables)
    total_tables = sum(len(table_names) for _, table_names in corpus_tables)
    runners = (
        (
            "bloodpbi_model_arrow_stream_pyarrow",
            f"bloodpbi C ABI ArrowArrayStream ({file_count} opens -> PyArrow)",
            run_bloodpbi_arrow_stream_pyarrow,
        ),
        (
            "bloodpbi_model_arrow_stream_polars",
            f"bloodpbi C ABI ArrowArrayStream ({file_count} opens -> Polars)",
            run_bloodpbi_arrow_stream_polars,
        ),
        (
            "bloodpbi_model_session_polars",
            f"bloodpbi C ABI ModelSession IPC ({file_count} opens -> Polars)",
            run_bloodpbi_model_polars,
        ),
        (
            "bloodpbi_model_session_pyarrow",
            f"bloodpbi C ABI ModelSession IPC ({file_count} opens -> PyArrow)",
            run_bloodpbi_model_pyarrow,
        ),
        (
            "bloodpbi_cabi_ipc_polars",
            f"bloodpbi C ABI TableStream ({total_tables} opens -> Polars)",
            run_bloodpbi_polars,
        ),
        ("pbixray_pandas", f"pbixray ({file_count} cached opens -> pandas)", run_pbixray_raw),
        ("pbixray_to_pyarrow", f"pbixray ({file_count} cached opens -> PyArrow)", run_pbixray_arrow),
    )

    measurements: dict[str, dict[str, Any]] = {}
    verified_table_count = 0
    verified_row_count = 0

    for key, label, runner in runners:
        timing = time_callable(runner, warmup_count, iteration_count)
        table_count, row_count = timing["last_result"]
        if verified_table_count == 0:
            verified_table_count = table_count
            verified_row_count = row_count
        elif (table_count, row_count) != (verified_table_count, verified_row_count):
            raise RuntimeError(
                f"Row count mismatch in {key}: got {(table_count, row_count)} vs {(verified_table_count, verified_row_count)}"
            )

        rows_per_second = round(row_count / timing["median_seconds"]) if timing["median_seconds"] > 0.0 else 0
        measurements[key] = {
            "label": label,
            "median_ms": timing["median_ms"],
            "min_ms": timing["min_ms"],
            "max_ms": timing["max_ms"],
            "rows_per_second": rows_per_second,
            "table_count": table_count,
            "row_count": row_count,
        }

    pandas_baseline_ms = measurements["pbixray_pandas"]["median_ms"]
    arrow_baseline_ms = measurements["pbixray_to_pyarrow"]["median_ms"]
    for measurement in measurements.values():
        measurement["speedup_vs_pbixray_pandas"] = compute_speedup(pandas_baseline_ms, measurement["median_ms"])
        measurement["speedup_vs_pbixray_arrow"] = compute_speedup(arrow_baseline_ms, measurement["median_ms"])

    return {
        "file_count": len(corpus_tables),
        "table_count": verified_table_count,
        "row_count": verified_row_count,
        "results": measurements,
    }


def benchmark_workload_projection(
    library: Any,
    targets: tuple[ProjectionTarget, ...],
    warmup_count: int,
    iteration_count: int,
) -> dict[str, Any]:
    """Benchmarks wide fact table full decode against 1-column and 2-column projections.

    Args:
        library: Open BloodPbiLibrary handle.
        targets: Target tables and column lists to benchmark.
        warmup_count: Warmup iterations per case.
        iteration_count: Timed iterations per case.
    """
    import pbixray
    import polars
    from cabi_harness import open_table_arrow_reader

    target_reports: list[dict[str, Any]] = []

    for target in targets:
        sample_path = SAMPLES_DIRECTORY / target.sample_file

        def read_bloodpbi(
            columns: tuple[str, ...] | None,
            bound_sample_path: Path = sample_path,
            bound_table_name: str = target.table_name,
        ) -> tuple[int, int]:
            """Streams selected columns via zero-copy ArrowArrayStream into Polars.

            Args:
                columns: Column subset to project, or None for all columns.
                bound_sample_path: Sample file path bound for the current loop iteration.
                bound_table_name: Table name bound for the current loop iteration.
            """
            with open_table_arrow_reader(library, bound_sample_path, bound_table_name, columns=columns) as reader:
                dataframe = polars.from_arrow(reader.read_all())
            assert isinstance(dataframe, polars.DataFrame)
            return dataframe.height, dataframe.width

        def read_pbixray(
            columns: tuple[str, ...] | None,
            bound_sample_path: Path = sample_path,
            bound_table_name: str = target.table_name,
        ) -> tuple[int, int]:
            """Decodes the table via pbixray and optionally slices columns.

            Args:
                columns: Column subset to slice after decode, or None for all columns.
                bound_sample_path: Sample file path bound for the current loop iteration.
                bound_table_name: Table name bound for the current loop iteration.
            """
            reference = pbixray.PBIXRay(str(bound_sample_path))
            dataframe = reference.get_table(bound_table_name)
            if columns is not None:
                dataframe = dataframe[list(columns)]
            return len(dataframe), len(dataframe.columns)

        cases = (
            ("full", None),
            ("one_column", target.one_column),
            ("two_columns", target.two_columns),
        )
        case_results: dict[str, dict[str, Any]] = {}
        full_row_count = 0
        full_column_count = 0

        for case_key, columns in cases:
            bloodpbi_timing = time_callable(
                lambda selected_columns=columns: read_bloodpbi(selected_columns), warmup_count, iteration_count
            )
            pbixray_timing = time_callable(
                lambda selected_columns=columns: read_pbixray(selected_columns), warmup_count, iteration_count
            )
            blood_row_count, blood_column_count = bloodpbi_timing["last_result"]
            pbixray_row_count, pbixray_column_count = pbixray_timing["last_result"]
            if (blood_row_count, blood_column_count) != (pbixray_row_count, pbixray_column_count):
                raise RuntimeError(
                    f"Shape mismatch on {target.sample_file}::{target.table_name} ({case_key}): "
                    f"{(blood_row_count, blood_column_count)} vs {(pbixray_row_count, pbixray_column_count)}"
                )
            if case_key == "full":
                full_row_count = blood_row_count
                full_column_count = blood_column_count

            case_results[case_key] = {
                "columns": list(columns) if columns is not None else "all",
                "column_count": blood_column_count,
                "bloodpbi_ms": bloodpbi_timing["median_ms"],
                "bloodpbi_min_ms": bloodpbi_timing["min_ms"],
                "bloodpbi_max_ms": bloodpbi_timing["max_ms"],
                "pbixray_ms": pbixray_timing["median_ms"],
                "pbixray_min_ms": pbixray_timing["min_ms"],
                "pbixray_max_ms": pbixray_timing["max_ms"],
                "speedup_vs_pbixray": compute_speedup(pbixray_timing["median_ms"], bloodpbi_timing["median_ms"]),
            }

        full_blood_ms = case_results["full"]["bloodpbi_ms"]
        case_results["one_column"]["bloodpbi_projection_speedup_vs_full"] = compute_speedup(
            full_blood_ms, case_results["one_column"]["bloodpbi_ms"]
        )
        case_results["two_columns"]["bloodpbi_projection_speedup_vs_full"] = compute_speedup(
            full_blood_ms, case_results["two_columns"]["bloodpbi_ms"]
        )

        target_reports.append(
            {
                "sample_file": target.sample_file,
                "table_name": target.table_name,
                "row_count": full_row_count,
                "total_columns": full_column_count,
                "cases": case_results,
            }
        )

    return {"targets": target_reports}


def run_probe_subprocess(probe_arguments: list[str]) -> dict[str, Any]:
    """Executes one isolated memory probe in a fresh Python child process.

    Args:
        probe_arguments: Arguments passed as a JSON payload to the probe subprocess.
    """
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--probe-json",
        json.dumps(probe_arguments),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=300)
    if completed.returncode != 0:
        raise RuntimeError(f"Probe {probe_arguments} failed with {completed.returncode}: {completed.stderr}")
    return json.loads(completed.stdout)


def benchmark_workload_memory(
    command_line_path: Path,
    sample_paths: list[Path],
    quick_mode: bool,
) -> dict[str, Any]:
    """Measures isolated child-process peak RSS on the MIT corpus and a 10 GiB sparse ZIP64 archive.

    Args:
        command_line_path: Path to the bloodpbi CLI executable.
        sample_paths: Model-bearing sample paths for the corpus memory probe.
        quick_mode: Whether to use the smaller row count inside the 10 GiB sparse archive.
    """
    import fixture_builders

    sample_path_strings = [str(sample_path) for sample_path in sample_paths]
    corpus_bloodpbi_arrow = run_probe_subprocess(["corpus-bloodpbi-arrow", *sample_path_strings])
    corpus_bloodpbi_model = run_probe_subprocess(["corpus-bloodpbi-model", *sample_path_strings])
    corpus_bloodpbi = run_probe_subprocess(["corpus-bloodpbi", *sample_path_strings])
    corpus_pbixray = run_probe_subprocess(["corpus-pbixray", *sample_path_strings])

    sparse_rows = SPARSE_QUICK_ROWS if quick_mode else SPARSE_FULL_ROWS
    sparse_segment_rows = SPARSE_QUICK_SEGMENT_ROWS if quick_mode else SPARSE_FULL_SEGMENT_ROWS

    with tempfile.TemporaryDirectory(prefix="bloodpbi-bench-sparse-") as temporary_directory:
        temporary_root = Path(temporary_directory)
        sparse_path = temporary_root / "Sparse10GiB.pbix"
        sparse_model = fixture_builders.build_rows_model(sparse_rows, segment_rows=sparse_segment_rows)
        fixture_builders.write_sparse_pbix(sparse_path, sparse_model, SPARSE_GAP_BLOCKS)

        sparse_status = sparse_path.stat()
        sparse_logical_bytes = sparse_status.st_size
        sparse_disk_bytes = sparse_status.st_blocks * 512

        parquet_output = temporary_root / "readings.parquet"
        ipc_output = temporary_root / "readings.ipc"
        tables_output_dir = temporary_root / "exported-tables"

        sparse_cli_inspect = run_probe_subprocess(
            ["sparse-cli", str(command_line_path), "inspect", str(sparse_path)]
        )
        sparse_cli_parquet = run_probe_subprocess(
            [
                "sparse-cli",
                str(command_line_path),
                "export-table",
                "--table",
                SPARSE_TABLE_NAME,
                "--format",
                "parquet",
                "--out",
                str(parquet_output),
                str(sparse_path),
            ]
        )
        sparse_cli_ipc = run_probe_subprocess(
            [
                "sparse-cli",
                str(command_line_path),
                "export-table",
                "--table",
                SPARSE_TABLE_NAME,
                "--format",
                "ipc",
                "--out",
                str(ipc_output),
                str(sparse_path),
            ]
        )
        sparse_cli_stdout_ipc = run_probe_subprocess(
            [
                "sparse-cli",
                str(command_line_path),
                "export-table",
                "--table",
                SPARSE_TABLE_NAME,
                "--out",
                "-",
                str(sparse_path),
            ]
        )
        sparse_cli_export_tables = run_probe_subprocess(
            [
                "sparse-cli",
                str(command_line_path),
                "export-tables",
                "--format",
                "parquet",
                "--out-dir",
                str(tables_output_dir),
                str(sparse_path),
            ]
        )
        sparse_cabi_stream = run_probe_subprocess(
            ["sparse-cabi", str(sparse_path), SPARSE_TABLE_NAME, "ipc_batches"]
        )
        sparse_pbixray = run_probe_subprocess(
            ["sparse-pbixray", str(sparse_path), str(PBIXRAY_VIRTUAL_CAP_BYTES)]
        )

    return {
        "mit_corpus": {
            "bloodpbi_cabi_arrow_stream": corpus_bloodpbi_arrow,
            "bloodpbi_cabi_model_session": corpus_bloodpbi_model,
            "bloodpbi_cabi_stream": corpus_bloodpbi,
            "pbixray": corpus_pbixray,
            "memory_ratio_pbixray_over_bloodpbi_arrow": round(
                corpus_pbixray["peak_bytes"] / max(corpus_bloodpbi_arrow["peak_bytes"], 1), 2
            ),
            "memory_ratio_pbixray_over_bloodpbi_model": round(
                corpus_pbixray["peak_bytes"] / max(corpus_bloodpbi_model["peak_bytes"], 1), 2
            ),
            "memory_ratio_pbixray_over_bloodpbi": round(
                corpus_pbixray["peak_bytes"] / max(corpus_bloodpbi["peak_bytes"], 1), 2
            ),
        },
        "sparse_zip64": {
            "logical_bytes": sparse_logical_bytes,
            "logical_gib": round(sparse_logical_bytes / GIBIBYTE, 2),
            "disk_bytes": sparse_disk_bytes,
            "disk_mib": round(sparse_disk_bytes / MEBIBYTE, 2),
            "row_count": sparse_rows,
            "segment_rows": sparse_segment_rows,
            "results": {
                "bloodpbi_cli_inspect": sparse_cli_inspect,
                "bloodpbi_cli_export_parquet": sparse_cli_parquet,
                "bloodpbi_cli_export_ipc": sparse_cli_ipc,
                "bloodpbi_cli_export_stdout_ipc": sparse_cli_stdout_ipc,
                "bloodpbi_cli_export_tables_parquet": sparse_cli_export_tables,
                "bloodpbi_cabi_mmap_stream": sparse_cabi_stream,
                "pbixray_capped_512mib": sparse_pbixray,
            },
        },
    }


def execute_probe_corpus_bloodpbi_arrow(sample_path_strings: list[str]) -> dict[str, Any]:
    """Streams all tables of the given samples through zero-copy ArrowArrayStream inside an isolated process.

    Args:
        sample_path_strings: File paths to process.
    """
    from cabi_harness import BloodPbiLibrary, ModelSession

    start_time = time.perf_counter()
    table_count = 0
    row_count = 0
    batch_count = 0

    with BloodPbiLibrary() as library:
        for sample_path_string in sample_path_strings:
            with ModelSession(library, Path(sample_path_string)) as session:
                for table_name in session.tables():
                    with session.open_arrow_reader(table_name) as reader:
                        for batch in reader:
                            row_count += batch.num_rows
                            batch_count += 1
                    table_count += 1

    elapsed_seconds = time.perf_counter() - start_time
    peak_bytes = read_peak_rss_bytes()
    return {
        "status": "ok",
        "table_count": table_count,
        "row_count": row_count,
        "batch_count": batch_count,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def execute_probe_corpus_bloodpbi_model(sample_path_strings: list[str]) -> dict[str, Any]:
    """Streams all tables of the given samples through C ABI ModelSession inside an isolated process.

    Args:
        sample_path_strings: File paths to process.
    """
    from cabi_harness import BloodPbiLibrary, ModelSession

    start_time = time.perf_counter()
    table_count = 0
    row_count = 0
    total_chunk_bytes = 0

    with BloodPbiLibrary() as library:
        for sample_path_string in sample_path_strings:
            with ModelSession(library, Path(sample_path_string)) as session:
                for table_name in session.tables():
                    rows = session.open_table(table_name, stream_format="ipc_batches")
                    while True:
                        chunk = library.model_next(session._handle, session._data)
                        if not chunk:
                            break
                        total_chunk_bytes += len(chunk)
                    row_count += rows
                    table_count += 1

    elapsed_seconds = time.perf_counter() - start_time
    peak_bytes = read_peak_rss_bytes()
    return {
        "status": "ok",
        "table_count": table_count,
        "row_count": row_count,
        "chunk_bytes": total_chunk_bytes,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def execute_probe_corpus_bloodpbi(sample_path_strings: list[str]) -> dict[str, Any]:
    """Streams all tables of the given samples through the C ABI inside an isolated process.

    Args:
        sample_path_strings: File paths to process.
    """
    from cabi_harness import BloodPbiLibrary, TableStream, inspect_artifact

    start_time = time.perf_counter()
    table_count = 0
    row_count = 0
    total_chunk_bytes = 0

    with BloodPbiLibrary() as library:
        for sample_path_string in sample_path_strings:
            sample_path = Path(sample_path_string)
            semantic_model = inspect_artifact(library, sample_path)["semantic_model"]
            table_names = [
                table["name"]
                for table in semantic_model["tables"]
                if any(column["kind"] != "rowNumber" for column in table["columns"])
            ]
            for table_name in table_names:
                with TableStream(library, sample_path, table_name, stream_format="ipc_batches") as stream:
                    for chunk in stream:
                        total_chunk_bytes += len(chunk)
                    row_count += stream.row_count
                    table_count += 1

    elapsed_seconds = time.perf_counter() - start_time
    peak_bytes = read_peak_rss_bytes()
    return {
        "status": "ok",
        "table_count": table_count,
        "row_count": row_count,
        "chunk_bytes": total_chunk_bytes,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def execute_probe_corpus_pbixray(sample_path_strings: list[str]) -> dict[str, Any]:
    """Extracts all tables of the given samples through pbixray inside an isolated process.

    Args:
        sample_path_strings: File paths to process.
    """
    import pbixray

    start_time = time.perf_counter()
    table_count = 0
    row_count = 0

    for sample_path_string in sample_path_strings:
        reference = pbixray.PBIXRay(sample_path_string)
        for table_name in reference.tables:
            dataframe = reference.get_table(str(table_name))
            table_count += 1
            row_count += len(dataframe)

    elapsed_seconds = time.perf_counter() - start_time
    peak_bytes = read_peak_rss_bytes()
    return {
        "status": "ok",
        "table_count": table_count,
        "row_count": row_count,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def execute_probe_sparse_cli(command_arguments: list[str]) -> dict[str, Any]:
    """Runs a CLI command and measures child process peak RSS and elapsed time.

    Args:
        command_arguments: Executable path and arguments.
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


def execute_probe_sparse_cabi(source_path: str, table_name: str, stream_format: str) -> dict[str, Any]:
    """Streams a table from the sparse archive via C ABI mmap and measures peak RSS.

    Args:
        source_path: Path to the sparse archive.
        table_name: Table to stream.
        stream_format: Stream chunk format.
    """
    from cabi_harness import BloodPbiLibrary, TableStream

    start_time = time.perf_counter()
    total_chunk_bytes = 0
    with (
        BloodPbiLibrary() as library,
        TableStream(library, source_path, table_name, stream_format=stream_format) as stream,
    ):
        for chunk in stream:
            total_chunk_bytes += len(chunk)
        row_count = stream.row_count
    elapsed_seconds = time.perf_counter() - start_time

    peak_bytes = read_peak_rss_bytes()
    return {
        "status": "ok",
        "row_count": row_count,
        "chunk_bytes": total_chunk_bytes,
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def execute_probe_sparse_pbixray(source_path: str, virtual_cap_bytes_text: str) -> dict[str, Any]:
    """Attempts to open the sparse archive with pbixray under a virtual address space cap.

    Args:
        source_path: Path to the sparse archive.
        virtual_cap_bytes_text: Virtual memory cap in bytes as text.
    """
    import pbixray

    virtual_cap_bytes = int(virtual_cap_bytes_text)
    resource.setrlimit(resource.RLIMIT_AS, (virtual_cap_bytes, virtual_cap_bytes))

    start_time = time.perf_counter()
    status = "ok"
    error_type = ""
    error_message = ""
    try:
        reference = pbixray.PBIXRay(source_path)
        _ = reference.tables
    except (MemoryError, OSError, RuntimeError, ValueError) as error:
        status = "failed"
        error_type = type(error).__name__
        error_message = str(error)
    elapsed_seconds = time.perf_counter() - start_time

    peak_bytes = read_peak_rss_bytes()
    return {
        "status": status,
        "error_type": error_type,
        "error_message": error_message,
        "virtual_cap_mib": round(virtual_cap_bytes / MEBIBYTE, 2),
        "elapsed_ms": round(elapsed_seconds * 1000.0, 3),
        "peak_bytes": peak_bytes,
        "peak_mib": round(peak_bytes / MEBIBYTE, 2),
    }


def dispatch_probe(probe_arguments: list[str]) -> dict[str, Any]:
    """Dispatches an isolated child-process probe mode.

    Args:
        probe_arguments: Mode name followed by mode-specific arguments.
    """
    mode = probe_arguments[0]
    mode_arguments = probe_arguments[1:]
    if mode == "corpus-bloodpbi-arrow":
        return execute_probe_corpus_bloodpbi_arrow(mode_arguments)
    if mode == "corpus-bloodpbi-model":
        return execute_probe_corpus_bloodpbi_model(mode_arguments)
    if mode == "corpus-bloodpbi":
        return execute_probe_corpus_bloodpbi(mode_arguments)
    if mode == "corpus-pbixray":
        return execute_probe_corpus_pbixray(mode_arguments)
    if mode == "sparse-cli":
        return execute_probe_sparse_cli(mode_arguments)
    if mode == "sparse-cabi":
        return execute_probe_sparse_cabi(*mode_arguments)
    if mode == "sparse-pbixray":
        return execute_probe_sparse_pbixray(*mode_arguments)
    raise ValueError(f"Unknown probe mode: {mode}")


def run_benchmark_suite(iterations: int, warmup: int, quick_mode: bool) -> dict[str, Any]:
    """Runs all four benchmark workloads and returns structured results.

    Args:
        iterations: Number of timed iterations per timed workload.
        warmup: Number of warmup iterations per timed workload.
        quick_mode: Whether to run on a reduced subset for fast verification.
    """
    from cabi_harness import BloodPbiLibrary

    environment = collect_environment_metadata()
    command_line_path = resolve_command_line_binary()
    sample_paths = load_model_sample_paths(quick_mode)
    projection_targets = QUICK_PROJECTION_TARGETS if quick_mode else PROJECTION_TARGETS

    with BloodPbiLibrary() as library:
        corpus_tables = discover_corpus_tables(library, sample_paths)
        workload_1 = benchmark_workload_metadata(library, command_line_path, sample_paths, warmup, iterations)
        workload_2 = benchmark_workload_rows(library, corpus_tables, warmup, iterations)
        workload_3 = benchmark_workload_projection(library, projection_targets, warmup, iterations)

    workload_4 = benchmark_workload_memory(command_line_path, sample_paths, quick_mode)
    return {
        "environment": environment,
        "configuration": {
            "iterations": iterations,
            "warmup": warmup,
            "quick_mode": quick_mode,
        },
        "workload_1_metadata": workload_1,
        "workload_2_rows": workload_2,
        "workload_3_projection": workload_3,
        "workload_4_memory": workload_4,
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    """Formats structured benchmark results as a Markdown report.

    Args:
        report: Output dictionary from run_benchmark_suite.
    """
    environment = report["environment"]
    packages = environment["packages"]
    configuration = report["configuration"]
    workload_1 = report["workload_1_metadata"]
    workload_2 = report["workload_2_rows"]
    workload_3 = report["workload_3_projection"]
    workload_4 = report["workload_4_memory"]

    lines = [
        "# bloodpbi vs pbixray Benchmark Report",
        "",
        f"- CPU: {environment['cpu_model']} ({environment['architecture']}, {environment['logical_cpus']} logical CPUs)",
        f"- OS: {environment['operating_system']}",
        f"- Blood: {environment['blood_version']}",
        (
            f"- Python: {environment['python_version']} "
            f"(pbixray {packages['pbixray']}, polars {packages['polars']}, "
            f"pyarrow {packages['pyarrow']}, duckdb {packages['duckdb']})"
        ),
        (
            f"- Configuration: warmup={configuration['warmup']}, "
            f"iterations={configuration['iterations']}, quick={configuration['quick_mode']}"
        ),
        "",
        (
            f"## Workload 1: Metadata and Catalog Decode "
            f"({workload_1['file_count']} files, {workload_1['total_megabytes']:.2f} MB)"
        ),
        "",
        "| Implementation | Median (ms) | Min (ms) | Max (ms) | Throughput (MB/s) | Speedup vs pbixray |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]

    for key, entry in workload_1["results"].items():
        speedup = "baseline" if key.startswith("pbixray_") else f"{entry['speedup_vs_pbixray']:.2f}x"
        lines.append(
            f"| {entry['label']} | {entry['median_ms']:.2f} | {entry['min_ms']:.2f} | "
            f"{entry['max_ms']:.2f} | {entry['throughput_mb_per_s']:.2f} | {speedup} |"
        )

    lines.extend(
        [
            "",
            (
                f"## Workload 2: Full Corpus VertiPaq Row Extraction "
                f"({workload_2['file_count']} files, {workload_2['table_count']} tables, "
                f"{workload_2['row_count']:,} rows)"
            ),
            "",
            "| Implementation | Median (ms) | Min (ms) | Max (ms) | Rows/s | vs pbixray (Arrow) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    for key, entry in workload_2["results"].items():
        comparison = "baseline" if key.startswith("pbixray_") else f"{entry['speedup_vs_pbixray_arrow']:.2f}x"
        lines.append(
            f"| {entry['label']} | {entry['median_ms']:.2f} | {entry['min_ms']:.2f} | "
            f"{entry['max_ms']:.2f} | {entry['rows_per_second']:,} | {comparison} |"
        )

    lines.extend(
        [
            "",
            "## Workload 3: Wide Fact Table Full Decode vs Column Projection",
            "",
            (
                "| Table | Rows | Projection | bloodpbi (ms) | pbixray (ms) | "
                "Speedup vs pbixray | bloodpbi vs Full |"
            ),
            "| --- | ---: | --- | ---: | ---: | ---: | ---: |",
        ]
    )

    for target in workload_3["targets"]:
        table_label = f"{target['sample_file']}::{target['table_name']}"
        cases = target["cases"]
        for case_key, case_label in (
            ("full", f"All ({target['total_columns']} cols)"),
            ("one_column", f"1 col ({', '.join(cases['one_column']['columns'])})"),
            ("two_columns", f"2 cols ({', '.join(cases['two_columns']['columns'])})"),
        ):
            case = cases[case_key]
            projection_gain = (
                f"{case['bloodpbi_projection_speedup_vs_full']:.2f}x"
                if "bloodpbi_projection_speedup_vs_full" in case
                else "1.00x"
            )
            lines.append(
                f"| {table_label} | {target['row_count']:,} | {case_label} | "
                f"{case['bloodpbi_ms']:.2f} | {case['pbixray_ms']:.2f} | "
                f"{case['speedup_vs_pbixray']:.2f}x | {projection_gain} |"
            )

    mit_memory = workload_4["mit_corpus"]
    sparse_memory = workload_4["sparse_zip64"]
    sparse_results = sparse_memory["results"]

    lines.extend(
        [
            "",
            "## Workload 4: Subprocess Peak RSS Memory Scaling",
            "",
            "### MIT Corpus Full Row Extraction (Fresh Subprocess)",
            "",
            "| Implementation | Tables | Rows | Elapsed (ms) | Peak RSS (MiB) |",
            "| --- | ---: | ---: | ---: | ---: |",
            (
                f"| bloodpbi C ABI ArrowArrayStream (mmap zero-copy) | "
                f"{mit_memory['bloodpbi_cabi_arrow_stream']['table_count']} | "
                f"{mit_memory['bloodpbi_cabi_arrow_stream']['row_count']:,} | "
                f"{mit_memory['bloodpbi_cabi_arrow_stream']['elapsed_ms']:.2f} | "
                f"{mit_memory['bloodpbi_cabi_arrow_stream']['peak_mib']:.2f} |"
            ),
            (
                f"| bloodpbi C ABI ModelSession (mmap ipc_batches) | "
                f"{mit_memory['bloodpbi_cabi_model_session']['table_count']} | "
                f"{mit_memory['bloodpbi_cabi_model_session']['row_count']:,} | "
                f"{mit_memory['bloodpbi_cabi_model_session']['elapsed_ms']:.2f} | "
                f"{mit_memory['bloodpbi_cabi_model_session']['peak_mib']:.2f} |"
            ),
            (
                f"| bloodpbi C ABI TableStream (mmap ipc_batches) | {mit_memory['bloodpbi_cabi_stream']['table_count']} | "
                f"{mit_memory['bloodpbi_cabi_stream']['row_count']:,} | "
                f"{mit_memory['bloodpbi_cabi_stream']['elapsed_ms']:.2f} | "
                f"{mit_memory['bloodpbi_cabi_stream']['peak_mib']:.2f} |"
            ),
            (
                f"| pbixray (get_table) | {mit_memory['pbixray']['table_count']} | "
                f"{mit_memory['pbixray']['row_count']:,} | "
                f"{mit_memory['pbixray']['elapsed_ms']:.2f} | "
                f"{mit_memory['pbixray']['peak_mib']:.2f} |"
            ),
            "",
            (
                f"### 10 GiB Sparse ZIP64 Archive "
                f"({sparse_memory['logical_gib']:.2f} GiB logical, {sparse_memory['disk_mib']:.2f} MiB on disk, "
                f"{sparse_memory['row_count']:,} rows)"
            ),
            "",
            "| Implementation | Status | Elapsed (ms) | Peak RSS (MiB) | Notes |",
            "| --- | --- | ---: | ---: | --- |",
            (
                f"| bloodpbi CLI inspect | {sparse_results['bloodpbi_cli_inspect']['status']} | "
                f"{sparse_results['bloodpbi_cli_inspect']['elapsed_ms']:.2f} | "
                f"{sparse_results['bloodpbi_cli_inspect']['peak_mib']:.2f} | pread ZIP64 + ABF directory |"
            ),
            (
                f"| bloodpbi CLI export-table (parquet) | {sparse_results['bloodpbi_cli_export_parquet']['status']} | "
                f"{sparse_results['bloodpbi_cli_export_parquet']['elapsed_ms']:.2f} | "
                f"{sparse_results['bloodpbi_cli_export_parquet']['peak_mib']:.2f} | "
                f"streaming Parquet V2 (Zstd + page indexes) |"
            ),
            (
                f"| bloodpbi CLI export-table (ipc) | {sparse_results['bloodpbi_cli_export_ipc']['status']} | "
                f"{sparse_results['bloodpbi_cli_export_ipc']['elapsed_ms']:.2f} | "
                f"{sparse_results['bloodpbi_cli_export_ipc']['peak_mib']:.2f} | streaming Arrow IPC |"
            ),
            (
                f"| bloodpbi CLI export-table (--out - ipc) | "
                f"{sparse_results['bloodpbi_cli_export_stdout_ipc']['status']} | "
                f"{sparse_results['bloodpbi_cli_export_stdout_ipc']['elapsed_ms']:.2f} | "
                f"{sparse_results['bloodpbi_cli_export_stdout_ipc']['peak_mib']:.2f} | stdout Arrow IPC pipe |"
            ),
            (
                f"| bloodpbi CLI export-tables (parquet) | "
                f"{sparse_results['bloodpbi_cli_export_tables_parquet']['status']} | "
                f"{sparse_results['bloodpbi_cli_export_tables_parquet']['elapsed_ms']:.2f} | "
                f"{sparse_results['bloodpbi_cli_export_tables_parquet']['peak_mib']:.2f} | "
                f"single-sweep all-table Parquet V2 |"
            ),
            (
                f"| bloodpbi C ABI (mmap stream ipc_batches) | {sparse_results['bloodpbi_cabi_mmap_stream']['status']} | "
                f"{sparse_results['bloodpbi_cabi_mmap_stream']['elapsed_ms']:.2f} | "
                f"{sparse_results['bloodpbi_cabi_mmap_stream']['peak_mib']:.2f} | "
                f"{sparse_results['bloodpbi_cabi_mmap_stream']['row_count']:,} rows streamed |"
            ),
            (
                f"| pbixray (512 MiB RLIMIT_AS cap) | {sparse_results['pbixray_capped_512mib']['status']} | "
                f"{sparse_results['pbixray_capped_512mib']['elapsed_ms']:.2f} | "
                f"{sparse_results['pbixray_capped_512mib']['peak_mib']:.2f} | "
                f"{sparse_results['pbixray_capped_512mib']['error_type']} |"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def parse_arguments(argument_list: list[str] | None = None) -> argparse.Namespace:
    """Parses command line arguments for the benchmark runner.

    Args:
        argument_list: Explicit argument list, or None to read sys.argv.
    """
    parser = argparse.ArgumentParser(description="Benchmark bloodpbi against pbixray.")
    parser.add_argument("--iterations", type=int, default=None, help="Timed iterations per workload.")
    parser.add_argument("--warmup", type=int, default=None, help="Warmup iterations per workload.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON output.")
    parser.add_argument("--quick", action="store_true", help="Run a fast subset for automated test verification.")
    parser.add_argument("--probe-json", default=None, help="Internal child-process memory probe JSON payload.")
    return parser.parse_args(argument_list)


def main(argument_list: list[str] | None = None) -> int:
    """Entry point for running benchmarks or isolated memory probes.

    Args:
        argument_list: Explicit argument list, or None to read sys.argv.
    """
    arguments = parse_arguments(argument_list)
    if arguments.probe_json is not None:
        measurement = dispatch_probe(json.loads(arguments.probe_json))
        sys.stdout.write(json.dumps(measurement))
        return 0

    default_iterations = 1 if arguments.quick else 5
    default_warmup = 0 if arguments.quick else 1
    iterations = default_iterations if arguments.iterations is None else max(arguments.iterations, 1)
    warmup = default_warmup if arguments.warmup is None else max(arguments.warmup, 0)

    report = run_benchmark_suite(iterations=iterations, warmup=warmup, quick_mode=arguments.quick)
    if arguments.as_json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(format_markdown_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
