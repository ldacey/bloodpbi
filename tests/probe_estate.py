"""Runs bloodpbi across local Power BI artifacts and emits identifier-free timing, memory, and storage telemetry."""

from __future__ import annotations

import argparse
from collections import Counter
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

KIBIBYTE = 1024
MEBIBYTE = 1024 * 1024
AUTO_DATE_PREFIXES = ("localdatetable_", "datetabletemplate_")
KNOWN_EXTENSIONS = frozenset(
    {
        ".pbix",
        ".pbit",
        ".pbip",
        ".rdl",
        ".vpax",
        ".abf",
        ".bim",
        ".tmdl",
        ".json",
        ".pq",
        ".mashup",
        ".sqlitedb",
    }
)
SAFE_ERROR_WORDS = frozenset(
    {
        "a",
        "already",
        "ambiguous",
        "an",
        "and",
        "archive",
        "artifact",
        "at",
        "backup",
        "bad",
        "batch",
        "be",
        "beside",
        "bi",
        "by",
        "bytes",
        "cannot",
        "choose",
        "column",
        "columns",
        "compression",
        "corrupt",
        "damaged",
        "data",
        "dataflow",
        "datamashup",
        "decode",
        "definition",
        "directory",
        "does",
        "editor",
        "empty",
        "encrypted",
        "error",
        "exactly",
        "exists",
        "export",
        "failed",
        "file",
        "files",
        "folder",
        "folders",
        "format",
        "has",
        "have",
        "hold",
        "holds",
        "in",
        "input",
        "invalid",
        "ipc",
        "is",
        "it",
        "json",
        "kind",
        "label",
        "large",
        "least",
        "limit",
        "many",
        "map",
        "mashup",
        "metadata",
        "missing",
        "mode",
        "model",
        "more",
        "name",
        "names",
        "neither",
        "no",
        "not",
        "object",
        "of",
        "one",
        "or",
        "output",
        "parquet",
        "password",
        "path",
        "pbip",
        "pbir",
        "power",
        "project",
        "projects",
        "query",
        "rdl",
        "read",
        "report",
        "rewrite",
        "row",
        "rows",
        "schema",
        "semantic",
        "sensitivity",
        "split",
        "storage",
        "store",
        "stores",
        "stream",
        "table",
        "tables",
        "tabular",
        "than",
        "that",
        "the",
        "them",
        "this",
        "tmdl",
        "tmsl",
        "to",
        "too",
        "truncated",
        "unknown",
        "unsupported",
        "use",
        "valid",
        "vertipaq",
        "vpax",
        "which",
        "xml",
        "xpress9",
        "zip",
    }
)


def read_package_version(package_name: str) -> str:
    """Reads the installed version of a Python distribution or returns not-installed.

    Args:
        package_name: Distribution name to query.
    """
    try:
        return importlib.metadata.version(package_name)
    except importlib.metadata.PackageNotFoundError:
        return "not-installed"


def resolve_binary_path(explicit_binary: str | None) -> Path:
    """Locates bloodpbi or bloodpbi.exe adjacent to this script, in build/, or on PATH.

    Args:
        explicit_binary: Optional explicit path passed via --binary.
    """
    if explicit_binary is not None:
        candidate = Path(explicit_binary).resolve()
        if not candidate.is_file():
            raise FileNotFoundError(f"bloodpbi binary not found at {candidate}")
        return candidate

    binary_names = ("pbi-probe.exe", "bloodpbi.exe") if sys.platform == "win32" else ("pbi-probe", "bloodpbi")
    script_directory = Path(__file__).resolve().parent
    for binary_name in binary_names:
        local_candidates = (
            script_directory / binary_name,
            script_directory.parent / "build" / binary_name,
        )
        for candidate in local_candidates:
            if candidate.is_file():
                return candidate

    for binary_name in (*binary_names, "pbi-probe", "bloodpbi"):
        path_match = shutil.which(binary_name)
        if path_match is not None:
            return Path(path_match).resolve()

    raise FileNotFoundError("Could not locate pbi-probe or bloodpbi binary adjacent to probe_estate.py, in build/, or on PATH.")


def read_windows_process_peak_bytes(process_handle: int) -> int:
    """Queries Win32 PeakWorkingSetSize from an open process handle before handle closure.

    Args:
        process_handle: Open Win32 process HANDLE integer from subprocess.Popen._handle.
    """
    import ctypes

    class ProcessMemoryCounters(ctypes.Structure):
        """Win32 PROCESS_MEMORY_COUNTERS structure."""

        _fields_ = [
            ("size", ctypes.c_uint32),
            ("page_fault_count", ctypes.c_uint32),
            ("peak_working_set_bytes", ctypes.c_size_t),
            ("other_counters", ctypes.c_size_t * 7),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    kernel.K32GetProcessMemoryInfo.restype = ctypes.c_int

    counters = ProcessMemoryCounters(size=ctypes.sizeof(ProcessMemoryCounters))
    succeeded = kernel.K32GetProcessMemoryInfo(
        ctypes.c_void_p(process_handle),
        ctypes.byref(counters),
        counters.size,
    )
    if not succeeded:
        return 0

    return int(counters.peak_working_set_bytes)


def redact_error_text(raw_stderr: str) -> str:
    """Sanitizes CLI error output using a strict vocabulary allowlist so zero paths or names leak.

    Args:
        raw_stderr: Raw standard error text emitted by bloodpbi.
    """
    cleaned = raw_stderr.strip()
    if not cleaned:
        return ""

    first_line = cleaned.splitlines()[0].strip()
    if first_line.startswith("bloodpbi:"):
        first_line = first_line[len("bloodpbi:") :].strip()

    first_line = re.sub(r"'[^']*'|\"[^\"]*\"", "'<IDENT>'", first_line)
    first_line = re.sub(r"\[[^\]]*\]", "[<IDENT>]", first_line)
    first_line = re.sub(r"(?:[A-Za-z]:\\|\\\\|/)[^\s:]*", "<PATH>", first_line)

    sanitized_tokens: list[str] = []
    for raw_token in re.findall(r"<PATH>|'<IDENT>'|\[<IDENT>\]|[A-Za-z0-9_]+|[^\sA-Za-z0-9_]+", first_line):
        if raw_token in {"<PATH>", "'<IDENT>'", "[<IDENT>]"}:
            sanitized_tokens.append(raw_token)
        elif raw_token.isdigit():
            sanitized_tokens.append(raw_token)
        elif raw_token.isalpha() or "_" in raw_token:
            if raw_token.lower() in SAFE_ERROR_WORDS:
                sanitized_tokens.append(raw_token)
            else:
                sanitized_tokens.append("<IDENT>")
        elif raw_token in {":", ",", ".", ";", "(", ")", "{", "}", "-", "--"}:
            sanitized_tokens.append(raw_token)

    return " ".join(sanitized_tokens)


def write_progress(message: str) -> None:
    """Writes one identifier-free progress line to standard error immediately.

    Args:
        message: Redacted status text to display during long runs.
    """
    sys.stderr.write(f"{message}\n")
    sys.stderr.flush()


def run_timed_command(
    command_arguments: list[str],
    stdout_path: Path,
    stderr_path: Path,
    progress_prefix: str | None = None,
    expected_lines: int = 0,
) -> dict[str, Any]:
    """Executes one CLI command into temporary output files and records elapsed time and peak memory.

    Args:
        command_arguments: Executable path followed by CLI arguments.
        stdout_path: Temporary file receiving standard output.
        stderr_path: Temporary file receiving standard error.
        progress_prefix: Optional redacted prefix for live per-line progress logs.
        expected_lines: Optional expected output line count for progress display.
    """
    with stdout_path.open("wb") as stdout_handle, stderr_path.open("wb") as stderr_handle:
        start_ns = time.perf_counter_ns()
        if progress_prefix is None:
            if sys.platform == "win32":
                process = subprocess.Popen(
                    command_arguments,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout_handle,
                    stderr=stderr_handle,
                )
                with process:
                    exit_code = process.wait()
                    peak_memory_bytes = read_windows_process_peak_bytes(int(process._handle))
            else:
                file_actions = [
                    (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                    (os.POSIX_SPAWN_DUP2, stdout_handle.fileno(), 1),
                    (os.POSIX_SPAWN_DUP2, stderr_handle.fileno(), 2),
                ]
                process_id = os.posix_spawn(
                    command_arguments[0],
                    command_arguments,
                    os.environ,
                    file_actions=file_actions,
                )
                _, wait_status, resource_usage = os.wait4(process_id, 0)
                exit_code = os.waitstatus_to_exitcode(wait_status)
                rss_multiplier = 1 if sys.platform == "darwin" else KIBIBYTE
                peak_memory_bytes = int(resource_usage.ru_maxrss) * rss_multiplier
        elif sys.platform == "win32":
            process = subprocess.Popen(
                command_arguments,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr_handle,
            )
            with process:
                completed_lines = 0
                if process.stdout is not None:
                    for raw_line in process.stdout:
                        stdout_handle.write(raw_line)
                        completed_lines += 1
                        elapsed_seconds = (time.perf_counter_ns() - start_ns) / 1_000_000_000.0
                        total_label = f"/{expected_lines}" if expected_lines > 0 else ""
                        write_progress(
                            f"{progress_prefix}: exported {completed_lines}{total_label} tables ({elapsed_seconds:.1f}s)"
                        )
                exit_code = process.wait()
                peak_memory_bytes = read_windows_process_peak_bytes(int(process._handle))
        else:
            read_fd, write_fd = os.pipe()
            file_actions = [
                (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                (os.POSIX_SPAWN_CLOSE, read_fd),
                (os.POSIX_SPAWN_DUP2, write_fd, 1),
                (os.POSIX_SPAWN_DUP2, stderr_handle.fileno(), 2),
            ]
            try:
                process_id = os.posix_spawn(
                    command_arguments[0],
                    command_arguments,
                    os.environ,
                    file_actions=file_actions,
                )
            except Exception:
                os.close(read_fd)
                os.close(write_fd)
                raise
            os.close(write_fd)
            completed_lines = 0
            with os.fdopen(read_fd, "rb") as pipe_reader:
                for raw_line in pipe_reader:
                    stdout_handle.write(raw_line)
                    completed_lines += 1
                    elapsed_seconds = (time.perf_counter_ns() - start_ns) / 1_000_000_000.0
                    total_label = f"/{expected_lines}" if expected_lines > 0 else ""
                    write_progress(
                        f"{progress_prefix}: exported {completed_lines}{total_label} tables ({elapsed_seconds:.1f}s)"
                    )
            _, wait_status, resource_usage = os.wait4(process_id, 0)
            exit_code = os.waitstatus_to_exitcode(wait_status)
            rss_multiplier = 1 if sys.platform == "darwin" else KIBIBYTE
            peak_memory_bytes = int(resource_usage.ru_maxrss) * rss_multiplier
        elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)

    output_bytes = stdout_path.stat().st_size if stdout_path.is_file() else 0
    error_text = stderr_path.read_text(encoding="utf-8", errors="replace") if exit_code != 0 else ""

    return {
        "exit_code": exit_code,
        "elapsed_ms": elapsed_ms,
        "peak_memory_bytes": peak_memory_bytes,
        "peak_memory_mib": round(peak_memory_bytes / MEBIBYTE, 2),
        "output_bytes": output_bytes,
        "error_kind": redact_error_text(error_text),
    }


def classify_input_kind(target_path: Path) -> str:
    """Classifies an input path into directory, a known Power BI extension, or .other.

    Args:
        target_path: File or directory path being probed.
    """
    if target_path.is_dir():
        return "directory"

    suffix = target_path.suffix.lower()
    if suffix in KNOWN_EXTENSIONS:
        return suffix

    return ".other"


def compute_target_size_bytes(target_path: Path) -> int:
    """Computes total byte size of a single file or all regular files inside a folder.

    Args:
        target_path: File or folder path to measure.
    """
    if target_path.is_file():
        return target_path.stat().st_size

    total_bytes = 0
    for child in target_path.rglob("*"):
        if child.is_file():
            total_bytes += child.stat().st_size
    return total_bytes


def is_auto_date_name(table_name: str) -> bool:
    """Checks whether a table name or file stem matches Power BI Auto Date/Time prefixes.

    Args:
        table_name: Table name or Parquet stem to test.
    """
    return table_name.lower().startswith(AUTO_DATE_PREFIXES)


def summarize_inspect_and_audit(inspect_payload: dict[str, Any], audit_payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Extracts identifier-free model, storage, and audit histograms from inspect and audit JSON objects.

    Args:
        inspect_payload: Parsed JSON from bloodpbi inspect.
        audit_payload: Parsed JSON from bloodpbi audit.
    """
    column_data_types: Counter[str] = Counter()
    column_kinds: Counter[str] = Counter()
    partition_kinds: Counter[str] = Counter()
    partition_modes: Counter[str] = Counter()
    auto_date_table_count = 0
    measure_only_table_count = 0
    refresh_policy_table_count = 0
    row_number_keys: set[tuple[str, str]] = set()

    semantic_model = inspect_payload.get("semantic_model")
    if isinstance(semantic_model, dict):
        for table in semantic_model.get("tables") or []:
            table_name = str(table.get("name") or "")
            if is_auto_date_name(table_name):
                auto_date_table_count += 1
            if table.get("refresh_policy") is not None:
                refresh_policy_table_count += 1

            columns = table.get("columns") or []
            non_row_number_columns = 0
            for column in columns:
                kind = str(column.get("kind") or "unknown")
                data_type = str(column.get("data_type") or "unknown")
                column_name = str(column.get("name") or "")
                column_kinds[kind] += 1
                column_data_types[data_type] += 1
                if kind == "rowNumber":
                    row_number_keys.add((table_name, column_name))
                else:
                    non_row_number_columns += 1
            if non_row_number_columns == 0:
                measure_only_table_count += 1

            for partition in table.get("partitions") or []:
                partition_kinds[str(partition.get("kind") or "unknown")] += 1
                partition_modes[str(partition.get("mode") or "unknown")] += 1

    model_summary = {
        "detected_kind": str(inspect_payload.get("kind") or "unknown"),
        "counts": dict(audit_payload.get("counts") or {}),
        "auto_date_table_count": auto_date_table_count,
        "measure_only_table_count": measure_only_table_count,
        "refresh_policy_table_count": refresh_policy_table_count,
        "column_data_types": dict(sorted(column_data_types.items())),
        "column_kinds": dict(sorted(column_kinds.items())),
        "partition_kinds": dict(sorted(partition_kinds.items())),
        "partition_modes": dict(sorted(partition_modes.items())),
        "diagnostic_count": len(inspect_payload.get("diagnostics") or []),
    }

    storage = inspect_payload.get("storage")
    physical_encodings: Counter[str] = Counter()
    data_bytes = 0
    dictionary_bytes = 0
    hierarchy_bytes = 0
    relationship_bytes = 0
    user_hierarchy_bytes = 0
    max_table_rows = 0
    total_stored_rows = 0
    max_distinct_count = 0
    max_dictionary_bytes = 0
    max_segment_count = 0
    max_partition_count = 0
    max_bit_width = 0
    nullable_column_count = 0

    storage_compression = ""
    compressed_abf_bytes = 0
    decompressed_abf_bytes = 0

    if isinstance(storage, dict):
        storage_compression = str(storage.get("compression") or "")
        compressed_abf_bytes = int(storage.get("compressed_bytes") or 0)
        decompressed_abf_bytes = int(storage.get("decompressed_abf_bytes") or 0)
        for table_storage in storage.get("tables") or []:
            storage_table_name = str(table_storage.get("table") or "")
            row_count = int(table_storage.get("row_count") or 0)
            partition_count = int(table_storage.get("partition_count") or 0)
            max_table_rows = max(max_table_rows, row_count)
            total_stored_rows += row_count
            max_partition_count = max(max_partition_count, partition_count)
            relationship_bytes += int(table_storage.get("relationship_bytes") or 0)
            user_hierarchy_bytes += int(table_storage.get("user_hierarchy_bytes") or 0)

            for column_storage in table_storage.get("columns") or []:
                storage_column_name = str(column_storage.get("column") or "")
                encoding_label = str(column_storage.get("physical_encoding") or "unstored")
                physical_encodings[encoding_label] += 1
                column_data_bytes = int(column_storage.get("data_bytes") or 0)
                column_dict_bytes = int(column_storage.get("dictionary_bytes") or 0)
                data_bytes += column_data_bytes
                dictionary_bytes += column_dict_bytes
                hierarchy_bytes += int(column_storage.get("hierarchy_bytes") or 0)
                if (storage_table_name, storage_column_name) not in row_number_keys:
                    max_distinct_count = max(max_distinct_count, int(column_storage.get("distinct_count") or 0))
                max_dictionary_bytes = max(max_dictionary_bytes, column_dict_bytes)
                max_segment_count = max(max_segment_count, int(column_storage.get("segment_count") or 0))
                max_partition_count = max(max_partition_count, int(column_storage.get("partition_count") or 0))
                max_bit_width = max(max_bit_width, int(column_storage.get("max_bit_width") or 0))
                if column_storage.get("has_nulls"):
                    nullable_column_count += 1

    storage_summary = {
        "has_storage": isinstance(storage, dict),
        "compression": storage_compression,
        "compressed_abf_bytes": compressed_abf_bytes,
        "decompressed_abf_bytes": decompressed_abf_bytes,
        "total_vertipaq_bytes": int(audit_payload.get("total_bytes") or 0),
        "reclaimable_bytes": int(audit_payload.get("reclaimable_bytes") or 0),
        "data_bytes": data_bytes,
        "dictionary_bytes": dictionary_bytes,
        "hierarchy_bytes": hierarchy_bytes,
        "relationship_bytes": relationship_bytes,
        "user_hierarchy_bytes": user_hierarchy_bytes,
        "physical_encodings": dict(sorted(physical_encodings.items())),
        "max_table_rows": max_table_rows,
        "total_stored_rows": total_stored_rows,
        "max_distinct_count": max_distinct_count,
        "max_dictionary_bytes": max_dictionary_bytes,
        "max_segment_count": max_segment_count,
        "max_partition_count": max_partition_count,
        "max_bit_width": max_bit_width,
        "nullable_column_count": nullable_column_count,
    }

    audit_rules: dict[str, dict[str, Any]] = {}
    for finding in audit_payload.get("findings") or []:
        rule_id = str(finding.get("rule_id") or "unknown")
        severity = str(finding.get("severity") or "unknown")
        wasted_bytes = int(finding.get("wasted_bytes") or 0)
        bucket = audit_rules.setdefault(
            rule_id,
            {"severity": severity, "count": 0, "wasted_bytes": 0},
        )
        bucket["count"] += 1
        bucket["wasted_bytes"] += wasted_bytes

    return model_summary, storage_summary, audit_rules


def summarize_expressions_jsonl(expressions_stdout_path: Path) -> list[dict[str, Any]]:
    """Aggregates extracted expression counts by kind, language, mode, and is_mode_decided.

    Args:
        expressions_stdout_path: File containing JSON Lines output from bloodpbi expressions.
    """
    counts: Counter[tuple[str, str, str, bool]] = Counter()
    with expressions_stdout_path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            stripped = raw_line.strip()
            if not stripped:
                continue
            record = json.loads(stripped)
            key = (
                str(record.get("kind") or "unknown"),
                str(record.get("source_lang") or "unknown"),
                str(record.get("mode") or "unknown"),
                bool(record.get("is_mode_decided", True)),
            )
            counts[key] += 1

    return [
        {
            "kind": kind,
            "source_lang": source_lang,
            "mode": mode,
            "is_mode_decided": is_mode_decided,
            "count": count,
        }
        for (kind, source_lang, mode, is_mode_decided), count in sorted(counts.items())
    ]


def run_isolated_verification(
    tables_directory: Path,
    input_size_bytes: int,
    target_path: Path,
    compare_pbixray: bool,
    bloodpbi_export_elapsed_ms: float,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Runs DuckDB Parquet checks and optional pbixray parity in a child Python process to isolate memory and crashes.

    Args:
        tables_directory: Directory holding exported table Parquet files.
        input_size_bytes: Original input artifact byte size.
        target_path: Path to the probed artifact.
        compare_pbixray: Whether to run pbixray comparison inside the child process.
        bloodpbi_export_elapsed_ms: Wall time of bloodpbi export-tables in milliseconds.
    """
    payload = json.dumps(
        {
            "tables_directory": str(tables_directory),
            "input_size_bytes": input_size_bytes,
            "target_path": str(target_path),
            "compare_pbixray": compare_pbixray,
            "bloodpbi_export_elapsed_ms": bloodpbi_export_elapsed_ms,
        }
    )
    completed = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--internal-verify-json", payload],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode == 0 and completed.stdout.strip():
        parsed = json.loads(completed.stdout)
        return parsed["parquet_export_summary"], parsed["pbixray_comparison"]

    fallback_summary = verify_exported_parquet_files_only(tables_directory, input_size_bytes)
    crash_comparison = (
        {"status": "pbixray-subprocess-crashed", "exit_code": completed.returncode}
        if compare_pbixray
        else None
    )
    return fallback_summary, crash_comparison


def verify_exported_parquet_files_only(tables_directory: Path, input_size_bytes: int) -> dict[str, Any]:
    """Computes Parquet file size statistics using stdlib only when an isolated verification child crashes.

    Args:
        tables_directory: Directory holding exported table Parquet files.
        input_size_bytes: Original input artifact byte size.
    """
    parquet_files = sorted(tables_directory.glob("*.parquet"))
    file_sizes = [parquet_file.stat().st_size for parquet_file in parquet_files]
    auto_date_sizes = [
        parquet_file.stat().st_size for parquet_file in parquet_files if is_auto_date_name(parquet_file.stem)
    ]
    user_sizes = [
        parquet_file.stat().st_size for parquet_file in parquet_files if not is_auto_date_name(parquet_file.stem)
    ]
    total_parquet_bytes = sum(file_sizes)
    max_single_bytes = max(file_sizes, default=0)
    median_bytes = int(statistics.median(file_sizes)) if file_sizes else 0

    return {
        "exported_file_count": len(parquet_files),
        "auto_date_file_count": len(auto_date_sizes),
        "auto_date_parquet_bytes": sum(auto_date_sizes),
        "user_table_file_count": len(user_sizes),
        "user_table_parquet_bytes": sum(user_sizes),
        "total_parquet_bytes": total_parquet_bytes,
        "max_single_parquet_bytes": max_single_bytes,
        "max_single_parquet_mib": round(max_single_bytes / MEBIBYTE, 2),
        "median_parquet_bytes": median_bytes,
        "compression_ratio_vs_input": round(total_parquet_bytes / max(input_size_bytes, 1), 4),
        "duckdb_verified": False,
        "duckdb_unreadable_files": 0,
        "duckdb_total_rows": None,
    }


def verify_exported_parquet_directory(tables_directory: Path, input_size_bytes: int) -> dict[str, Any]:
    """Measures exported Parquet file sizes and verifies readability and row totals in DuckDB when installed.

    Args:
        tables_directory: Directory holding exported table Parquet files.
        input_size_bytes: Original input artifact byte size.
    """
    summary = verify_exported_parquet_files_only(tables_directory, input_size_bytes)
    parquet_files = sorted(tables_directory.glob("*.parquet"))

    try:
        import duckdb
    except ImportError:
        return summary

    duckdb_unreadable_files = 0
    total_rows = 0
    with duckdb.connect() as connection:
        for parquet_file in parquet_files:
            try:
                rows = connection.sql(
                    "SELECT COUNT(*) FROM read_parquet(?)",
                    params=[str(parquet_file)],
                ).fetchall()
                total_rows += int(rows[0][0]) if rows else 0
            except Exception:
                duckdb_unreadable_files += 1

    summary["duckdb_verified"] = True
    summary["duckdb_unreadable_files"] = duckdb_unreadable_files
    summary["duckdb_total_rows"] = total_rows
    return summary


def compare_against_pbixray(
    target_path: Path,
    tables_directory: Path,
    bloodpbi_export_elapsed_ms: float,
) -> dict[str, Any]:
    """Compares bloodpbi exported Parquet tables against pbixray row and non-null counts without emitting names.

    Args:
        target_path: Path to the .pbix file.
        tables_directory: Directory holding bloodpbi Parquet exports.
        bloodpbi_export_elapsed_ms: Wall time of bloodpbi export-tables in milliseconds.
    """
    try:
        import duckdb
        import pbixray
    except ImportError:
        return {"status": "skipped-missing-duckdb-or-pbixray"}

    parquet_by_lower_stem = {
        parquet_file.stem.lower(): parquet_file for parquet_file in tables_directory.glob("*.parquet")
    }

    start_ns = time.perf_counter_ns()
    try:
        reference = pbixray.PBIXRay(str(target_path))
        pbixray_tables: list[tuple[str, Any]] = [
            (str(table_name), reference.get_table(str(table_name))) for table_name in reference.tables
        ]
    except Exception as error:
        elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
        return {
            "status": "pbixray-failed",
            "error_type": type(error).__name__,
            "pbixray_elapsed_ms": elapsed_ms,
        }
    pbixray_elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)

    tables_compared = 0
    tables_matched = 0
    missing_parquet_tables = 0
    row_count_mismatches = 0
    null_count_mismatches = 0

    with duckdb.connect() as connection:
        for table_name, reference_dataframe in pbixray_tables:
            if len(reference_dataframe.columns) == 0:
                continue
            sanitized_stem = re.sub(r'[\\/:*?"<>|\x00]+', "_", table_name).strip(" .").lower()
            parquet_file = parquet_by_lower_stem.get(table_name.lower()) or parquet_by_lower_stem.get(sanitized_stem)
            if parquet_file is None:
                missing_parquet_tables += 1
                continue

            tables_compared += 1
            rows = connection.sql("SELECT COUNT(*) FROM read_parquet(?)", params=[str(parquet_file)]).fetchall()
            parquet_rows = int(rows[0][0]) if rows else 0
            if parquet_rows != len(reference_dataframe):
                row_count_mismatches += 1
                continue

            column_mismatch = False
            described_columns = [
                str(column_row[0])
                for column_row in connection.sql(
                    "DESCRIBE SELECT * FROM read_parquet(?)",
                    params=[str(parquet_file)],
                ).fetchall()
            ]
            parquet_columns_by_lower = {name.lower(): name for name in described_columns}
            for raw_column_name in reference_dataframe.columns:
                matched_name = parquet_columns_by_lower.get(str(raw_column_name).lower())
                if matched_name is None:
                    column_mismatch = True
                    break
                quoted = matched_name.replace('"', '""')
                non_null_rows = connection.sql(
                    f'SELECT COUNT("{quoted}") FROM read_parquet(?)',
                    params=[str(parquet_file)],
                ).fetchall()
                parquet_non_null = int(non_null_rows[0][0]) if non_null_rows else 0
                reference_non_null = int(reference_dataframe[raw_column_name].notna().sum())
                if parquet_non_null != reference_non_null:
                    column_mismatch = True
                    break

            if column_mismatch:
                null_count_mismatches += 1
            else:
                tables_matched += 1

    return {
        "status": "ok",
        "pbixray_elapsed_ms": pbixray_elapsed_ms,
        "speedup_vs_pbixray": round(pbixray_elapsed_ms / max(bloodpbi_export_elapsed_ms, 0.001), 2),
        "tables_compared": tables_compared,
        "tables_matched": tables_matched,
        "missing_parquet_tables": missing_parquet_tables,
        "row_count_mismatches": row_count_mismatches,
        "null_count_mismatches": null_count_mismatches,
    }


def probe_one_artifact(
    binary_path: Path,
    target_path: Path,
    artifact_index: int,
    artifact_total: int,
    workspace_directory: Path,
    skip_tables: bool,
    compare_pbixray: bool,
) -> dict[str, Any]:
    """Runs inspect, audit, expressions, export-catalog, and export-tables on one artifact and redacts all names.

    Args:
        binary_path: Resolved path to pbi-probe or bloodpbi executable.
        target_path: Artifact file or project directory to probe.
        artifact_index: One-based anonymous index in the output report.
        artifact_total: Total number of artifacts in this probe run.
        workspace_directory: Temporary directory for command outputs.
        skip_tables: Whether to skip stored table row extraction.
        compare_pbixray: Whether to run optional pbixray parity checks on .pbix inputs.
    """
    input_size_bytes = compute_target_size_bytes(target_path)
    input_size_mib = round(input_size_bytes / MEBIBYTE, 2)
    input_kind = classify_input_kind(target_path)
    prefix = f"[{artifact_index}/{artifact_total}] {input_kind} ({input_size_mib} MiB)"

    inspect_out = workspace_directory / "inspect.json"
    inspect_err = workspace_directory / "inspect.err"
    audit_out = workspace_directory / "audit.json"
    audit_err = workspace_directory / "audit.err"
    expressions_out = workspace_directory / "expressions.jsonl"
    expressions_err = workspace_directory / "expressions.err"
    catalog_out_dir = workspace_directory / "catalog"
    catalog_stdout = workspace_directory / "catalog.out"
    catalog_err = workspace_directory / "catalog.err"
    tables_out_dir = workspace_directory / "tables"
    tables_stdout = workspace_directory / "tables.out"
    tables_err = workspace_directory / "tables.err"

    write_progress(f"{prefix}: running inspect...")
    inspect_metrics = run_timed_command([str(binary_path), "inspect", str(target_path)], inspect_out, inspect_err)
    write_progress(
        f"{prefix}: inspect exit={inspect_metrics['exit_code']} "
        f"in {inspect_metrics['elapsed_ms']} ms ({inspect_metrics['peak_memory_mib']} MiB)"
    )
    if inspect_metrics["exit_code"] != 0:
        return {
            "artifact_index": artifact_index,
            "input_kind": input_kind,
            "input_size_bytes": input_size_bytes,
            "input_size_mib": input_size_mib,
            "status": "decode-failed",
            "commands": {"inspect": inspect_metrics},
        }

    write_progress(f"{prefix}: running audit...")
    audit_metrics = run_timed_command([str(binary_path), "audit", str(target_path)], audit_out, audit_err)
    write_progress(
        f"{prefix}: audit exit={audit_metrics['exit_code']} "
        f"in {audit_metrics['elapsed_ms']} ms ({audit_metrics['peak_memory_mib']} MiB)"
    )

    write_progress(f"{prefix}: running expressions...")
    expressions_metrics = run_timed_command(
        [str(binary_path), "expressions", str(target_path)],
        expressions_out,
        expressions_err,
    )
    write_progress(
        f"{prefix}: expressions exit={expressions_metrics['exit_code']} "
        f"in {expressions_metrics['elapsed_ms']} ms ({expressions_metrics['peak_memory_mib']} MiB)"
    )

    write_progress(f"{prefix}: running export-catalog...")
    catalog_metrics = run_timed_command(
        [str(binary_path), "export-catalog", "--out-dir", str(catalog_out_dir), str(target_path)],
        catalog_stdout,
        catalog_err,
    )
    write_progress(
        f"{prefix}: export-catalog exit={catalog_metrics['exit_code']} "
        f"in {catalog_metrics['elapsed_ms']} ms ({catalog_metrics['peak_memory_mib']} MiB)"
    )

    inspect_payload = json.loads(inspect_out.read_text(encoding="utf-8"))
    audit_payload = json.loads(audit_out.read_text(encoding="utf-8")) if audit_metrics["exit_code"] == 0 else {}
    model_summary, storage_summary, audit_rule_histogram = summarize_inspect_and_audit(inspect_payload, audit_payload)
    expression_histogram = (
        summarize_expressions_jsonl(expressions_out) if expressions_metrics["exit_code"] == 0 else []
    )
    catalog_parquet_bytes = (
        sum(item.stat().st_size for item in catalog_out_dir.glob("*.parquet")) if catalog_out_dir.is_dir() else 0
    )
    catalog_metrics["catalog_parquet_bytes"] = catalog_parquet_bytes

    commands: dict[str, Any] = {
        "inspect": inspect_metrics,
        "audit": audit_metrics,
        "expressions": expressions_metrics,
        "export_catalog": catalog_metrics,
        "export_tables": None,
    }

    parquet_export_summary: dict[str, Any] | None = None
    pbixray_comparison: dict[str, Any] | None = None

    can_export_rows = (
        not skip_tables
        and target_path.is_file()
        and storage_summary["has_storage"]
        and model_summary["detected_kind"] in {"pbix", "abf"}
    )
    if can_export_rows:
        expected_export_tables = max(
            int(model_summary["counts"].get("tables", 0)) - int(model_summary["measure_only_table_count"]),
            0,
        )
        write_progress(
            f"{prefix}: running export-tables ({storage_summary['total_stored_rows']} rows across "
            f"{expected_export_tables} tables)..."
        )
        tables_metrics = run_timed_command(
            [
                str(binary_path),
                "export-tables",
                "--out-dir",
                str(tables_out_dir),
                "--format",
                "parquet",
                str(target_path),
            ],
            tables_stdout,
            tables_err,
            progress_prefix=prefix,
            expected_lines=expected_export_tables,
        )
        write_progress(
            f"{prefix}: export-tables exit={tables_metrics['exit_code']} "
            f"in {tables_metrics['elapsed_ms']} ms ({tables_metrics['peak_memory_mib']} MiB)"
        )
        elapsed_seconds = max(tables_metrics["elapsed_ms"] / 1000.0, 0.000001)
        tables_metrics["input_throughput_mib_per_second"] = round(
            (input_size_bytes / MEBIBYTE) / elapsed_seconds,
            2,
        )
        if tables_metrics["exit_code"] == 0:
            parquet_export_summary, pbixray_comparison = run_isolated_verification(
                tables_directory=tables_out_dir,
                input_size_bytes=input_size_bytes,
                target_path=target_path,
                compare_pbixray=compare_pbixray and input_kind == ".pbix",
                bloodpbi_export_elapsed_ms=tables_metrics["elapsed_ms"],
            )
            verified_rows = parquet_export_summary["duckdb_total_rows"]
            row_basis = verified_rows if verified_rows is not None else storage_summary["total_stored_rows"]
            tables_metrics["rows_per_second"] = int(round(row_basis / elapsed_seconds))
        commands["export_tables"] = tables_metrics

    overall_ok = all(
        metric["exit_code"] == 0 for metric in commands.values() if isinstance(metric, dict)
    )

    return {
        "artifact_index": artifact_index,
        "input_kind": input_kind,
        "input_size_bytes": input_size_bytes,
        "input_size_mib": round(input_size_bytes / MEBIBYTE, 2),
        "status": "ok" if overall_ok else "command-failed",
        "commands": commands,
        "model_summary": model_summary,
        "storage_summary": storage_summary,
        "audit_rule_histogram": audit_rule_histogram,
        "expression_histogram": expression_histogram,
        "parquet_export_summary": parquet_export_summary,
        "pbixray_comparison": pbixray_comparison,
    }


def expand_target_paths(raw_targets: list[str]) -> list[Path]:
    """Expands CLI target arguments into an ordered list of artifact files or project directories.

    Args:
        raw_targets: File or folder paths passed on the command line.
    """
    resolved: list[Path] = []
    for raw_target in raw_targets:
        candidate = Path(raw_target).resolve()
        if not candidate.exists():
            raise FileNotFoundError(f"Target path does not exist: {candidate}")
        resolved.append(candidate)
    return resolved


def read_tool_version(binary_path: Path) -> str:
    """Runs --version on the CLI binary and returns the bare version number without binary branding.

    Args:
        binary_path: Resolved path to the CLI executable.
    """
    completed = subprocess.run(
        [str(binary_path), "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    raw_version = completed.stdout.strip()
    parts = raw_version.split()
    return parts[-1] if parts else raw_version


def parse_arguments(argument_list: list[str] | None = None) -> argparse.Namespace:
    """Parses command-line flags for the redacted estate telemetry probe.

    Args:
        argument_list: Explicit argument list, or None to read sys.argv.
    """
    parser = argparse.ArgumentParser(
        description="Run bloodpbi across Power BI files and emit redacted timing, memory, and storage telemetry JSON.",
    )
    parser.add_argument("targets", nargs="*", help="One or more Power BI files or project folders to probe.")
    parser.add_argument("--binary", default=None, help="Path to bloodpbi or bloodpbi.exe.")
    parser.add_argument("--out", default=None, help="Write the redacted JSON report to this file instead of stdout.")
    parser.add_argument("--work-dir", default=None, help="Scratch directory parent on a disk with free space.")
    parser.add_argument("--skip-tables", action="store_true", help="Skip export-tables row extraction.")
    parser.add_argument(
        "--compare-pbixray",
        action="store_true",
        help="Also run pbixray on .pbix inputs to compare row counts, non-null counts, and elapsed time.",
    )
    parser.add_argument("--internal-verify-json", default=None, help=argparse.SUPPRESS)
    return parser.parse_args(argument_list)


def run_internal_verify(raw_payload: str) -> int:
    """Executes isolated DuckDB Parquet verification and optional pbixray parity inside a child process.

    Args:
        raw_payload: JSON-encoded parameters from run_isolated_verification.
    """
    payload = json.loads(raw_payload)
    tables_directory = Path(payload["tables_directory"])
    input_size_bytes = int(payload["input_size_bytes"])
    target_path = Path(payload["target_path"])
    compare_pbixray = bool(payload["compare_pbixray"])
    bloodpbi_export_elapsed_ms = float(payload["bloodpbi_export_elapsed_ms"])

    parquet_summary = verify_exported_parquet_directory(tables_directory, input_size_bytes)
    pbixray_result = (
        compare_against_pbixray(target_path, tables_directory, bloodpbi_export_elapsed_ms)
        if compare_pbixray
        else None
    )
    sys.stdout.write(
        json.dumps(
            {
                "parquet_export_summary": parquet_summary,
                "pbixray_comparison": pbixray_result,
            }
        )
    )
    return 0


def run_estate_probe(argument_list: list[str] | None = None) -> dict[str, Any]:
    """Executes the full estate probe and returns the redacted telemetry report dictionary.

    Args:
        argument_list: Explicit argument list, or None to read sys.argv.
    """
    arguments = parse_arguments(argument_list)
    if not arguments.targets:
        raise ValueError("At least one target file or directory path is required.")
    binary_path = resolve_binary_path(arguments.binary)
    targets = expand_target_paths(arguments.targets)

    scratch_parent = Path(arguments.work_dir).resolve() if arguments.work_dir else None
    if scratch_parent is not None:
        scratch_parent.mkdir(parents=True, exist_ok=True)

    artifact_reports: list[dict[str, Any]] = []
    artifact_total = len(targets)
    for index, target_path in enumerate(targets, start=1):
        with tempfile.TemporaryDirectory(prefix="pbi-probe-", dir=scratch_parent) as scratch_directory:
            report_entry = probe_one_artifact(
                binary_path=binary_path,
                target_path=target_path,
                artifact_index=index,
                artifact_total=artifact_total,
                workspace_directory=Path(scratch_directory),
                skip_tables=arguments.skip_tables,
                compare_pbixray=arguments.compare_pbixray,
            )
            artifact_reports.append(report_entry)

    return {
        "tool_version": read_tool_version(binary_path),
        "environment": {
            "operating_system": f"{platform.system()} {platform.release()}",
            "architecture": platform.machine(),
            "logical_cpus": os.cpu_count() or 0,
            "python_version": platform.python_version(),
            "duckdb_version": read_package_version("duckdb"),
            "pbixray_version": read_package_version("pbixray"),
        },
        "artifact_count": len(artifact_reports),
        "artifacts": artifact_reports,
    }


def main(argument_list: list[str] | None = None) -> int:
    """Entry point writing redacted JSON telemetry to --out or standard output.

    Args:
        argument_list: Explicit argument list, or None to read sys.argv.
    """
    arguments = parse_arguments(argument_list)
    if arguments.internal_verify_json is not None:
        return run_internal_verify(arguments.internal_verify_json)

    report = run_estate_probe(argument_list)
    encoded = json.dumps(report, indent=2) + "\n"

    if arguments.out is not None:
        output_path = Path(arguments.out)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(encoded, encoding="utf-8")
    else:
        sys.stdout.write(encoded)

    all_succeeded = all(entry.get("status") == "ok" for entry in report["artifacts"])
    return 0 if all_succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
