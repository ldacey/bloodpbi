"""Judges the program, the C ABI and the WebAssembly module against independently built files."""

from __future__ import annotations

import json
import mmap
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import duckdb
import fixture_builders
import pytest
from cabi_harness import (
    CATALOG_TABLE_NAMES,
    BloodPbiError,
    BloodPbiLibrary,
    audit_artifact,
    convert_to_bim,
    convert_to_tmdl,
    diff_artifacts,
    export_catalog,
    export_catalog_table,
    export_vpax,
    extract_expressions,
    inspect_artifact,
    load_artifact,
)
from fixture_builders import (
    BROKEN_MEASURE_NAME,
    COLUMN_STORAGES,
    DATE_TABLE_NAME,
    ROW_NUMBER_COLUMN_NAME,
    UNUSED_COLUMN_STORAGE,
)
from table_readers import assert_same_rows, read_ipc

CONTAINER_KINDS = ("pbix", "pbit", "pbip")
COMPRESSIONS = ("none", "xpress9", "xpress9-multithreaded")
TMSL_DEFAULTS = (("defaultMode", "import"), ("ordinal", 0))
WEBASSEMBLY_MAGIC = b"\0asm\x01\0\0\0"
WEBASSEMBLY_SECTION_ORDER = (1, 2, 3, 4, 5, 13, 6, 7, 8, 9, 12, 10, 11)
IMPORT_SECTION = 2
EXPORT_SECTION = 7
FUNCTION_EXPORT = 0
LARGE_OUTPUT_BYTES = 150 * 1024
LARGE_MEASURE_COUNT = 1_500
ABI_SYMBOLS = {
    "bloodpbi_abi_version",
    "bloodpbi_inspect_bytes_into",
    "bloodpbi_audit_bytes_into",
    "bloodpbi_expressions_jsonl_into",
    "bloodpbi_export_ipc_into",
    "bloodpbi_export_parquet_into",
    "bloodpbi_export_all_catalog_into",
    "bloodpbi_convert_tmdl_json_into",
    "bloodpbi_convert_bim_into",
    "bloodpbi_export_vpax_into",
    "bloodpbi_diff_bytes_into",
    "bloodpbi_rewrite_pbir_json_into",
    "bloodpbi_table_stream_open",
    "bloodpbi_table_stream_row_count",
    "bloodpbi_table_stream_schema_ipc_into",
    "bloodpbi_table_stream_next_into",
    "bloodpbi_table_stream_close",
    "bloodpbi_model_open",
    "bloodpbi_model_tables_json_into",
    "bloodpbi_model_open_table",
    "bloodpbi_model_schema_ipc_into",
    "bloodpbi_model_next_into",
    "bloodpbi_model_close",
    "bloodpbi_catalog_arrow_stream_open",
    "bloodpbi_table_arrow_stream_open",
    "bloodpbi_model_arrow_stream_open",
}


def run_program(program_path: Path, *arguments: str | Path) -> subprocess.CompletedProcess[bytes]:
    """Runs the command line program and keeps its output.

    Args:
        program_path: The program.
        arguments: The command line arguments.
    """
    return subprocess.run([program_path, *arguments], capture_output=True, check=False, timeout=60)


def read_program_json(program_path: Path, *arguments: str | Path) -> dict[str, Any]:
    """Runs a command that has to succeed and parses its JSON output.

    Args:
        program_path: The program.
        arguments: The command line arguments.
    """
    result = run_program(program_path, *arguments)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def run_webassembly_host(
    module_path: Path, artifact_path: Path, *stream_arguments: str
) -> subprocess.CompletedProcess[bytes]:
    """Runs the WebAssembly module on an artifact in Node.js, or skips the test without Node.js.

    Args:
        module_path: The WebAssembly module.
        artifact_path: The artifact to read.
        stream_arguments: The table and the format to stream, or nothing to inspect the artifact.
    """
    node_path = shutil.which("node")
    if node_path is None:
        pytest.skip("Install Node.js to run the WebAssembly module.")

    host_path = Path(__file__).with_name("webassembly_host.mjs")
    command = [node_path, host_path, module_path, artifact_path, *stream_arguments]
    return subprocess.run(command, capture_output=True, check=False, timeout=60)


def read_folder(directory: Path) -> dict[str, bytes]:
    """Reads every file below a folder by relative path.

    Args:
        directory: The folder to read.
    """
    return {
        path.relative_to(directory).as_posix(): path.read_bytes() for path in directory.rglob("*") if path.is_file()
    }


def read_json_lines(output: bytes) -> list[dict[str, Any]]:
    """Parses JSON Lines.

    Args:
        output: One JSON object on each line.
    """
    return [json.loads(line) for line in output.split(b"\n") if line]


def describe_definition() -> dict[str, Any]:
    """Describes the TMSL source of the fixtures in the form of describe_model."""
    model = fixture_builders.build_database_definition()["model"]
    join_lines = fixture_builders.join_lines
    return {
        "culture": model["culture"],
        "compatibility_level": fixture_builders.COMPATIBILITY_LEVEL,
        "tables": [
            {
                "name": table["name"],
                "description": table.get("description", ""),
                "is_hidden": table.get("isHidden", False),
                "lineage_tag": table["lineageTag"],
                "columns": [
                    {
                        "name": column["name"],
                        "kind": column.get("type", "data"),
                        "data_type": column["dataType"],
                        "source_column": column.get("sourceColumn", ""),
                        "expression": column.get("expression", ""),
                        "format_string": column.get("formatString", ""),
                        "data_category": column.get("dataCategory", ""),
                        "summarize_by": column["summarizeBy"],
                        "lineage_tag": column["lineageTag"],
                        "is_hidden": column.get("isHidden", False),
                        "is_key": column.get("isKey", False),
                    }
                    for column in table["columns"]
                ],
                "measures": [
                    {
                        "name": measure["name"],
                        "expression": join_lines(measure["expression"]),
                        "description": measure.get("description", ""),
                        "format_string": measure["formatString"],
                        "display_folder": measure.get("displayFolder", ""),
                        "lineage_tag": measure["lineageTag"],
                    }
                    for measure in table.get("measures", [])
                ],
                "partitions": [
                    {
                        "name": partition["name"],
                        "kind": partition["source"]["type"],
                        "mode": partition["mode"],
                        "expression": join_lines(partition["source"]["expression"]),
                    }
                    for partition in table["partitions"]
                ],
                "hierarchies": [
                    {
                        "name": hierarchy["name"],
                        "levels": [(level["ordinal"], level["name"], level["column"]) for level in hierarchy["levels"]],
                    }
                    for hierarchy in table.get("hierarchies", [])
                ],
            }
            for table in model["tables"]
        ],
        "relationships": [
            {
                "name": relationship["name"],
                "ends": (
                    (relationship["fromTable"], relationship["fromColumn"], "many"),
                    (relationship["toTable"], relationship["toColumn"], "one"),
                ),
                "cross_filter": "oneDirection",
                "is_active": True,
            }
            for relationship in model["relationships"]
        ],
        "roles": [
            {
                "name": role["name"],
                "model_permission": role["modelPermission"],
                "filters": [
                    (permission["name"], permission["filterExpression"]) for permission in role["tablePermissions"]
                ],
            }
            for role in model["roles"]
        ],
        "expressions": [
            (expression["name"], join_lines(expression["expression"])) for expression in model["expressions"]
        ],
    }


def describe_model(model: dict[str, Any]) -> dict[str, Any]:
    """Describes a decoded model without row number columns and inferred measure types.

    Args:
        model: The semantic model of an inspected artifact.
    """
    column_keys = (
        "name",
        "kind",
        "data_type",
        "source_column",
        "expression",
        "format_string",
        "data_category",
        "summarize_by",
        "lineage_tag",
        "is_hidden",
        "is_key",
    )
    measure_keys = ("name", "expression", "description", "format_string", "display_folder", "lineage_tag")
    return {
        "culture": model["culture"],
        "compatibility_level": model["compatibility_level"],
        "tables": [
            {
                "name": table["name"],
                "description": table["description"],
                "is_hidden": table["is_hidden"],
                "lineage_tag": table["lineage_tag"],
                "columns": [
                    {key: column[key] for key in column_keys}
                    for column in table["columns"]
                    if column["kind"] != "rowNumber"
                ],
                "measures": [{key: measure[key] for key in measure_keys} for measure in table["measures"]],
                "partitions": [
                    {key: partition[key] for key in ("name", "kind", "mode", "expression")}
                    for partition in table["partitions"]
                ],
                "hierarchies": [
                    {
                        "name": hierarchy["name"],
                        "levels": [(level["ordinal"], level["name"], level["column"]) for level in hierarchy["levels"]],
                    }
                    for hierarchy in table["hierarchies"]
                ],
            }
            for table in model["tables"]
        ],
        "relationships": [
            {
                "name": relationship["name"],
                "ends": (
                    (relationship["from_table"], relationship["from_column"], relationship["from_cardinality"]),
                    (relationship["to_table"], relationship["to_column"], relationship["to_cardinality"]),
                ),
                "cross_filter": relationship["cross_filter"],
                "is_active": relationship["is_active"],
            }
            for relationship in model["relationships"]
        ],
        "roles": [
            {
                "name": role["name"],
                "model_permission": role["model_permission"],
                "filters": [
                    (permission["table"], permission["filter_expression"]) for permission in role["table_permissions"]
                ],
            }
            for role in model["roles"]
        ],
        "expressions": [(expression["name"], expression["expression"]) for expression in model["expressions"]],
    }


def write_converted_project(directory: Path, texts: dict[str, str]) -> Path:
    """Writes converted TMDL as a Power BI project without a report.

    Args:
        directory: The project folder.
        texts: The TMDL text of each file by path.
    """
    files = {f"Converted.SemanticModel/{path}": text.encode("utf-8") for path, text in texts.items()}
    files["Converted.SemanticModel/definition.pbism"] = b'{"version": "4.2", "settings": {}}'
    files["Converted.pbip"] = b'{"version": "1.0", "artifacts": []}'
    fixture_builders.write_files(directory, files)
    return directory / "Converted.pbip"


@pytest.mark.parametrize("kind", CONTAINER_KINDS)
def test_model_matches_its_source(kind: str, artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """Every container gives the model that its fixture was built from.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    artifact = inspect_artifact(library, artifact_paths[kind])

    assert artifact["kind"] == kind
    assert artifact["name"] == artifact_paths[kind].name
    assert artifact["diagnostics"] == []
    assert describe_model(artifact["semantic_model"]) == describe_definition()


@pytest.mark.parametrize("kind", CONTAINER_KINDS)
def test_converted_tmdl_keeps_the_model(
    kind: str, artifact_paths: dict[str, Path], library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """A project written from converted TMDL holds the same model as its source.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        library: The open library.
        tmp_path: The folder of this test.
    """
    texts = convert_to_tmdl(library, artifact_paths[kind])
    project_path = write_converted_project(tmp_path, texts)

    converted = inspect_artifact(library, project_path)
    differences = diff_artifacts(library, artifact_paths[kind], project_path)

    assert describe_model(converted["semantic_model"]) == describe_definition()
    assert {change["object_type"] for change in differences["changes"]} == {"page", "visual"}


def test_report_matches_across_formats(artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """The legacy layout and the PBIR folder give the same pages and field references.

    Args:
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    artifacts = [inspect_artifact(library, artifact_paths[kind]) for kind in CONTAINER_KINDS]
    pages = [artifact["report"]["pages"] for artifact in artifacts]
    chart, card = pages[0][0]["visuals"]
    field_keys = ("origin", "role", "kind", "table", "name")

    assert pages[0] == pages[1] == pages[2]
    assert (pages[0][0]["id"], pages[0][0]["display_name"], pages[0][0]["width"]) == ("Page1", "Overview", 1280)
    assert (chart["visual_type"], chart["title"], chart["height"]) == ("clusteredColumnChart", "Sales by region", 320.5)
    assert [tuple(field[key] for key in field_keys) for field in chart["field_refs"]] == [
        ("projection", "Category", "column", "Region", "Region Name"),
        ("projection", "Y", "measure", "Sales", "Total Sales"),
        ("sort", "", "measure", "Sales", "Total Sales"),
    ]
    assert [(field["table"], field["name"]) for field in card["field_refs"]] == [("Sales", BROKEN_MEASURE_NAME)]


@pytest.mark.parametrize("kind", ("pbix", "pbit"))
def test_mashup_matches_its_source(kind: str, artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """The binary DataMashup gives its queries, load flags and permissions.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    mashup = inspect_artifact(library, artifact_paths[kind])["mashup"]
    queries = {query["name"]: query for query in mashup["queries"]}

    assert list(queries) == ["SourceFolder", "Sales", "Staging Orders"]
    assert queries["Sales"]["expression"] == fixture_builders.SALES_QUERY.replace("\n", "\r\n")
    assert [query["is_load_enabled"] for query in mashup["queries"]] == [True, True, False]
    assert queries["Staging Orders"]["description"] == "Orders & returns"
    assert mashup["is_firewall_enabled"]
    assert not mashup["can_evaluate_future_packages"]


@pytest.mark.parametrize("compression", COMPRESSIONS)
def test_storage_matches_every_file(compression: str, library: BloodPbiLibrary) -> None:
    """The footprint of each column adds up the files that were stored for it.

    Args:
        compression: How the data model is stored.
        library: The open library.
    """
    if compression != "none":
        pytest.importorskip("xpress9")

    source = fixture_builders.build_pbix(compression)
    storage = inspect_artifact(library, source, name="Sales.pbix")["storage"]
    footprints = {
        (table["table"], column["column"]): (
            table["row_count"],
            column["distinct_count"],
            column["data_bytes"],
            column["dictionary_bytes"],
            column["hierarchy_bytes"],
        )
        for table in storage["tables"]
        for column in table["columns"]
        if column["column"] != ROW_NUMBER_COLUMN_NAME
    }

    assert storage["compression"] == compression
    assert (storage["compressed_bytes"] > 0) == (compression != "none")
    assert footprints == {
        (entry.table_name, entry.column_name): (
            entry.row_count,
            entry.distinct_count,
            entry.data_bytes,
            entry.dictionary_bytes,
            entry.hierarchy_bytes,
        )
        for entry in COLUMN_STORAGES
    }
    assert storage["total_bytes"] == sum(
        entry.data_bytes + entry.dictionary_bytes + entry.hierarchy_bytes for entry in COLUMN_STORAGES
    )


def test_audit_finds_the_planted_problems(artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """The audit reports the broken card, unused measures, unused 5 MB column and auto date table, and nothing else.

    Args:
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    report = audit_artifact(library, artifact_paths["pbix"])
    unused_bytes = 5 * 1024 * 1024
    margin_bytes = sum(
        entry.data_bytes + entry.dictionary_bytes + entry.hierarchy_bytes
        for entry in COLUMN_STORAGES
        if entry.table_name == "Sales" and entry.column_name == "Margin"
    )
    order_key_bytes = sum(
        entry.data_bytes + entry.dictionary_bytes + entry.hierarchy_bytes
        for entry in COLUMN_STORAGES
        if entry.table_name == "Sales" and entry.column_name == "Order Key"
    )
    date_table_bytes = sum(
        entry.data_bytes + entry.dictionary_bytes + entry.hierarchy_bytes
        for entry in COLUMN_STORAGES
        if entry.table_name == DATE_TABLE_NAME
    )

    assert [(finding["rule_id"], finding["object_name"], finding["wasted_bytes"]) for finding in report["findings"]] == [
        ("broken-visual-ref", f"Sales[{BROKEN_MEASURE_NAME}]", 0),
        ("unused-column", "Sales[Order Comment]", unused_bytes),
        ("unused-measure", "Sales[Margin %]", margin_bytes),
        ("unused-measure", "Sales[Order Count]", order_key_bytes),
        ("high-cardinality-column", "Sales[Order Comment]", UNUSED_COLUMN_STORAGE.dictionary_bytes),
        ("auto-date-table-bloat", DATE_TABLE_NAME, date_table_bytes),
    ]
    assert report["findings"][0]["path"] == "report/pages/Page1/visuals/v2"
    assert report["counts"]["errors"] == 1
    assert report["counts"]["unused_measures"] == 2
    assert report["reclaimable_bytes"] == unused_bytes + date_table_bytes


def test_formats_agree_on_every_change(artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """The three formats of one model have no differences, and only the .pbix file adds stored bytes.

    Args:
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    template_to_report = diff_artifacts(library, artifact_paths["pbit"], artifact_paths["pbix"])
    template_to_project = diff_artifacts(library, artifact_paths["pbit"], artifact_paths["pbip"])
    report_to_project = diff_artifacts(library, artifact_paths["pbix"], artifact_paths["pbip"])

    assert template_to_report["changes"] == []
    assert template_to_project["changes"] == []
    assert report_to_project["changes"] == []
    assert template_to_report["storage"]["delta_bytes"] > 0
    assert template_to_project["storage"]["delta_bytes"] == 0


@pytest.mark.parametrize("kind", CONTAINER_KINDS)
def test_program_matches_the_library(
    kind: str, artifact_paths: dict[str, Path], command_line_path: Path, library: BloodPbiLibrary
) -> None:
    """The inspect, audit and expressions commands print what the C ABI returns.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
    """
    path = artifact_paths[kind]
    extracted = run_program(command_line_path, "expressions", path)
    inspected = read_program_json(command_line_path, "inspect", path)
    expected = inspect_artifact(library, path)

    for part in ("kind", "name", "semantic_model", "report", "mashup", "storage", "diagnostics"):
        assert inspected[part] == expected[part]
    assert read_program_json(command_line_path, "audit", path) == audit_artifact(library, path)
    assert extracted.returncode == 0
    assert read_json_lines(extracted.stdout) == extract_expressions(library, path)


def test_program_loads_a_project_folder(artifact_paths: dict[str, Path], command_line_path: Path) -> None:
    """The folder around a .pbip file gives the same model as the file.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
    """
    project_path = artifact_paths["pbip"]
    from_folder = read_program_json(command_line_path, "inspect", project_path.parent)
    from_file = read_program_json(command_line_path, "inspect", project_path)

    assert from_folder["semantic_model"] == from_file["semantic_model"]
    assert from_folder["report"] == from_file["report"]


def test_program_fails_on_an_audit_error(artifact_paths: dict[str, Path], command_line_path: Path) -> None:
    """The --fail-on-error option changes the exit status only when a finding is an error.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
    """
    broken = run_program(command_line_path, "audit", "--fail-on-error", artifact_paths["pbit"])
    tolerated = run_program(command_line_path, "audit", artifact_paths["pbit"])
    healthy = run_program(command_line_path, "audit", "--fail-on-error", artifact_paths["healthy"])

    assert broken.returncode == 1
    assert broken.stdout == tolerated.stdout
    assert tolerated.returncode == 0
    assert healthy.returncode == 0
    assert json.loads(healthy.stdout)["counts"]["errors"] == 0


def test_program_prints_findings_as_lines(artifact_paths: dict[str, Path], command_line_path: Path) -> None:
    """The --jsonl option prints the findings of the JSON report.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
    """
    report = read_program_json(command_line_path, "audit", artifact_paths["pbix"])
    result = run_program(command_line_path, "audit", "--jsonl", artifact_paths["pbix"])
    expected = [{"artifact_name": report["artifact_name"], **finding} for finding in report["findings"]]

    assert result.returncode == 0
    assert read_json_lines(result.stdout) == expected


def test_program_extracts_every_expression(artifact_paths: dict[str, Path], command_line_path: Path) -> None:
    """The expressions output holds each M and DAX text of the fixture once, with its own identifier.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
    """
    result = run_program(command_line_path, "expressions", artifact_paths["pbit"])
    expressions = read_json_lines(result.stdout)

    assert sorted(
        (entry["source_lang"], entry["mode"], entry["kind"], entry["table"], entry["name"]) for entry in expressions
    ) == [
        ("dax", "expr", "calculatedColumn", DATE_TABLE_NAME, "Year"),
        ("dax", "expr", "calculatedColumn", "Sales", "Margin"),
        ("dax", "expr", "calculatedTable", DATE_TABLE_NAME, DATE_TABLE_NAME),
        ("dax", "expr", "measure", "Sales", "Margin %"),
        ("dax", "expr", "measure", "Sales", "Order Count"),
        ("dax", "expr", "measure", "Sales", "Total Sales"),
        ("dax", "expr", "rlsFilter", "Region", "Core Europe"),
        ("m_query", "expr", "mashupQuery", "", "SourceFolder"),
        ("m_query", "expr", "sharedExpression", "", "SourceFolder"),
        ("m_query", "stmt", "mashupQuery", "", "Sales"),
        ("m_query", "stmt", "mashupQuery", "", "Staging Orders"),
        ("m_query", "stmt", "partition", "Region", "Region"),
        ("m_query", "stmt", "partition", "Sales", "Sales"),
    ]
    assert len({entry["id"] for entry in expressions}) == len(expressions)
    assert all(entry["text"] == entry["expression"] for entry in expressions)


@pytest.mark.parametrize("file_format", ("parquet", "ipc"))
def test_program_exports_the_catalog(
    file_format: str,
    artifact_paths: dict[str, Path],
    command_line_path: Path,
    library: BloodPbiLibrary,
    tmp_path: Path,
) -> None:
    """The export-catalog command writes the thirteen tables that the C ABI returns.

    Args:
        file_format: The format of the files.
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    source = artifact_paths["pbix"]
    result = run_program(command_line_path, "export-catalog", "--out-dir", tmp_path, "--format", file_format, source)

    assert result.returncode == 0, result.stderr
    assert {path.name for path in tmp_path.iterdir()} == {f"{name}.{file_format}" for name in CATALOG_TABLE_NAMES}
    for table_name in CATALOG_TABLE_NAMES:
        exported_bytes = (tmp_path / f"{table_name}.{file_format}").read_bytes()
        assert exported_bytes == export_catalog_table(library, source, table_name, file_format)


def test_program_converts_to_tmdl(
    artifact_paths: dict[str, Path], command_line_path: Path, library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """The convert-tmdl command writes the files that the C ABI returns.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    result = run_program(command_line_path, "convert-tmdl", "--out-dir", tmp_path, artifact_paths["pbix"])
    written = {
        path.relative_to(tmp_path).as_posix(): path.read_bytes().decode("utf-8")
        for path in tmp_path.rglob("*")
        if path.is_file()
    }

    assert result.returncode == 0, result.stderr
    assert written == convert_to_tmdl(library, artifact_paths["pbix"])


def test_program_compares_two_artifacts(
    artifact_paths: dict[str, Path], command_line_path: Path, library: BloodPbiLibrary
) -> None:
    """The diff command reports the one visual that changed.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
    """
    before_path = artifact_paths["pbit"]
    after_path = artifact_paths["healthy"]
    differences = read_program_json(command_line_path, "diff", before_path, after_path)

    assert differences == diff_artifacts(library, before_path, after_path)
    assert differences["changes"] == [
        {
            "kind": "modified",
            "object_type": "visual",
            "object_name": "v2",
            "path": "report/pages/Page1/visuals/v2",
            "changed_properties": ["field_refs"],
        }
    ]


def test_program_refuses_a_damaged_file(command_line_path: Path, tmp_path: Path) -> None:
    """A truncated .pbix file gives an error message and no output.

    Args:
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    damaged_path = tmp_path / "Damaged.pbix"
    damaged_path.write_bytes(fixture_builders.build_pbix()[:100_000])
    result = run_program(command_line_path, "inspect", damaged_path)

    assert result.returncode == 2
    assert result.stdout == b""
    assert result.stderr


@pytest.mark.parametrize("kind", CONTAINER_KINDS)
def test_catalog_reads_alike_in_both_formats(
    kind: str, artifact_paths: dict[str, Path], library: BloodPbiLibrary
) -> None:
    """Arrow finds the rows in the IPC streams that DuckDB finds in the Parquet files, without NULLs.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    streams = export_catalog(library, artifact_paths[kind], "ipc")
    files = export_catalog(library, artifact_paths[kind], "parquet")

    assert tuple(streams) == tuple(files) == CATALOG_TABLE_NAMES
    for table_name, stream in streams.items():
        table = read_ipc(stream)
        assert_same_rows(files[table_name], table)
        assert not any(field.nullable for field in table.schema)
        assert stream == export_catalog_table(library, artifact_paths[kind], table_name, "ipc")
        assert files[table_name] == export_catalog_table(library, artifact_paths[kind], table_name, "parquet")


def test_catalog_holds_the_fixture(artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """The catalog tables of the .pbix file hold the rows that the fixture stored.

    Args:
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    tables = {
        table_name: read_ipc(stream).to_pylist()
        for table_name, stream in export_catalog(library, artifact_paths["pbix"], "ipc").items()
    }

    assert all(tables.values())
    assert [(row["table_name"], row["column_name"]) for row in tables["columns"] if row["kind"] != "rowNumber"] == [
        (table["name"], column["name"])
        for table in fixture_builders.build_database_definition()["model"]["tables"]
        for column in table["columns"]
    ]
    assert [
        (row["distinct_count"], row["total_bytes"])
        for row in tables["storage_footprints"]
        if row["column_name"] == "Order Comment"
    ] == [(UNUSED_COLUMN_STORAGE.distinct_count, 5 * 1024 * 1024)]
    assert [(row["visual_id"], row["height"], row["z"]) for row in tables["visuals"]] == [
        ("v1", 320.5, 0.0),
        ("v2", 120.0, 1.0),
    ]


def test_duckdb_queries_exported_files(
    artifact_paths: dict[str, Path], command_line_path: Path, tmp_path: Path
) -> None:
    """DuckDB joins the findings and footprints that the program exported.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    result = run_program(command_line_path, "export-catalog", "--out-dir", tmp_path, artifact_paths["pbix"])
    assert result.returncode == 0, result.stderr

    query = """
        SELECT finding.object_name, footprint.total_bytes, footprint.row_count
        FROM read_parquet($findings) AS finding
        JOIN read_parquet($footprints) AS footprint
            ON finding.object_name = footprint.table_name || '[' || footprint.column_name || ']'
        WHERE finding.rule_id = 'unused-column' AND finding.wasted_bytes = footprint.total_bytes
    """
    parameters = {
        "findings": str(tmp_path / "audit_findings.parquet"),
        "footprints": str(tmp_path / "storage_footprints.parquet"),
    }
    with duckdb.connect() as connection:
        rows = connection.execute(query, parameters).fetchall()
    assert rows == [("Sales[Order Comment]", 5 * 1024 * 1024, UNUSED_COLUMN_STORAGE.row_count)]


@pytest.mark.parametrize("access", [mmap.ACCESS_COPY, mmap.ACCESS_READ], ids=["copy-on-write", "read-only"])
def test_library_reads_borrowed_memory(access: int, artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """A mapped file, a bytearray and memoryviews decode like bytes and stay unchanged.

    Args:
        access: The access mode of the mapping.
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    path = artifact_paths["pbix"]
    content = path.read_bytes()
    expected = library.inspect_bytes(path.name, "", content)

    with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=access) as mapping:
        assert library.inspect_bytes(path.name, "", mapping) == expected
        with memoryview(mapping) as view:
            assert library.inspect_bytes(path.name, "", view) == expected
        assert mapping[:] == content

    source = bytearray(content)
    assert library.inspect_bytes(path.name, "", source) == expected
    assert library.inspect_bytes(path.name, "", memoryview(source)) == expected
    assert library.inspect_bytes(path.name, "", memoryview(b"head" + content)[4:]) == expected
    assert source == content


@pytest.mark.parametrize("file_format", ["parquet", "ipc"])
@pytest.mark.parametrize("kind", CONTAINER_KINDS)
def test_exported_catalog_matches_the_program(
    kind: str,
    file_format: str,
    artifact_paths: dict[str, Path],
    command_line_path: Path,
    library: BloodPbiLibrary,
    tmp_path: Path,
) -> None:
    """One library call gives the thirteen files that the export-catalog command writes.

    Args:
        kind: The container format.
        file_format: The format of the files.
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    source = artifact_paths[kind]
    result = run_program(command_line_path, "export-catalog", "--out-dir", tmp_path, "--format", file_format, source)
    contents = export_catalog(library, source, file_format)

    assert result.returncode == 0, result.stderr
    assert read_folder(tmp_path) == {f"{name}.{file_format}": content for name, content in contents.items()}


@pytest.mark.parametrize("kind", CONTAINER_KINDS)
def test_written_tmdl_is_not_overwritten(
    kind: str, artifact_paths: dict[str, Path], command_line_path: Path, library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """The convert-tmdl command writes the texts of the C ABI once and refuses to write them twice.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    arguments = ("convert-tmdl", "--out-dir", tmp_path, artifact_paths[kind])
    first_result = run_program(command_line_path, *arguments)
    written_files = read_folder(tmp_path)
    second_result = run_program(command_line_path, *arguments)

    assert first_result.returncode == 0, first_result.stderr
    assert {path: content.decode("utf-8") for path, content in written_files.items()} == convert_to_tmdl(
        library, artifact_paths[kind]
    )
    assert second_result.returncode == 2
    assert b"already exists" in second_result.stderr
    assert read_folder(tmp_path) == written_files


def test_library_reports_typed_errors(artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """Each kind of refused input gives its own return code.

    Args:
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    with pytest.raises(BloodPbiError) as unknown_kind:
        inspect_artifact(library, b"{}", kind_hint="spreadsheet")
    with pytest.raises(BloodPbiError) as damaged_input:
        inspect_artifact(library, b"not a Power BI file")
    with pytest.raises(BloodPbiError) as unknown_table:
        export_catalog_table(library, artifact_paths["pbit"], "calendars")
    with pytest.raises(BloodPbiError) as unknown_format:
        export_catalog(library, artifact_paths["pbix"], "csv")
    with pytest.raises(BloodPbiError) as missing_model:
        convert_to_tmdl(library, fixture_builders.build_data_mashup(), kind_hint="dataMashup")

    errors = (unknown_kind, damaged_input, unknown_table, unknown_format, missing_model)
    assert [error.value.return_code for error in errors] == [-1, -2, -3, -1, -5]


def test_library_grows_a_small_buffer(artifact_paths: dict[str, Path], library: BloodPbiLibrary) -> None:
    """A one-byte first buffer gives the same output as a large one.

    Args:
        artifact_paths: The artifact of each format.
        library: The open library.
    """
    source = artifact_paths["pbix"]
    with BloodPbiLibrary(library.library_path, initial_buffer_bytes=1) as small_library:
        small_output = export_catalog_table(small_library, source, "expressions")

    assert small_output == export_catalog_table(library, source, "expressions")


def read_variable_integer(content: bytes, position: int) -> tuple[int, int]:
    """Reads an unsigned LEB128 integer and gives the position after it.

    Args:
        content: The bytes to read from.
        position: The position of the first byte.
    """
    value = 0
    shift = 0
    while True:
        byte = content[position]
        position += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, position


def read_webassembly_sections(module: bytes) -> list[tuple[int, bytes]]:
    """Splits a WebAssembly binary into its sections.

    Args:
        module: The bytes of the module.
    """
    sections = []
    position = len(WEBASSEMBLY_MAGIC)
    while position < len(module):
        section_identifier = module[position]
        section_size, position = read_variable_integer(module, position + 1)
        assert position + section_size <= len(module)
        sections.append((section_identifier, module[position : position + section_size]))
        position += section_size
    return sections


def read_function_exports(section: bytes) -> set[str]:
    """Lists the functions of a WebAssembly export section.

    Args:
        section: The content of the section.
    """
    names = set()
    export_count, position = read_variable_integer(section, 0)
    for _ in range(export_count):
        name_size, position = read_variable_integer(section, position)
        name = section[position : position + name_size].decode("utf-8")
        export_kind = section[position + name_size]
        _, position = read_variable_integer(section, position + name_size + 1)
        if export_kind == FUNCTION_EXPORT:
            names.add(name)

    assert position == len(section)
    return names


def test_webassembly_module_is_freestanding(webassembly_path: Path) -> None:
    """The module is well formed, imports nothing and exports the whole C ABI.

    Args:
        webassembly_path: The WebAssembly module.
    """
    module = webassembly_path.read_bytes()
    assert module.startswith(WEBASSEMBLY_MAGIC)

    sections = [section for section in read_webassembly_sections(module) if section[0] != 0]
    section_places = [WEBASSEMBLY_SECTION_ORDER.index(identifier) for identifier, _ in sections]
    sections_by_identifier = dict(sections)

    assert section_places == sorted(set(section_places))
    assert read_variable_integer(sections_by_identifier.get(IMPORT_SECTION, b"\0"), 0)[0] == 0
    assert ABI_SYMBOLS <= read_function_exports(sections_by_identifier[EXPORT_SECTION])


@pytest.mark.parametrize("kind", ("pbix", "pbit"))
def test_webassembly_matches_the_library(
    kind: str, artifact_paths: dict[str, Path], library: BloodPbiLibrary, webassembly_path: Path
) -> None:
    """The module runs without imports and decodes a file to the same JSON as the shared library.

    Args:
        kind: The container format.
        artifact_paths: The artifact of each format.
        library: The open library.
        webassembly_path: The WebAssembly module.
    """
    path = artifact_paths[kind]
    result = run_webassembly_host(webassembly_path, path)

    assert result.returncode == 0, result.stderr
    assert result.stdout == library.inspect_bytes(path.name, "", path.read_bytes())


def test_webassembly_host_writes_large_output(library: BloodPbiLibrary, webassembly_path: Path, tmp_path: Path) -> None:
    """The host writes every byte of a JSON document that is larger than a pipe buffer.

    Args:
        library: The open library.
        webassembly_path: The WebAssembly module.
        tmp_path: The folder of this test.
    """
    measure_names = [f"Large Measure {index}" for index in range(LARGE_MEASURE_COUNT)]
    definition = fixture_builders.build_database_definition()
    definition["model"]["tables"][0]["measures"] = [
        {"name": name, "expression": f"SUM ( Sales[Net Amount] ) + {index}"} for index, name in enumerate(measure_names)
    ]
    path = tmp_path / "model.bim"
    path.write_text(fixture_builders.encode_json(definition), encoding="utf-8")

    expected = library.inspect_bytes(path.name, "", path.read_bytes())
    result = run_webassembly_host(webassembly_path, path)

    assert len(expected) > LARGE_OUTPUT_BYTES
    assert result.returncode == 0, result.stderr
    assert len(result.stdout) == len(expected)
    assert result.stdout == expected

    sales_table = json.loads(result.stdout)["semantic_model"]["tables"][0]
    assert [measure["name"] for measure in sales_table["measures"]] == measure_names


def test_dataflow_model_json_matches_across_cli_library_webassembly_and_tmdl(
    artifact_paths: dict[str, Path],
    command_line_path: Path,
    library: BloodPbiLibrary,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """Gen1 model.json decodes identically across CLI, C ABI, WebAssembly, catalog export and TMDL round-trip.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
        webassembly_path: The WebAssembly module.
        tmp_path: The folder of this test.
    """
    source = artifact_paths["dataflow"]
    raw_bytes = source.read_bytes()
    inspected = read_program_json(command_line_path, "inspect", source)

    assert inspected["kind"] == "dataflow"
    assert inspected == inspect_artifact(library, source)
    assert inspected == inspect_artifact(library, raw_bytes, name="model.json", kind_hint="PBI_DATAFLOW")
    wasm_result = run_webassembly_host(webassembly_path, source)
    assert wasm_result.returncode == 0, wasm_result.stderr
    assert json.loads(wasm_result.stdout) == inspected

    tables = inspected["semantic_model"]["tables"]
    assert [(table["name"], len(table["columns"]), len(table["partitions"])) for table in tables] == [
        ("Sales", 5, 1),
        ("Region", 3, 1),
    ]
    assert tables[0]["columns"][1]["data_type"] == "dateTime"
    assert tables[1]["partitions"][0]["kind"] == "entity"
    assert inspected["semantic_model"]["relationships"][0]["from_table"] == "Sales"
    assert inspected["mashup"]["is_firewall_enabled"] is True
    assert [
        (query["name"], query["query_group"], query["is_load_enabled"]) for query in inspected["mashup"]["queries"]
    ] == [
        ("SourceFolder", "", False),
        ("Staging Orders", "Transform", False),
        ("Sales", "Transform\\Facts", True),
    ]

    expressions_result = run_program(command_line_path, "expressions", source)
    assert expressions_result.returncode == 0, expressions_result.stderr
    expressions = read_json_lines(expressions_result.stdout)
    assert expressions == extract_expressions(library, source)
    assert [(entry["source_lang"], entry["mode"], entry["kind"], entry["name"]) for entry in expressions] == [
        ("m_query", "expr", "mashupQuery", "SourceFolder"),
        ("m_query", "stmt", "mashupQuery", "Staging Orders"),
        ("m_query", "stmt", "mashupQuery", "Sales"),
    ]

    catalog_dir = tmp_path / "catalog"
    catalog_result = run_program(
        command_line_path, "export-catalog", "--out-dir", catalog_dir, "--format", "parquet", source
    )
    assert catalog_result.returncode == 0, catalog_result.stderr
    library_catalog = export_catalog(library, source, "parquet")
    assert read_folder(catalog_dir) == {f"{name}.parquet": content for name, content in library_catalog.items()}

    with duckdb.connect() as connection:
        mashup_rows = connection.execute(
            "SELECT query_name, query_group, is_load_enabled FROM read_parquet(?) ORDER BY query_name",
            [str(catalog_dir / "mashup_queries.parquet")],
        ).fetchall()
        assert mashup_rows == [
            ("Sales", "Transform\\Facts", True),
            ("SourceFolder", "", False),
            ("Staging Orders", "Transform", False),
        ]

    tmdl_dir = tmp_path / "tmdl"
    tmdl_result = run_program(command_line_path, "convert-tmdl", "--out-dir", tmdl_dir, source)
    assert tmdl_result.returncode == 0, tmdl_result.stderr
    assert {path: content.decode("utf-8") for path, content in read_folder(tmdl_dir).items()} == convert_to_tmdl(
        library, source
    )
    diff_report = read_program_json(command_line_path, "diff", source, tmdl_dir)
    assert diff_report["changes"] == []
    assert diff_report == diff_artifacts(library, source, tmdl_dir)


def test_dataflow_gen2_folder_and_standalone_pq_extract_queries(
    artifact_paths: dict[str, Path],
    command_line_path: Path,
    library: BloodPbiLibrary,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """Fabric Dataflow Gen2 folders and standalone .pq files decode queries across CLI, C ABI and WebAssembly.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
        webassembly_path: The WebAssembly module.
        tmp_path: The folder of this test.
    """
    gen2_folder = artifact_paths["dataflow_gen2"]
    cli_inspected = read_program_json(command_line_path, "inspect", gen2_folder)
    cabi_inspected = inspect_artifact(library, gen2_folder)

    assert cli_inspected["kind"] == "dataflow"
    assert cli_inspected["semantic_model"] is None
    assert cli_inspected["mashup"] == cabi_inspected["mashup"]
    assert cli_inspected["mashup"]["is_firewall_enabled"] is False
    assert [
        (query["name"], query["query_group"], query["is_load_enabled"])
        for query in cli_inspected["mashup"]["queries"]
    ] == [
        ("SourceFolder", "", False),
        ("Staging Orders", "Curated", False),
        ("Sales", "Curated", True),
    ]

    refused_tmdl = run_program(command_line_path, "convert-tmdl", "--out-dir", tmp_path / "no-model", gen2_folder)
    assert refused_tmdl.returncode == 2
    assert b"holds no semantic model" in refused_tmdl.stderr

    standalone_pq = gen2_folder / "mashup.pq"
    pq_inspected = read_program_json(command_line_path, "inspect", standalone_pq)
    wasm_result = run_webassembly_host(webassembly_path, standalone_pq)
    assert wasm_result.returncode == 0, wasm_result.stderr
    assert json.loads(wasm_result.stdout) == pq_inspected
    assert [query["name"] for query in pq_inspected["mashup"]["queries"]] == [
        "SourceFolder",
        "Staging Orders",
        "Sales",
    ]


def test_report_extensions_visual_calculations_and_z_order_end_to_end(
    command_line_path: Path, library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """PBIR and legacy reports expose visual z coordinates, extension measures and visual calculations.

    Args:
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    extension_payload = {
        "name": "extension",
        "entities": [
            {
                "name": "Sales",
                "measures": [
                    {
                        "name": "Total Sales",
                        "expression": "0",
                        "dataType": "Double",
                    },
                    {
                        "name": "Report Net Margin",
                        "expression": "SUM(Sales[Net Amount]) * 0.25",
                        "formatString": "#,0.00",
                        "dataType": "Decimal",
                    },
                ],
            }
        ],
    }

    pbip_files = dict(fixture_builders.build_pbip_files(has_broken_visual=False))
    pbip_files["Sales.Report/definition/reportExtensions.json"] = json.dumps(extension_payload).encode("utf-8")
    pbip_card = {
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/visualContainer/2.1.0/schema.json",
        "name": "v2",
        "position": {"x": 640, "y": 40, "z": 2500, "width": 200, "height": 120, "tabOrder": 1},
        "visual": {
            "visualType": "tableEx",
            "query": {
                "queryState": {
                    "Values": {
                        "projections": [
                            {
                                "field": {
                                    "Measure": {
                                        "Expression": {"SourceRef": {"Entity": "Sales"}},
                                        "Property": "Report Net Margin",
                                    }
                                },
                                "queryRef": "Sales.Report Net Margin",
                            },
                            {
                                "field": {
                                    "NativeVisualCalculation": {
                                        "Language": "dax",
                                        "Expression": "RUNNINGSUM([Report Net Margin])",
                                        "Name": "Running Margin",
                                    }
                                },
                                "queryRef": "Sales.Running Margin",
                            },
                        ]
                    }
                }
            },
        },
    }
    pbip_files["Sales.Report/definition/pages/Page1/visuals/v2/visual.json"] = json.dumps(pbip_card).encode("utf-8")

    pbip_dir = tmp_path / "pbip"
    for relative_path, content in pbip_files.items():
        target = pbip_dir / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    pbip_path = pbip_dir / "Sales.pbip"

    legacy_layout = fixture_builders.build_layout(has_broken_visual=False)
    legacy_config = json.loads(legacy_layout["config"])
    legacy_config["modelExtensions"] = [extension_payload]
    legacy_layout["config"] = fixture_builders.encode_json(legacy_config)
    legacy_card_container = legacy_layout["sections"][0]["visualContainers"][1]
    legacy_card_container["z"] = 2500
    legacy_card_config = json.loads(legacy_card_container["config"])
    legacy_card_config["layouts"][0]["position"]["z"] = 2500
    legacy_card_config["singleVisual"]["projections"] = {
        "Values": [
            {"queryRef": "Sales.Report Net Margin"},
            {"queryRef": "Sales.Running Margin"},
        ]
    }
    legacy_card_config["singleVisual"]["prototypeQuery"] = {
        "Version": 2,
        "From": [{"Name": "s", "Entity": "Sales", "Type": 0}],
        "Select": [
            {
                "Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Report Net Margin"},
                "Name": "Sales.Report Net Margin",
            },
            {
                "NativeVisualCalculation": {
                    "Language": "dax",
                    "Expression": "RUNNINGSUM([Report Net Margin])",
                    "Name": "Running Margin",
                },
                "Name": "Sales.Running Margin",
            },
        ],
    }
    legacy_card_container["config"] = fixture_builders.encode_json(legacy_card_config)
    legacy_parts = fixture_builders.build_package_parts(has_broken_visual=False) | {
        "Report/Layout": fixture_builders.encode_json(legacy_layout).encode("utf-16-le"),
        "DataModelSchema": json.dumps(fixture_builders.build_database_definition()).encode("utf-16-le"),
    }
    pbit_path = tmp_path / "Sales.pbit"
    pbit_path.write_bytes(fixture_builders.build_archive(legacy_parts))

    for source_path in (pbip_path, pbit_path):
        inspected = read_program_json(command_line_path, "inspect", source_path)
        expected = inspect_artifact(library, source_path)
        for part in ("kind", "name", "semantic_model", "report", "mashup", "storage", "diagnostics"):
            assert inspected[part] == expected[part]

        visuals = inspected["report"]["pages"][0]["visuals"]
        assert [(visual["id"], visual["z"]) for visual in visuals] == [("v1", 0.0), ("v2", 2500.0)]
        assert visuals[1]["calculations"] == [
            {"name": "Running Margin", "expression": "RUNNINGSUM([Report Net Margin])"}
        ]
        assert [(item["table"], item["name"]) for item in inspected["report"]["extension_measures"]] == [
            ("Sales", "Total Sales"),
            ("Sales", "Report Net Margin"),
        ]

        audit = read_program_json(command_line_path, "audit", source_path)
        assert [finding for finding in audit["findings"] if finding["rule_id"] == "broken-visual-ref"] == []

        expressions = extract_expressions(library, source_path)
        extension_rows = [row for row in expressions if row["name"] == "Report Net Margin"]
        calculation_rows = [row for row in expressions if row["kind"] == "visualCalculation"]
        assert len(extension_rows) == 1
        assert extension_rows[0]["path"] == "report/extensions/tables/Sales/measures/Report Net Margin"
        assert calculation_rows == [
            {
                "id": calculation_rows[0]["id"],
                "source_lang": "dax",
                "mode": "expr",
                "is_mode_decided": True,
                "kind": "visualCalculation",
                "table": "",
                "name": "Running Margin",
                "path": "report/pages/Page1/visuals/v2/calculations/Running Margin",
                "expression": "RUNNINGSUM([Report Net Margin])",
                "text": "RUNNINGSUM([Report Net Margin])",
            }
        ]

        catalog_streams = export_catalog(library, source_path, "ipc")
        visual_rows = read_ipc(catalog_streams["visuals"]).to_pylist()
        measure_rows = read_ipc(catalog_streams["measures"]).to_pylist()
        assert [(row["visual_id"], row["z"]) for row in visual_rows] == [("v1", 0.0), ("v2", 2500.0)]
        assert [row["measure_name"] for row in measure_rows].count("Total Sales") == 1
        assert "Report Net Margin" in [row["measure_name"] for row in measure_rows]


def test_vpax_archive_supports_inspect_audit_expressions_catalog_tmdl_and_diff(
    command_line_path: Path,
    library: BloodPbiLibrary,
    tmp_path: Path,
) -> None:
    """A .vpax archive decodes storage footprints, audit findings, expressions, catalog, TMDL and diff.

    Args:
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    dax_model = {
        "ModelName": "FinanceVpax",
        "Culture": "en-US",
        "CompatibilityLevel": 1600,
        "Tables": [
            {
                "TableName": "Sales",
                "RowsCount": 250_000,
                "RelationshipsSize": 4_096,
                "UserHierarchiesSize": 0,
                "Partitions": [
                    {
                        "PartitionName": "Sales",
                        "Mode": "Import",
                        "QueryDefinition": "let Source = 1 in Source",
                    }
                ],
                "Columns": [
                    {
                        "ColumnName": "Sales[Amount]",
                        "DataType": "Decimal",
                        "ColumnType": "Data",
                        "Encoding": "Value",
                        "ColumnCardinality": 5_000,
                        "DataSize": 500_000,
                        "DictionarySize": 0,
                        "HierarchiesSize": 10_000,
                    },
                    {
                        "ColumnName": "Sales[UnusedNote]",
                        "DataType": "String",
                        "ColumnType": "Data",
                        "Encoding": "Hash",
                        "ColumnCardinality": 200_000,
                        "DataSize": 1_000_000,
                        "DictionarySize": 4_000_000,
                        "HierarchiesSize": 500_000,
                    },
                ],
                "Measures": [
                    {
                        "MeasureName": "Total Sales",
                        "MeasureExpression": "SUM(Sales[Amount])",
                        "DataType": "Decimal",
                    }
                ],
            },
            {
                "TableName": "LocalDateTable_1234",
                "RowsCount": 365,
                "TableExpression": "CALENDARAUTO()",
                "Columns": [
                    {
                        "ColumnName": "Date",
                        "DataType": "DateTime",
                        "ColumnType": "CalculatedTableColumn",
                        "Encoding": "Value",
                        "ColumnCardinality": 365,
                        "DataSize": 16_384,
                        "DictionarySize": 0,
                        "HierarchiesSize": 4_096,
                    }
                ],
            },
        ],
        "Roles": [
            {
                "RoleName": "Reader",
                "ModelPermission": "read",
                "TablePermissions": [
                    {
                        "TableName": "Sales",
                        "FilterExpression": "[Amount] > 0",
                    }
                ],
            }
        ],
    }

    vpax_path = tmp_path / "Finance.vpax"
    with zipfile.ZipFile(vpax_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("DaxModel.json", json.dumps(dax_model))

    inspected = read_program_json(command_line_path, "inspect", vpax_path)
    assert inspected == inspect_artifact(library, vpax_path)
    assert inspected["kind"] == "vpax"
    assert inspected["storage"]["compression"] == "vpax"
    assert inspected["storage"]["total_bytes"] == 6_034_576

    audit_report = read_program_json(command_line_path, "audit", vpax_path)
    assert audit_report == audit_artifact(library, vpax_path)
    findings = {finding["rule_id"]: finding for finding in audit_report["findings"]}
    assert findings["unused-column"]["object_name"] == "Sales[UnusedNote]"
    assert findings["unused-column"]["wasted_bytes"] == 5_500_000
    assert findings["high-cardinality-column"]["object_name"] == "Sales[UnusedNote]"
    assert findings["high-cardinality-column"]["wasted_bytes"] == 4_000_000
    assert findings["auto-date-table-bloat"]["object_name"] == "LocalDateTable_1234"
    assert findings["auto-date-table-bloat"]["wasted_bytes"] == 20_480

    expr_result = run_program(command_line_path, "expressions", vpax_path)
    assert expr_result.returncode == 0, expr_result.stderr
    expressions = read_json_lines(expr_result.stdout)
    assert expressions == extract_expressions(library, vpax_path)
    assert sorted((entry["source_lang"], entry["kind"], entry["name"]) for entry in expressions) == [
        ("dax", "calculatedTable", "LocalDateTable_1234"),
        ("dax", "measure", "Total Sales"),
        ("dax", "rlsFilter", "Reader"),
        ("m_query", "partition", "Sales"),
    ]

    catalog_dir = tmp_path / "catalog"
    catalog_result = run_program(
        command_line_path, "export-catalog", "--out-dir", catalog_dir, "--format", "parquet", vpax_path
    )
    assert catalog_result.returncode == 0, catalog_result.stderr
    with duckdb.connect() as connection:
        footprints = connection.execute(
            "SELECT table_name, column_name, total_bytes FROM read_parquet(?) ORDER BY table_name, column_name",
            [str(catalog_dir / "storage_footprints.parquet")],
        ).fetchall()
    assert footprints == [
        ("LocalDateTable_1234", "", 0),
        ("LocalDateTable_1234", "Date", 20_480),
        ("Sales", "", 4_096),
        ("Sales", "Amount", 510_000),
        ("Sales", "UnusedNote", 5_500_000),
    ]

    tmdl_dir = tmp_path / "tmdl"
    tmdl_result = run_program(command_line_path, "convert-tmdl", "--out-dir", tmdl_dir, vpax_path)
    assert tmdl_result.returncode == 0, tmdl_result.stderr
    diff_report = read_program_json(command_line_path, "diff", vpax_path, tmdl_dir)
    assert diff_report["changes"] == []
    assert diff_report["storage"]["before_bytes"] == 6_034_576
    assert diff_report["storage"]["after_bytes"] == 0


def test_ols_column_permissions_round_trip_through_tmdl_and_diff(
    command_line_path: Path,
    library: BloodPbiLibrary,
    tmp_path: Path,
) -> None:
    """Object-level security columnPermissions survive TMSL -> TMDL -> inspect and diff cleanly.

    Args:
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    bim_definition = {
        "name": "Secured",
        "compatibilityLevel": 1600,
        "model": {
            "culture": "en-US",
            "tables": [
                {
                    "name": "Sales",
                    "columns": [
                        {"name": "Region", "dataType": "string"},
                        {"name": "Margin", "dataType": "decimal"},
                    ],
                },
                {
                    "name": "Cost",
                    "columns": [
                        {"name": "UnitCost", "dataType": "decimal"},
                    ],
                },
            ],
            "roles": [
                {
                    "name": "Restricted",
                    "modelPermission": "read",
                    "tablePermissions": [
                        {
                            "name": "Sales",
                            "filterExpression": '[Region] = "North"',
                            "columnPermissions": [
                                {"name": "Margin", "metadataPermission": "none"},
                            ],
                        },
                        {
                            "name": "Cost",
                            "columnPermissions": [
                                {"name": "UnitCost", "metadataPermission": "none"},
                            ],
                        },
                    ],
                }
            ],
        },
    }
    bim_path = tmp_path / "model.bim"
    bim_path.write_text(json.dumps(bim_definition), encoding="utf-8")

    inspected = read_program_json(command_line_path, "inspect", bim_path)
    role = inspected["semantic_model"]["roles"][0]
    assert role["table_permissions"] == [
        {"table": "Sales", "filter_expression": '[Region] = "North"', "metadata_permission": ""}
    ]
    assert role["column_permissions"] == [
        {"table": "Sales", "column": "Margin", "metadata_permission": "none"},
        {"table": "Cost", "column": "UnitCost", "metadata_permission": "none"},
    ]

    tmdl_dir = tmp_path / "tmdl"
    tmdl_result = run_program(command_line_path, "convert-tmdl", "--out-dir", tmdl_dir, bim_path)
    assert tmdl_result.returncode == 0, tmdl_result.stderr
    role_tmdl = (tmdl_dir / "definition" / "roles" / "Restricted.tmdl").read_text(encoding="utf-8")
    assert "\t\tcolumnPermission Margin = none\n" in role_tmdl
    assert "\ttablePermission Cost\n\t\tcolumnPermission UnitCost = none\n" in role_tmdl

    round_tripped = read_program_json(command_line_path, "inspect", tmdl_dir)
    assert round_tripped["semantic_model"]["roles"] == inspected["semantic_model"]["roles"]
    diff_report = read_program_json(command_line_path, "diff", bim_path, tmdl_dir)
    assert diff_report["changes"] == []
    assert diff_report == diff_artifacts(library, bim_path, tmdl_dir)


def test_encrypted_ole2_pbix_is_reported_clearly(
    command_line_path: Path,
    library: BloodPbiLibrary,
    tmp_path: Path,
) -> None:
    """Microsoft Purview OLE2-wrapped .pbix files fail with a clear diagnostic in CLI and -2 in C ABI.

    Args:
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    encrypted_bytes = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\x00" * 512
    encrypted_path = tmp_path / "Protected.pbix"
    encrypted_path.write_bytes(encrypted_bytes)

    inspect_result = run_program(command_line_path, "inspect", encrypted_path)
    assert inspect_result.returncode == 2
    assert inspect_result.stdout == b""
    assert b"encrypted by a sensitivity label or password" in inspect_result.stderr

    export_result = run_program(
        command_line_path, "export-table", "--table", "Sales", "--out", tmp_path / "out.parquet", encrypted_path
    )
    assert export_result.returncode == 2
    assert b"encrypted by a sensitivity label or password" in export_result.stderr

    with pytest.raises(BloodPbiError) as refused:
        library.inspect_bytes("Protected.pbix", "", encrypted_bytes)
    assert refused.value.return_code == -2

    workbook_path = tmp_path / "Budget.xls"
    workbook_path.write_bytes(encrypted_bytes)
    for arguments in (("inspect",), ("export-table", "--table", "Sales", "--out", tmp_path / "out.parquet")):
        workbook_result = run_program(command_line_path, *arguments, workbook_path)
        assert workbook_result.returncode == 2
        assert b"not a Power BI file or project" in workbook_result.stderr


def test_dataflow_service_export_omitted_load_enabled_and_root_query_groups(
    command_line_path: Path,
    library: BloodPbiLibrary,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """Power BI Service Dataflow exports treat omitted loadEnabled on non-entity queries as disabled.

    Args:
        command_line_path: The command line program.
        library: The open library.
        webassembly_path: The freestanding WebAssembly module.
        tmp_path: The folder of this test.
    """
    query_groups = [
        {"id": "g-root", "name": "Ingestion"},
        {"id": "g-curated", "name": "Curated", "parentId": "g-root"},
    ]
    payload = {
        "name": "OrdersServiceFlow",
        "version": "1.0",
        "culture": "en-US",
        "annotations": [
            {"name": "pbi:QueryGroups", "value": json.dumps(query_groups)},
        ],
        "pbi:mashup": {
            "fastCombine": False,
            "allowNativeQueries": False,
            "queriesMetadata": {
                "RangeStart": {
                    "queryId": "40000000-0000-0000-0000-000000000001",
                    "queryName": "RangeStart",
                },
                "HelperFn": {
                    "queryId": "40000000-0000-0000-0000-000000000002",
                    "queryName": "HelperFn",
                    "queryGroupId": "g-root",
                },
                "Orders": {
                    "queryId": "40000000-0000-0000-0000-000000000003",
                    "queryName": "Orders",
                    "queryGroupId": "g-curated",
                    "loadEnabled": True,
                },
            },
            "document": (
                "section Section1;\r\n"
                "shared RangeStart = #datetime(2020, 1, 1, 0, 0, 0);\r\n"
                "shared HelperFn = (value as number) => value;\r\n"
                "shared Orders = [OrderId = 1];\r\n"
            ),
        },
        "entities": [
            {
                "$type": "LocalEntity",
                "name": "Orders",
                "attributes": [{"name": "OrderId", "dataType": "int64"}],
            }
        ],
    }
    flow_path = tmp_path / "orders-flow.json"
    flow_path.write_text(json.dumps(payload), encoding="utf-8")

    inspected = read_program_json(command_line_path, "inspect", flow_path)
    assert inspected == inspect_artifact(library, flow_path)

    wasm_result = run_webassembly_host(webassembly_path, flow_path)
    assert wasm_result.returncode == 0, wasm_result.stderr
    assert json.loads(wasm_result.stdout) == inspected

    assert [
        (query["name"], query["query_group"], query["is_load_enabled"]) for query in inspected["mashup"]["queries"]
    ] == [
        ("RangeStart", "", False),
        ("HelperFn", "Ingestion", False),
        ("Orders", "Ingestion\\Curated", True),
    ]


def test_adventure_works_physical_encoding_and_segment_metrics(
    command_line_path: Path,
    library: BloodPbiLibrary,
    tmp_path: Path,
) -> None:
    """Adventure_Works_DW_2020 reports VALUE vs HASH physical encoding and .idfmeta segment metrics.

    Args:
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    sample_path = Path(__file__).resolve().parents[1] / "fixtures" / "mit-samples" / "Adventure_Works_DW_2020.pbix"
    inspected = inspect_artifact(library, sample_path)
    storage = inspected["storage"]
    assert storage is not None

    tables_by_name = {table["table"]: table for table in storage["tables"]}
    assert all(table["partition_count"] >= 1 for table in storage["tables"])

    product_columns = {column["column"]: column for column in tables_by_name["Product"]["columns"]}
    standard_cost = product_columns["Standard Cost"]
    assert standard_cost["encoding_hint"] == "Default"
    assert standard_cost["physical_encoding"] == "VALUE"
    assert standard_cost["dictionary_bytes"] == 0
    assert standard_cost["segment_count"] >= 1
    assert standard_cost["partition_count"] >= 1
    assert standard_cost["packed_row_count"] + standard_cost["rle_row_count"] == tables_by_name["Product"]["row_count"]

    list_price = product_columns["List Price"]
    assert list_price["encoding_hint"] == "Default"
    assert list_price["physical_encoding"] == "VALUE"
    assert list_price["segment_count"] >= 1

    product_name = product_columns["Product"]
    assert product_name["encoding_hint"] == "Default"
    assert product_name["physical_encoding"] == "HASH"
    assert product_name["dictionary_bytes"] > 0
    assert product_name["segment_count"] >= 1
    assert product_name["partition_count"] >= 1

    catalog_dir = tmp_path / "aw-catalog"
    result = run_program(
        command_line_path, "export-catalog", "--out-dir", catalog_dir, "--format", "parquet", sample_path
    )
    assert result.returncode == 0, result.stderr
    with duckdb.connect() as connection:
        rows = connection.execute(
            """
            SELECT column_name, physical_encoding, segment_count, partition_count,
                   max_bit_width, packed_row_count, rle_row_count, has_nulls
            FROM read_parquet(?)
            WHERE table_name = 'Product' AND column_name IN ('', 'Standard Cost', 'Product')
            ORDER BY column_name
            """,
            [str(catalog_dir / "storage_footprints.parquet")],
        ).fetchall()

    assert rows == [
        ("", "", 0, tables_by_name["Product"]["partition_count"], 0, 0, 0, False),
        (
            "Product",
            "HASH",
            product_name["segment_count"],
            product_name["partition_count"],
            product_name["max_bit_width"],
            product_name["packed_row_count"],
            product_name["rle_row_count"],
            product_name["has_nulls"],
        ),
        (
            "Standard Cost",
            "VALUE",
            standard_cost["segment_count"],
            standard_cost["partition_count"],
            standard_cost["max_bit_width"],
            standard_cost["packed_row_count"],
            standard_cost["rle_row_count"],
            standard_cost["has_nulls"],
        ),
    ]


def test_convert_bim_round_trips_pbix_tmdl_and_wasm(
    artifact_paths: dict[str, Path],
    command_line_path: Path,
    library: BloodPbiLibrary,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """convert-bim emits identical TMSL across CLI, C ABI and freestanding WebAssembly with zero model diff.

    Args:
        artifact_paths: The artifact of each format.
        command_line_path: The command line program.
        library: The open library.
        webassembly_path: The freestanding WebAssembly module.
        tmp_path: The folder of this test.
    """
    pbix_path = artifact_paths["pbix"]
    bim_path = tmp_path / "out" / "model.bim"

    file_result = run_program(command_line_path, "convert-bim", "--out", bim_path, pbix_path)
    assert file_result.returncode == 0, file_result.stderr
    assert file_result.stdout.decode("utf-8").strip() == str(bim_path)

    stdout_result = run_program(command_line_path, "convert-bim", "--out", "-", pbix_path)
    assert stdout_result.returncode == 0, stdout_result.stderr
    bim_text = bim_path.read_text(encoding="utf-8")
    assert stdout_result.stdout.decode("utf-8") == bim_text
    assert convert_to_bim(library, pbix_path) == bim_text

    wasm_result = run_webassembly_host(webassembly_path, pbix_path, "--convert-bim")
    assert wasm_result.returncode == 0, wasm_result.stderr
    assert wasm_result.stdout.decode("utf-8") == bim_text

    parsed_json = json.loads(bim_text)
    assert parsed_json["model"]["defaultPowerBIDataSourceVersion"] == "powerBI_V3"

    inspected_bim = read_program_json(command_line_path, "inspect", bim_path)
    assert inspected_bim["kind"] == "bim"
    assert describe_model(inspected_bim["semantic_model"]) == describe_definition()

    pbix_diff = read_program_json(command_line_path, "diff", pbix_path, bim_path)
    assert {change["object_type"] for change in pbix_diff["changes"]} == {"page", "visual"}

    tmdl_dir = tmp_path / "tmdl"
    tmdl_result = run_program(command_line_path, "convert-tmdl", "--out-dir", tmdl_dir, pbix_path)
    assert tmdl_result.returncode == 0, tmdl_result.stderr

    from_tmdl_bim = tmp_path / "from-tmdl.bim"
    bim_from_tmdl = run_program(command_line_path, "convert-bim", "--out", from_tmdl_bim, tmdl_dir)
    assert bim_from_tmdl.returncode == 0, bim_from_tmdl.stderr

    round_trip_tmdl = tmp_path / "round-trip-tmdl"
    tmdl_from_bim = run_program(command_line_path, "convert-tmdl", "--out-dir", round_trip_tmdl, from_tmdl_bim)
    assert tmdl_from_bim.returncode == 0, tmdl_from_bim.stderr

    assert read_program_json(command_line_path, "diff", tmdl_dir, from_tmdl_bim)["changes"] == []
    assert read_program_json(command_line_path, "diff", tmdl_dir, round_trip_tmdl)["changes"] == []

    mashup_path = tmp_path / "only.mashup"
    mashup_path.write_bytes(fixture_builders.build_data_mashup())
    refused = run_program(command_line_path, "convert-bim", "--out", tmp_path / "missing.bim", mashup_path)
    assert refused.returncode == 2
    assert b"holds no semantic model" in refused.stderr
    with pytest.raises(BloodPbiError) as missing_model:
        convert_to_bim(library, mashup_path)
    assert missing_model.value.return_code == -5


def test_tabular_editor_save_to_folder_end_to_end(
    command_line_path: Path,
    library: BloodPbiLibrary,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """Tabular Editor SaveToFolder directories decode and convert cleanly across CLI, C ABI and WebAssembly.

    Args:
        command_line_path: The command line program.
        library: The open library.
        webassembly_path: The freestanding WebAssembly module.
        tmp_path: The folder of this test.
    """
    folder = tmp_path / "SalesModel"
    folder_files = {
        "database.json": json.dumps(
            {
                "name": "RetailFolder",
                "compatibilityLevel": 1600,
                "model": {
                    "culture": "en-US",
                    "defaultPowerBIDataSourceVersion": "powerBI_V3",
                    "queryGroups": [{"folder": "Parameters"}],
                },
            }
        ),
        "tables/Sales/Sales.json": json.dumps({"name": "Sales", "description": "Fact table", "lineageTag": "t-sales"}),
        "tables/Sales/columns/OrderKey.json": json.dumps(
            {"name": "OrderKey", "dataType": "int64", "sourceColumn": "OrderKey", "isKey": True, "isNullable": False}
        ),
        "tables/Sales/columns/Margin.json": json.dumps(
            {"type": "calculated", "name": "Margin", "dataType": "decimal", "expression": "[Amount] * 0.2"}
        ),
        "tables/Sales/columns/Amount.json": json.dumps(
            {"name": "Amount", "dataType": "decimal", "sourceColumn": "Amount"}
        ),
        "tables/Sales/measures/Total Sales.json": json.dumps(
            {"name": "Total Sales", "expression": ["VAR x = SUM(Sales[Amount])", "RETURN x"], "formatString": "#,0.00"}
        ),
        "tables/Sales/partitions/Sales.json": json.dumps(
            {"name": "Sales", "mode": "import", "source": {"type": "m", "expression": ["let", "  x = 1", "in", "  x"]}}
        ),
        "tables/Sales/hierarchies/OrderHierarchy.json": json.dumps(
            {"name": "OrderHierarchy", "levels": [{"name": "Order", "column": "OrderKey", "ordinal": 0}]}
        ),
        "tables/Region.json": json.dumps(
            {
                "name": "Region",
                "columns": [{"name": "RegionKey", "dataType": "int64", "sourceColumn": "RegionKey"}],
                "partitions": [{"name": "Region", "mode": "import", "source": {"type": "m", "expression": "1"}}],
            }
        ),
        "tables/Time Intelligence/Time Intelligence.json": json.dumps({"name": "Time Intelligence"}),
        "tables/Time Intelligence/calculationItems/YTD.json": json.dumps(
            {"name": "YTD", "expression": "CALCULATE(SELECTEDMEASURE())", "ordinal": 1}
        ),
        "tables/Time Intelligence/partitions/Time Intelligence.json": json.dumps(
            {"name": "Time Intelligence", "source": {"type": "calculationGroup"}}
        ),
        "relationships/Sales_Region.json": json.dumps(
            {
                "name": "Sales_Region",
                "fromTable": "Sales",
                "fromColumn": "OrderKey",
                "toTable": "Region",
                "toColumn": "RegionKey",
            }
        ),
        "roles/Restricted.json": json.dumps(
            {
                "name": "Restricted",
                "modelPermission": "read",
                "tablePermissions": [
                    {
                        "name": "Sales",
                        "filterExpression": "[Amount] > 0",
                        "columnPermissions": [{"name": "Margin", "metadataPermission": "none"}],
                    }
                ],
                "members": [{"memberName": "analyst@example.com"}],
            }
        ),
        "expressions/SourceFolder.json": json.dumps(
            {"name": "SourceFolder", "kind": "m", "expression": '"C:\\\\Data"', "queryGroup": "Parameters"}
        ),
    }
    for relative_path, text in folder_files.items():
        target = folder / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    cli_inspected = read_program_json(command_line_path, "inspect", folder)
    cabi_inspected = inspect_artifact(library, folder)
    assert cli_inspected["kind"] == "bim"
    assert cli_inspected["semantic_model"] == cabi_inspected["semantic_model"]
    assert [table["name"] for table in cli_inspected["semantic_model"]["tables"]] == [
        "Region",
        "Sales",
        "Time Intelligence",
    ]
    assert cli_inspected["semantic_model"]["roles"][0]["column_permissions"] == [
        {"table": "Sales", "column": "Margin", "metadata_permission": "none"}
    ]

    packed_folder = load_artifact(folder)
    files_json_path = tmp_path / "folder_files.json"
    files_json_path.write_bytes(packed_folder.data)
    wasm_inspect = run_webassembly_host(webassembly_path, files_json_path, "--inspect", "files_json")
    assert wasm_inspect.returncode == 0, wasm_inspect.stderr
    assert json.loads(wasm_inspect.stdout)["semantic_model"] == cli_inspected["semantic_model"]

    bim_out = tmp_path / "converted.bim"
    tmdl_out = tmp_path / "converted-tmdl"
    assert run_program(command_line_path, "convert-bim", "--out", bim_out, folder).returncode == 0
    assert run_program(command_line_path, "convert-tmdl", "--out-dir", tmdl_out, folder).returncode == 0

    bim_text = bim_out.read_text(encoding="utf-8")
    assert convert_to_bim(library, folder) == bim_text
    wasm_bim = run_webassembly_host(webassembly_path, files_json_path, "--convert-bim", "files_json")
    assert wasm_bim.returncode == 0, wasm_bim.stderr
    assert wasm_bim.stdout.decode("utf-8") == bim_text

    from_root_file = run_program(command_line_path, "convert-bim", "--out", "-", folder / "database.json")
    assert from_root_file.returncode == 0, from_root_file.stderr
    assert from_root_file.stdout.decode("utf-8") == bim_text
    with pytest.raises(BloodPbiError) as split_error:
        inspect_artifact(library, folder / "database.json")
    assert split_error.value.return_code == -2

    assert read_program_json(command_line_path, "diff", folder, bim_out)["changes"] == []
    assert read_program_json(command_line_path, "diff", folder, tmdl_out)["changes"] == []
    assert diff_artifacts(library, folder, bim_out)["changes"] == []

    pbip_root = tmp_path / "pbip"
    pbip_model = pbip_root / "Retail.SemanticModel"
    for relative_path, text in folder_files.items():
        target = pbip_model / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    (pbip_root / "Retail.pbip").write_text(
        json.dumps({"version": "1.0", "artifacts": [{"report": {"path": "Retail.Report"}}]}),
        encoding="utf-8",
    )
    (pbip_root / "Retail.Report" / "definition.pbir").parent.mkdir(parents=True, exist_ok=True)
    (pbip_root / "Retail.Report" / "definition.pbir").write_text(
        json.dumps({"datasetReference": {"byPath": {"path": "../Retail.SemanticModel"}}}),
        encoding="utf-8",
    )
    (pbip_root / "Retail.Report" / "definition").mkdir(parents=True, exist_ok=True)
    (pbip_root / "Retail.Report" / "definition" / "report.json").write_text("{}", encoding="utf-8")

    pbip_inspected = read_program_json(command_line_path, "inspect", pbip_root / "Retail.pbip")
    assert pbip_inspected["kind"] == "pbip"
    assert pbip_inspected["semantic_model"] == cli_inspected["semantic_model"]
    assert inspect_artifact(library, pbip_root / "Retail.pbip")["semantic_model"] == cli_inspected["semantic_model"]

    mixed_folder = tmp_path / "mixed"
    mixed_folder.mkdir()
    (mixed_folder / "database.json").write_text('{"name":"Mixed","model":{}}', encoding="utf-8")
    (mixed_folder / "model.bim").write_text(bim_text, encoding="utf-8")
    refused = run_program(command_line_path, "inspect", mixed_folder)
    assert refused.returncode == 2
    assert b"holds more than one project" in refused.stderr
    with pytest.raises(BloodPbiError) as ambiguous_error:
        inspect_artifact(library, mixed_folder)
    assert ambiguous_error.value.return_code == -2


def test_export_vpax_round_trip_across_cli_cabi_and_wasm(
    command_line_path: Path,
    library: BloodPbiLibrary,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """Offline export-vpax matches across CLI, C ABI and freestanding Wasm and decodes back cleanly.

    Args:
        command_line_path: The command line program.
        library: The open library.
        webassembly_path: The WebAssembly module.
        tmp_path: The folder of this test.
    """
    samples_dir = Path(__file__).resolve().parents[1] / "fixtures" / "mit-samples"
    sample_path = samples_dir / "Adventure_Works_DW_2020.pbix"
    original = inspect_artifact(library, sample_path)

    cabi_bytes = export_vpax(library, sample_path)

    vpax_file = tmp_path / "aw.vpax"
    cli_file = run_program(command_line_path, "export-vpax", "--out", vpax_file, sample_path)
    assert cli_file.returncode == 0, cli_file.stderr
    assert cli_file.stdout.decode("utf-8") == f"{vpax_file}\n"
    assert vpax_file.read_bytes() == cabi_bytes

    cli_stdout = run_program(command_line_path, "export-vpax", "--out", "-", sample_path)
    assert cli_stdout.returncode == 0, cli_stdout.stderr
    assert cli_stdout.stdout == cabi_bytes

    wasm_result = run_webassembly_host(webassembly_path, sample_path, "--vpax")
    assert wasm_result.returncode == 0, wasm_result.stderr
    assert wasm_result.stdout == cabi_bytes

    with zipfile.ZipFile(vpax_file, "r") as archive:
        names = set(archive.namelist())
        assert {
            "DaxModel.json",
            "DaxVpaView.json",
            "Model.bim",
            "CompatabilityMode.txt",
            "[Content_Types].xml",
        }.issubset(names)
        dax_model = json.loads(archive.read("DaxModel.json").decode("utf-8"))
        vpa_view = json.loads(archive.read("DaxVpaView.json").decode("utf-8"))

    assert dax_model["$id"] == "1"
    assert dax_model["TotalSize"] == original["storage"]["total_bytes"]
    assert all("Columns" in table for table in dax_model["Tables"])
    assert set(vpa_view) == {"Tables", "Columns", "Measures", "Relationships"}
    assert len(vpa_view["Tables"]) == len(original["semantic_model"]["tables"])

    redecoded = inspect_artifact(library, vpax_file)
    assert redecoded["kind"] == "vpax"
    assert redecoded["storage"]["compression"] == "vpax"
    assert redecoded["storage"]["total_bytes"] == original["storage"]["total_bytes"]
    assert [t["name"] for t in redecoded["semantic_model"]["tables"]] == [
        t["name"] for t in original["semantic_model"]["tables"]
    ]
    assert len(redecoded["semantic_model"]["relationships"]) == len(original["semantic_model"]["relationships"])

    orig_tables = {t["table"]: t for t in original["storage"]["tables"]}
    redec_tables = {t["table"]: t for t in redecoded["storage"]["tables"]}
    for table_name, orig_table in orig_tables.items():
        redec_table = redec_tables[table_name]
        assert redec_table["row_count"] == orig_table["row_count"]
        assert redec_table["partition_count"] == orig_table["partition_count"]
        assert redec_table["total_bytes"] == orig_table["total_bytes"]
        orig_cols = {c["column"]: c for c in orig_table["columns"]}
        redec_cols = {c["column"]: c for c in redec_table["columns"]}
        for col_name, orig_col in orig_cols.items():
            redec_col = redec_cols[col_name]
            assert redec_col["physical_encoding"] == orig_col["physical_encoding"]
            assert redec_col["segment_count"] == orig_col["segment_count"]
            assert redec_col["partition_count"] == orig_col["partition_count"]
            assert redec_col["data_bytes"] == orig_col["data_bytes"]
            assert redec_col["dictionary_bytes"] == orig_col["dictionary_bytes"]
            assert redec_col["hierarchy_bytes"] == orig_col["hierarchy_bytes"]
            assert redec_col["total_bytes"] == orig_col["total_bytes"]

    live_path = samples_dir / "live_connection_pbiservice.pbix"
    live_cli = run_program(command_line_path, "export-vpax", "--out", "-", live_path)
    assert live_cli.returncode == 2
    assert live_cli.stdout == b""
    assert b"holds no semantic model" in live_cli.stderr

    with pytest.raises(BloodPbiError) as missing_model:
        export_vpax(library, live_path)
    assert missing_model.value.return_code == -5


def normalize_tmsl(node: Any) -> Any:
    """Returns a TMSL value with joined text lines and without the properties that repeat a TOM default.

    Args:
        node: The JSON value to normalize.
    """
    if isinstance(node, dict):
        return {key: normalize_tmsl(value) for key, value in node.items() if (key, value) not in TMSL_DEFAULTS}
    if isinstance(node, list):
        if node and all(isinstance(item, str) for item in node):
            return "\n".join(node)
        return [normalize_tmsl(item) for item in node]
    return node


def test_lossless_tom_authoring_bim_to_tmdl_round_trip(
    command_line_path: Path,
    library: BloodPbiLibrary,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """An enterprise model.bim with all four lossless TOM groups round-trips identically through TMDL and BIM.

    Args:
        command_line_path: The command line program.
        library: The open library.
        webassembly_path: The freestanding WebAssembly module.
        tmp_path: The folder of this test.
    """
    bim = {
        "name": "EnterpriseLossless",
        "compatibilityLevel": 1604,
        "model": {
            "culture": "en-US",
            "defaultMode": "import",
            "defaultPowerBIDataSourceVersion": "powerBI_V3",
            "queryGroups": [
                {
                    "folder": "Parameters",
                    "description": "Refresh bounds",
                    "annotations": [{"name": "PBI_QueryGroupOrder", "value": "0"}],
                }
            ],
            "annotations": [
                {"name": "PBI_QueryOrder", "value": '["Sales","Metric Parameter"]'},
                {"name": "BuildNotes", "value": ["Line one", "Line two"]},
            ],
            "dataSources": [
                {
                    "type": "provider",
                    "name": "LegacyWarehouse",
                    "connectionString": "Provider=SQLNCLI11;Data Source=sql01;Initial Catalog=DW",
                    "provider": "System.Data.SqlClient",
                    "impersonationMode": "impersonateServiceAccount",
                    "description": "Legacy provider connection",
                    "lineageTag": "ds-legacy",
                    "annotations": [{"name": "Env", "value": "Prod"}],
                },
                {
                    "type": "structured",
                    "name": "SQL/sql01;DW",
                    "connectionDetails": {
                        "protocol": "tds",
                        "address": {"server": "sql01", "database": "DW"},
                    },
                    "credential": {"AuthenticationKind": "OAuth2", "EncryptConnection": True},
                    "options": {"commandTimeout": "00:10:00"},
                    "contextExpression": ["let", '    #"0001" = Sql.Database("sql01", "DW")', "in", '    #"0001"'],
                    "description": "Structured SQL connection",
                    "lineageTag": "ds-structured",
                    "annotations": [{"name": "Tier", "value": "Gold"}],
                },
            ],
            "tables": [
                {
                    "name": "Sales",
                    "description": "Fact table",
                    "lineageTag": "table-sales",
                    "annotations": [{"name": "PBI_ResultType", "value": "Table"}],
                    "refreshPolicy": {
                        "policyType": "basic",
                        "rollingWindowGranularity": "year",
                        "rollingWindowPeriods": 5,
                        "incrementalGranularity": "month",
                        "incrementalPeriods": 3,
                        "incrementalPeriodsOffset": -1,
                        "pollingExpression": "let MaxDate = List.Max(Sales[ModifiedDate]) in MaxDate",
                        "sourceExpression": [
                            "let",
                            '    Source = Sql.Database("sql01", "DW"),',
                            "    Filtered = Table.SelectRows(Source, each [OrderDate] >= RangeStart)",
                            "in",
                            "    Filtered",
                        ],
                    },
                    "columns": [
                        {
                            "name": "OrderDate",
                            "dataType": "dateTime",
                            "sourceColumn": "OrderDate",
                            "annotations": [{"name": "ColTag", "value": "DateKey"}],
                        },
                        {"name": "NetAmount", "dataType": "decimal", "sourceColumn": "NetAmount"},
                        {"name": "MultiSelectFlag", "dataType": "int64", "sourceColumn": "MultiSelectFlag"},
                        {"name": "NoSelectFlag", "dataType": "int64", "sourceColumn": "NoSelectFlag"},
                        {"name": "FuncMetric", "dataType": "decimal", "sourceColumn": "FuncMetric"},
                        {"name": "ModifiedDate", "dataType": "dateTime", "sourceColumn": "ModifiedDate"},
                        {"name": "UnusedNotes", "dataType": "string", "sourceColumn": "UnusedNotes"},
                    ],
                    "measures": [
                        {
                            "name": "Total Sales",
                            "expression": "SUM(Sales[NetAmount])",
                            "formatString": "#,0.00",
                            "annotations": [{"name": "MetricOwner", "value": "Finance"}],
                        }
                    ],
                    "hierarchies": [
                        {
                            "name": "Calendar",
                            "levels": [{"name": "OrderDate", "column": "OrderDate", "ordinal": 0}],
                            "annotations": [{"name": "HierTag", "value": "Time"}],
                        }
                    ],
                    "partitions": [
                        {
                            "name": "2024Q1",
                            "mode": "import",
                            "source": {
                                "type": "policyRange",
                                "start": "2024-01-01T00:00:00",
                                "end": "2024-04-01T00:00:00",
                                "granularity": "quarter",
                            },
                            "annotations": [{"name": "PartTag", "value": "Historical"}],
                        }
                    ],
                },
                {
                    "name": "Time Intelligence",
                    "calculationGroup": {
                        "precedence": 20,
                        "description": "Primary time calculation group",
                        "multipleOrEmptySelectionExpression": {
                            "expression": "CALCULATE(SELECTEDMEASURE(), Sales[MultiSelectFlag] = 1)",
                            "formatStringDefinition": {"expression": '"#,0"'},
                            "description": "Applied when multiple periods are selected",
                        },
                        "noSelectionExpression": {
                            "expression": "CALCULATE(SELECTEDMEASURE(), Sales[NoSelectFlag] = 1)",
                            "formatStringDefinition": {"expression": '"0.0%"'},
                            "description": "Applied when no period is selected",
                        },
                        "calculationItems": [
                            {
                                "name": "YTD",
                                "expression": "SELECTEDMEASURE()",
                                "ordinal": 0,
                                "annotations": [{"name": "ItemTag", "value": "YTD"}],
                            }
                        ],
                    },
                    "columns": [{"name": "Time Period", "dataType": "string", "sourceColumn": "Name"}],
                    "partitions": [{"name": "Time Intelligence", "source": {"type": "calculationGroup"}}],
                },
                {
                    "name": "Currency Conversion",
                    "calculationGroup": {
                        "precedence": 10,
                        "description": "Secondary currency group",
                        "multipleOrEmptySelectionExpression": {
                            "expression": "SELECTEDMEASURE()",
                            "description": "Keep native currency",
                        },
                        "calculationItems": [{"name": "USD", "expression": "SELECTEDMEASURE()", "ordinal": 0}],
                    },
                    "columns": [{"name": "Currency", "dataType": "string", "sourceColumn": "Name"}],
                    "partitions": [{"name": "Currency Conversion", "source": {"type": "calculationGroup"}}],
                },
                {
                    "name": "Metric Parameter",
                    "columns": [
                        {
                            "name": "Metric Parameter",
                            "dataType": "string",
                            "sourceColumn": "[Value1]",
                            "sortByColumn": "Metric Order",
                            "relatedColumnDetails": {
                                "groupByColumns": [{"groupingColumn": "Metric Fields"}],
                            },
                            "extendedProperties": [
                                {"type": "json", "name": "ParameterMetadata", "value": {"version": 3, "kind": 2}},
                                {"type": "string", "name": "DisplayHint", "value": "Slicer"},
                            ],
                        },
                        {"name": "Metric Fields", "dataType": "string", "sourceColumn": "[Value2]", "isHidden": True},
                        {"name": "Metric Order", "dataType": "int64", "sourceColumn": "[Value3]", "isHidden": True},
                    ],
                    "partitions": [
                        {
                            "name": "Metric Parameter",
                            "mode": "import",
                            "source": {
                                "type": "calculated",
                                "expression": '{("Total Sales", NAMEOF(Sales[NetAmount]), 0)}',
                            },
                        }
                    ],
                },
            ],
            "relationships": [
                {
                    "name": "rel-sales-param",
                    "fromTable": "Sales",
                    "fromColumn": "NetAmount",
                    "toTable": "Metric Parameter",
                    "toColumn": "Metric Parameter",
                    "isActive": False,
                    "annotations": [{"name": "RelTag", "value": "Inactive"}],
                }
            ],
            "roles": [
                {
                    "name": "Analysts",
                    "modelPermission": "read",
                    "tablePermissions": [
                        {
                            "name": "Sales",
                            "filterExpression": "Sales[NetAmount] > 0",
                            "metadataPermission": "read",
                            "columnPermissions": [{"name": "UnusedNotes", "metadataPermission": "none"}],
                        }
                    ],
                    "members": [
                        {"memberName": "analysts@example.com", "identityProvider": "AzureAD", "memberType": "group"}
                    ],
                    "annotations": [{"name": "RoleTag", "value": "Standard"}],
                }
            ],
            "expressions": [
                {
                    "name": "RangeStart",
                    "kind": "m",
                    "expression": "#datetime(2024, 1, 1, 0, 0, 0)",
                    "queryGroup": "Parameters",
                    "annotations": [{"name": "ExprTag", "value": "Param"}],
                }
            ],
            "perspectives": [
                {
                    "name": "Executive",
                    "description": "Executive slice",
                    "tables": [
                        {
                            "name": "Sales",
                            "columns": [{"name": "OrderDate"}, {"name": "NetAmount"}],
                            "measures": [{"name": "Total Sales"}],
                            "hierarchies": [{"name": "Calendar"}],
                            "annotations": [{"name": "PTableTag", "value": "Core"}],
                        }
                    ],
                    "annotations": [{"name": "PerspTag", "value": "Exec"}],
                },
                {
                    "name": "FullModel",
                    "tables": [{"name": "Sales", "includeAll": True}],
                },
            ],
            "cultures": [
                {
                    "name": "fr-FR",
                    "linguisticMetadata": {
                        "content": {"Version": "1.0.0", "Language": "fr-FR"},
                        "contentType": "json",
                    },
                    "translations": {
                        "model": {
                            "name": "Model",
                            "translatedCaption": "Entreprise",
                            "translatedDescription": "Modele de ventes",
                            "tables": [
                                {
                                    "name": "Sales",
                                    "translatedCaption": "Ventes",
                                    "columns": [
                                        {
                                            "name": "NetAmount",
                                            "translatedCaption": "Montant net",
                                            "translatedDisplayFolder": "Finances",
                                        }
                                    ],
                                    "measures": [{"name": "Total Sales", "translatedCaption": "Total des ventes"}],
                                    "hierarchies": [
                                        {
                                            "name": "Calendar",
                                            "translatedCaption": "Calendrier",
                                            "levels": [{"name": "OrderDate", "translatedCaption": "Date commande"}],
                                        }
                                    ],
                                }
                            ],
                            "perspectives": [{"name": "Executive", "translatedCaption": "Direction"}],
                        }
                    },
                    "annotations": [{"name": "Locale", "value": "FR"}],
                },
                {
                    "name": "de-DE",
                    "translations": {
                        "model": {
                            "name": "Model",
                            "tables": [{"name": "Sales", "translatedCaption": "Umsatz"}],
                        }
                    },
                },
            ],
            "functions": [
                {
                    "name": "WeightedSales",
                    "description": "Applies a factor to FuncMetric",
                    "expression": ["( factor : DOUBLE VAL ) =>", "    SUM(Sales[FuncMetric]) * factor"],
                    "lineageTag": "fn-weighted",
                    "annotations": [{"name": "FnGroup", "value": "KPI"}],
                }
            ],
        },
    }
    bim_path = tmp_path / "model.bim"
    bim_path.write_text(json.dumps(bim), encoding="utf-8")

    inspected = read_program_json(command_line_path, "inspect", bim_path)
    assert inspected == inspect_artifact(library, bim_path)

    wasm_result = run_webassembly_host(webassembly_path, bim_path)
    assert wasm_result.returncode == 0, wasm_result.stderr
    assert json.loads(wasm_result.stdout) == inspected

    tmdl_dir = tmp_path / "tmdl"
    convert_result = run_program(command_line_path, "convert-tmdl", "--out-dir", tmdl_dir, bim_path)
    assert convert_result.returncode == 0, convert_result.stderr
    assert (tmdl_dir / "definition" / "dataSources.tmdl").is_file()
    assert (tmdl_dir / "definition" / "functions.tmdl").is_file()
    assert (tmdl_dir / "definition" / "perspectives" / "Executive.tmdl").is_file()
    assert (tmdl_dir / "definition" / "perspectives" / "FullModel.tmdl").is_file()
    assert (tmdl_dir / "definition" / "cultures" / "fr-FR.tmdl").is_file()
    assert (tmdl_dir / "definition" / "cultures" / "de-DE.tmdl").is_file()

    reloaded = read_program_json(command_line_path, "inspect", tmdl_dir)
    assert reloaded["semantic_model"] == inspected["semantic_model"]

    diff_report = read_program_json(command_line_path, "diff", bim_path, tmdl_dir)
    assert diff_report["changes"] == []

    re_emitted_bim = tmp_path / "re-emitted.bim"
    bim_convert = run_program(command_line_path, "convert-bim", "--out", re_emitted_bim, tmdl_dir)
    assert bim_convert.returncode == 0, bim_convert.stderr
    assert read_program_json(command_line_path, "inspect", re_emitted_bim)["semantic_model"] == inspected["semantic_model"]
    assert read_program_json(command_line_path, "diff", bim_path, re_emitted_bim)["changes"] == []

    expected = normalize_tmsl(bim)
    assert normalize_tmsl(json.loads(convert_to_bim(library, bim_path))) == expected
    assert normalize_tmsl(json.loads(re_emitted_bim.read_text(encoding="utf-8"))) == expected

    extracted = extract_expressions(library, bim_path)
    extracted_kinds = {(entry["source_lang"], entry["mode"], entry["kind"], entry["path"]) for entry in extracted}
    assert (
        "dax",
        "expr",
        "calculationGroupSelection",
        "tables/Time Intelligence/calculationGroup/multipleOrEmptySelectionExpression",
    ) in extracted_kinds
    assert (
        "dax",
        "expr",
        "calculationGroupSelection",
        "tables/Time Intelligence/calculationGroup/noSelectionExpression",
    ) in extracted_kinds
    assert ("m_query", "stmt", "refreshPolicy", "tables/Sales/refreshPolicy/sourceExpression") in extracted_kinds
    assert ("m_query", "expr", "refreshPolicy", "tables/Sales/refreshPolicy/pollingExpression") in extracted_kinds
    assert ("dax", "expr", "function", "functions/WeightedSales") in extracted_kinds

    audit_report = audit_artifact(library, bim_path)
    unused_columns = {
        finding["object_name"] for finding in audit_report["findings"] if finding["rule_id"] == "unused-column"
    }
    assert "Sales[UnusedNotes]" in unused_columns
    for used in (
        "Sales[MultiSelectFlag]",
        "Sales[NoSelectFlag]",
        "Sales[FuncMetric]",
        "Sales[ModifiedDate]",
        "Metric Parameter[Metric Fields]",
        "Metric Parameter[Metric Order]",
    ):
        assert used not in unused_columns


def test_standalone_pq_section_infers_relational_and_scalar_modes(
    command_line_path: Path,
    library: BloodPbiLibrary,
    tmp_path: Path,
) -> None:
    """Standalone .pq section members without ResultType metadata infer stmt versus expr modes.

    Args:
        command_line_path: The command line program.
        library: The open library.
        tmp_path: The folder of this test.
    """
    pq_path = tmp_path / "standalone.pq"
    pq_path.write_text(
        "section Section1;\n"
        'shared ApiBaseUrl = "https://api.example.com";\n'
        "shared MaxRetries = 3;\n"
        "shared CutoffDate = #date(2026, 1, 1);\n"
        'shared Endpoint = let Path = "/v1/orders", Full = Text.Trim(ApiBaseUrl) & Path in Full;\n'
        "shared NormalizeCode = (value as nullable text) => Text.Upper(Text.Trim(value));\n"
        'shared BuildYearTable = (yr as number) as table => #table({"Year"}, {{yr}});\n'
        'shared CleanRegion = NormalizeCode("  emea  ");\n'
        "shared Year2026 = BuildYearTable(2026);\n"
        "shared OptionsRecord = [Timeout = 30, Base = ApiBaseUrl];\n"
        'shared AllowedRegions = {"EMEA", "AMER"};\n'
        'shared Orders = let Source = #table({"OrderId", "Region"}, {{1, "EMEA"}}), '
        "Filtered = Table.SelectRows(Source, each [OrderId] > 0) in Filtered;\n"
        "shared OrderCount = Table.RowCount(Orders);\n"
        "shared OrdersAlias = Orders;\n"
        "shared EndpointAlias = Endpoint;\n",
        encoding="utf-8",
    )

    result = run_program(command_line_path, "expressions", pq_path)
    assert result.returncode == 0, result.stderr
    cli_rows = read_json_lines(result.stdout)
    assert cli_rows == extract_expressions(library, pq_path)
    assert [(row["name"], row["mode"]) for row in cli_rows] == [
        ("ApiBaseUrl", "expr"),
        ("MaxRetries", "expr"),
        ("CutoffDate", "expr"),
        ("Endpoint", "expr"),
        ("NormalizeCode", "expr"),
        ("BuildYearTable", "expr"),
        ("CleanRegion", "expr"),
        ("Year2026", "stmt"),
        ("OptionsRecord", "expr"),
        ("AllowedRegions", "expr"),
        ("Orders", "stmt"),
        ("OrderCount", "expr"),
        ("OrdersAlias", "stmt"),
        ("EndpointAlias", "expr"),
    ]
