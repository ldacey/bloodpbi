"""Verifies the pbixray benchmark suite in quick mode without mutating repository fixtures."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import benchmark_pbixray
import pytest

BENCHMARK_SCRIPT_PATH = Path(__file__).with_name("benchmark_pbixray.py")
MEMORY_CEILING_BYTES = 256 * benchmark_pbixray.MEBIBYTE
DISK_CEILING_BYTES = 64 * benchmark_pbixray.MEBIBYTE


def test_parse_arguments_defaults_and_flags() -> None:
    """Checks CLI flag parsing for default, JSON and quick configurations."""
    defaults = benchmark_pbixray.parse_arguments([])
    assert defaults.iterations is None
    assert defaults.warmup is None
    assert defaults.as_json is False
    assert defaults.quick is False
    assert defaults.probe_json is None

    configured = benchmark_pbixray.parse_arguments(["--iterations", "3", "--warmup", "2", "--json", "--quick"])
    assert configured.iterations == 3
    assert configured.warmup == 2
    assert configured.as_json is True
    assert configured.quick is True


def test_quick_benchmark_json_and_markdown_report(command_line_path: Path) -> None:
    """Runs the benchmark script in quick JSON mode and verifies all four workloads and Markdown formatting.

    Args:
        command_line_path: Prebuilt bloodpbi CLI path from conftest.
    """
    pytest.importorskip("pbixray")
    pytest.importorskip("polars")
    assert command_line_path.is_file()

    completed = subprocess.run(
        [sys.executable, str(BENCHMARK_SCRIPT_PATH), "--quick", "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr

    report = json.loads(completed.stdout)
    assert report["configuration"]["quick_mode"] is True
    assert report["configuration"]["iterations"] == 1
    assert report["environment"]["packages"]["pbixray"] != "not-installed"
    assert report["environment"]["packages"]["polars"] != "not-installed"

    workload_1 = report["workload_1_metadata"]
    assert workload_1["file_count"] == len(benchmark_pbixray.QUICK_SAMPLE_NAMES)
    assert set(workload_1["results"]) == {
        "bloodpbi_cabi_inspect",
        "bloodpbi_cabi_export_all_catalog_ipc",
        "bloodpbi_cli_inspect",
        "pbixray_metadata",
    }
    for entry in workload_1["results"].values():
        assert entry["median_ms"] > 0.0
        assert entry["throughput_mb_per_s"] > 0.0
        assert entry["speedup_vs_pbixray"] > 0.0

    workload_2 = report["workload_2_rows"]
    assert workload_2["table_count"] > 0
    assert workload_2["row_count"] > 0
    assert set(workload_2["results"]) == {
        "bloodpbi_model_arrow_stream_pyarrow",
        "bloodpbi_model_arrow_stream_polars",
        "bloodpbi_model_session_polars",
        "bloodpbi_model_session_pyarrow",
        "bloodpbi_cabi_ipc_polars",
        "pbixray_pandas",
        "pbixray_to_pyarrow",
    }
    for entry in workload_2["results"].values():
        assert entry["table_count"] == workload_2["table_count"]
        assert entry["row_count"] == workload_2["row_count"]
        assert entry["rows_per_second"] > 0

    workload_3 = report["workload_3_projection"]
    assert len(workload_3["targets"]) == 1
    projection_target = workload_3["targets"][0]
    assert projection_target["row_count"] > 0
    assert projection_target["cases"]["one_column"]["column_count"] == 1
    assert projection_target["cases"]["two_columns"]["column_count"] == 2
    assert projection_target["cases"]["one_column"]["bloodpbi_ms"] > 0.0
    assert projection_target["cases"]["one_column"]["pbixray_ms"] > 0.0

    workload_4 = report["workload_4_memory"]
    mit_memory = workload_4["mit_corpus"]
    assert mit_memory["bloodpbi_cabi_arrow_stream"]["status"] == "ok"
    assert mit_memory["bloodpbi_cabi_model_session"]["status"] == "ok"
    assert mit_memory["bloodpbi_cabi_stream"]["status"] == "ok"
    assert mit_memory["pbixray"]["status"] == "ok"
    assert mit_memory["bloodpbi_cabi_arrow_stream"]["row_count"] == mit_memory["pbixray"]["row_count"]
    assert mit_memory["bloodpbi_cabi_model_session"]["row_count"] == mit_memory["pbixray"]["row_count"]
    assert mit_memory["bloodpbi_cabi_stream"]["row_count"] == mit_memory["pbixray"]["row_count"]
    assert mit_memory["bloodpbi_cabi_arrow_stream"]["peak_bytes"] > 0
    assert mit_memory["bloodpbi_cabi_model_session"]["peak_bytes"] > 0
    assert mit_memory["bloodpbi_cabi_stream"]["peak_bytes"] > 0
    assert mit_memory["pbixray"]["peak_bytes"] > 0

    sparse_memory = workload_4["sparse_zip64"]
    assert sparse_memory["logical_bytes"] > 10 * benchmark_pbixray.GIBIBYTE
    assert sparse_memory["disk_bytes"] < DISK_CEILING_BYTES
    sparse_results = sparse_memory["results"]
    for key in (
        "bloodpbi_cli_inspect",
        "bloodpbi_cli_export_parquet",
        "bloodpbi_cli_export_ipc",
        "bloodpbi_cli_export_stdout_ipc",
        "bloodpbi_cli_export_tables_parquet",
        "bloodpbi_cabi_mmap_stream",
    ):
        assert sparse_results[key]["status"] == "ok", key
        assert sparse_results[key]["peak_bytes"] < MEMORY_CEILING_BYTES, key

    pbixray_sparse = sparse_results["pbixray_capped_512mib"]
    assert pbixray_sparse["status"] == "failed"
    assert pbixray_sparse["error_type"] in ("MemoryError", "OSError")

    markdown = benchmark_pbixray.format_markdown_report(report)
    assert "## Workload 1:" in markdown
    assert "## Workload 2:" in markdown
    assert "## Workload 3:" in markdown
    assert "## Workload 4:" in markdown
    assert "pbixray (512 MiB RLIMIT_AS cap)" in markdown
