"""Verifies that probe_estate collects accurate timing, memory, and parity metrics while leaking zero identifiers."""

from __future__ import annotations

import json
from pathlib import Path

import fixture_builders
import probe_estate
import pytest

SAMPLES_DIRECTORY = Path(__file__).resolve().parents[1] / "fixtures" / "mit-samples"


def test_probe_estate_redacts_all_identifiers_and_errors(
    command_line_path: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Canary filenames, table names, column names, formulas, and error paths never appear in probe output or logs.

    Args:
        command_line_path: Prebuilt bloodpbi CLI path from conftest.
        tmp_path: Temporary test directory.
        capsys: Pytest standard output and error capture fixture.
    """
    canary_folder = tmp_path / "CanaryClientVault"
    canary_folder.mkdir()

    canary_bim = canary_folder / "CanarySecretModel.bim"
    canary_bim.write_text(
        json.dumps(
            {
                "name": "CanaryDatabase",
                "model": {
                    "tables": [
                        {
                            "name": "CanaryRevenueTable",
                            "columns": [{"name": "CanaryMarginColumn", "dataType": "int64"}],
                            "measures": [
                                {
                                    "name": "CanaryBrokenMeasure",
                                    "expression": "SUM(CanaryRevenueTable[CanaryMissingColumn])",
                                }
                            ],
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    corrupt_pbix = canary_folder / "CanaryCorruptWorkbook.pbix"
    corrupt_pbix.write_bytes(b"not-a-valid-canary-pbix-archive")

    output_json_path = tmp_path / "telemetry.json"
    exit_code = probe_estate.main(
        [
            "--binary",
            str(command_line_path),
            "--out",
            str(output_json_path),
            str(canary_bim),
            str(corrupt_pbix),
        ]
    )
    assert exit_code == 1

    captured = capsys.readouterr()
    assert "[1/2] .bim" in captured.err
    assert "canary" not in captured.err.lower()
    assert str(tmp_path).lower() not in captured.err.lower()

    raw_report_text = output_json_path.read_text(encoding="utf-8")
    assert "canary" not in raw_report_text.lower()
    assert "blood" not in raw_report_text.lower()
    assert str(tmp_path).lower() not in raw_report_text.lower()

    parsed = json.loads(raw_report_text)
    assert parsed["tool_version"] == "0.4.2"
    assert parsed["artifact_count"] == 2

    healthy_entry = parsed["artifacts"][0]
    assert healthy_entry["status"] == "ok"
    assert healthy_entry["input_kind"] == ".bim"
    assert healthy_entry["model_summary"]["counts"]["tables"] == 1
    assert healthy_entry["audit_rule_histogram"]["broken-dax-ref"]["count"] == 1
    assert healthy_entry["commands"]["inspect"]["peak_memory_bytes"] > 0

    failed_entry = parsed["artifacts"][1]
    assert failed_entry["status"] == "decode-failed"
    assert failed_entry["commands"]["inspect"]["exit_code"] == 2
    assert "<PATH>" in failed_entry["commands"]["inspect"]["error_kind"]


def test_probe_estate_measures_pbix_parquet_and_pbixray_parity(
    command_line_path: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Runs probe_estate on rls_sample_report.pbix and synthetic .pbix and verifies Parquet and pbixray telemetry.

    Args:
        command_line_path: Prebuilt bloodpbi CLI path from conftest.
        tmp_path: Temporary test directory.
        capsys: Pytest standard output and error capture fixture.
    """
    pytest.importorskip("duckdb")
    has_pbixray = True
    try:
        import pbixray
    except ImportError:
        has_pbixray = False
    else:
        assert pbixray is not None

    synthetic_pbix = tmp_path / "SyntheticProbe.pbix"
    synthetic_pbix.write_bytes(fixture_builders.build_pbix())

    rls_sample = SAMPLES_DIRECTORY / "rls_sample_report.pbix"
    arguments = [
        "--binary",
        str(command_line_path),
        "--work-dir",
        str(tmp_path / "scratch"),
        str(rls_sample),
        str(synthetic_pbix),
    ]
    if has_pbixray:
        arguments.insert(0, "--compare-pbixray")

    report = probe_estate.run_estate_probe(arguments)
    captured = capsys.readouterr()
    assert "exported 11/11 tables" in captured.err
    assert "rls_sample_report" not in captured.err.lower()
    assert "dynamic rls" not in captured.err.lower()

    serialized = json.dumps(report)
    assert "rls_sample_report" not in serialized.lower()
    assert "syntheticprobe" not in serialized.lower()
    assert "dynamic rls" not in serialized.lower()
    assert "product code above average" not in serialized.lower()

    rls_entry = report["artifacts"][0]
    assert rls_entry["status"] == "ok"
    assert rls_entry["commands"]["export_tables"]["exit_code"] == 0
    assert rls_entry["commands"]["export_tables"]["peak_memory_bytes"] > 0
    assert rls_entry["commands"]["export_tables"]["rows_per_second"] > 0

    parquet_summary = rls_entry["parquet_export_summary"]
    assert parquet_summary["exported_file_count"] == 11
    assert parquet_summary["auto_date_file_count"] == 2
    assert parquet_summary["user_table_file_count"] == 9
    assert parquet_summary["duckdb_verified"] is True
    assert parquet_summary["duckdb_unreadable_files"] == 0
    assert parquet_summary["max_single_parquet_bytes"] > 0

    if has_pbixray:
        comparison = rls_entry["pbixray_comparison"]
        assert comparison["status"] == "ok"
        assert comparison["tables_compared"] > 0
        assert comparison["tables_matched"] == comparison["tables_compared"]
        assert comparison["row_count_mismatches"] == 0
        assert comparison["null_count_mismatches"] == 0

    leftover_files = list((tmp_path / "scratch").iterdir())
    assert leftover_files == []
