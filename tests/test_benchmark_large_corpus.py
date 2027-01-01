"""Verifies the large-corpus benchmark runner and skips cleanly when the external corpus is absent."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import benchmark_large_corpus
import pytest

BENCHMARK_SCRIPT_PATH = Path(__file__).with_name("benchmark_large_corpus.py")
SAMPLE_PBIX_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "mit-samples" / "Adventure_Works_DW_2020.pbix"


def test_parse_arguments_and_path_resolution(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Checks CLI argument parsing and BLOODPBI_LARGE_CORPUS environment fallback.

    Args:
        monkeypatch: Pytest environment patch fixture.
        tmp_path: Temporary directory for path resolution assertions.
    """
    defaults = benchmark_large_corpus.parse_arguments([])
    assert defaults.path is None
    assert defaults.iterations is None
    assert defaults.warmup is None
    assert defaults.as_json is False
    assert defaults.quick is False
    assert defaults.skip_pbixray is False

    custom_file = tmp_path / "custom.pbix"
    monkeypatch.setenv(benchmark_large_corpus.LARGE_CORPUS_ENV_VAR, str(custom_file))
    assert benchmark_large_corpus.resolve_large_corpus_path(None) == custom_file.resolve()

    explicit_file = tmp_path / "explicit.pbix"
    assert benchmark_large_corpus.resolve_large_corpus_path(explicit_file) == explicit_file.resolve()


def test_missing_large_corpus_skips_cleanly(tmp_path: Path) -> None:
    """Ensures the CLI runner exits cleanly without failing when the external corpus file is absent.

    Args:
        tmp_path: Temporary directory containing a nonexistent file path.
    """
    missing_path = tmp_path / "does_not_exist.pbix"
    completed = subprocess.run(
        [sys.executable, str(BENCHMARK_SCRIPT_PATH), "--path", str(missing_path), "--quick"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0
    assert "not found" in completed.stderr


def test_large_benchmark_runner_on_mit_sample(command_line_path: Path) -> None:
    """Exercises all four large-corpus benchmark workloads and Markdown formatting on a small MIT sample.

    Args:
        command_line_path: Prebuilt bloodpbi CLI path from conftest.
    """
    pytest.importorskip("pbixray")
    pytest.importorskip("polars")
    pytest.importorskip("duckdb")
    assert command_line_path.is_file()
    assert SAMPLE_PBIX_PATH.is_file()

    completed = subprocess.run(
        [
            sys.executable,
            str(BENCHMARK_SCRIPT_PATH),
            "--path",
            str(SAMPLE_PBIX_PATH),
            "--table",
            "Sales",
            "--one-col",
            "Sales Amount",
            "--two-cols",
            "OrderDateKey,Sales Amount",
            "--quick",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr

    report = json.loads(completed.stdout)
    assert report["metadata"]["file_name"] == SAMPLE_PBIX_PATH.name
    assert set(report["metadata"]["results"]) == {
        "bloodpbi_cabi_inspect",
        "bloodpbi_cabi_catalog_ipc",
        "bloodpbi_cli_inspect",
        "pbixray_metadata",
    }

    assert report["full_export"]["row_count"] > 0
    assert set(report["full_export"]["results"]) == {
        "bloodpbi_arrow_stream_pyarrow",
        "bloodpbi_arrow_stream_polars",
        "bloodpbi_arrow_stream_duckdb",
        "bloodpbi_cli_zstd_parquet",
        "pbixray_pandas",
        "pbixray_to_pyarrow",
        "pbixray_zstd_parquet",
    }

    projection = report["projection"]
    assert projection["table_name"] == "Sales"
    assert projection["cases"]["one_column"]["column_count"] == 1
    assert projection["cases"]["two_columns"]["column_count"] == 2

    memory = report["memory"]["results"]
    for key in (
        "bloodpbi_cli_inspect",
        "bloodpbi_cli_export_tables_parquet",
        "bloodpbi_cli_export_one_col_parquet",
        "bloodpbi_cabi_arrow_stream_batches",
        "bloodpbi_cabi_arrow_polars",
        "pbixray_all_tables",
    ):
        assert memory[key]["status"] == "ok", key
        assert memory[key]["peak_bytes"] > 0, key

    markdown = benchmark_large_corpus.format_markdown_report(report)
    assert "## Metadata Decode" in markdown
    assert "## Full Export" in markdown
    assert "## Column Projection" in markdown
    assert "## Peak RSS Memory" in markdown


def test_optional_external_large_corpus_inspect(command_line_path: Path) -> None:
    """Smoke-checks inspect on every present external large corpus and skips cleanly in CI.

    Args:
        command_line_path: Prebuilt bloodpbi CLI path from conftest.
    """
    targets = benchmark_large_corpus.discover_default_targets(None)
    existing = [target.path for target in targets if target.path.is_file()]
    if not existing:
        pytest.skip("No external large corpus archives present.")

    for large_path in existing:
        completed = subprocess.run(
            [str(command_line_path), "inspect", str(large_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr
        inspected = json.loads(completed.stdout)
        assert inspected["kind"] == "pbix"
        assert len(inspected["semantic_model"]["tables"]) > 0
