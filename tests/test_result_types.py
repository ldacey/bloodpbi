"""Judges the inferred M modes against the result types that Power BI stored in MIT-licensed samples."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from test_external_judges import read_json_lines, read_program_json, run_program, run_webassembly_host

FIXTURES_DIRECTORY = Path(__file__).resolve().parents[1] / "fixtures"
TMDL_DIRECTORY = FIXTURES_DIRECTORY / "result-types"
PBIX_DIRECTORY = FIXTURES_DIRECTORY / "mit-samples"
SAMPLES = json.loads((TMDL_DIRECTORY / "manifest.json").read_text(encoding="utf-8"))["samples"]
TMDL_NAMES = tuple(sample["file"] for sample in SAMPLES)
PBIX_NAMES = (
    "2018_Fuzzy_Matching.pbix",
    "2026_AdventureWorks_Sales.pbix",
    "2026_Regional_Sales.pbix",
    "2026_Revenue_Opportunities.pbix",
    "Adventure_Works_DW_2020.pbix",
    "Sales_and_Returns_201912.pbix",
    "directquery_parameters.pbix",
    "old_schema17_DataTable.pbix",
    "rls_sample_report.pbix",
)
LOADED_TABLE_NAMES = (
    "2026_AdventureWorks_Sales.pbix",
    "Adventure_Works_DW_2020.pbix",
    "rls_sample_report.pbix",
)
NAVIGATION_QUERIES = {"Adventure_Works_DW_2020.pbix": {"Sales Reason", "Sales Reason Bridge"}}
UNREADABLE_CALL = "Unknown.Value()"
VALUE_KEEPING_REWRITES = {
    "reference": "let Source = {query} in Source",
    "reversed let": "let Result = Step, Step = {query} in Result",
    "record field": "[Result = {query}][Result]",
    "list item": "{{{query}}}{{0}}",
    "second branch": f"if DateTime.LocalNow() = null then {UNREADABLE_CALL} else {{query}}",
    "handled error": f"try {UNREADABLE_CALL} otherwise {{query}}",
    "wrapped function call": "(let Source = () => {query} in Source)()",
    "argument passed through": "(let Source = (value) => value in Source)({query})",
}
NESTED_SHAPES = (
    ("(1 + ", ")"),
    ("{", "}{0}"),
    ("[A = ", "][A]"),
    ("let A = ", " in A"),
    ("((x) => x)(", ")"),
    ("if true then 1 else (", ")"),
    ("try ", " otherwise 1"),
    ("List.Accumulate({}, ", ", (s, c) => s)"),
)
RESULT_TYPE_NAME = "PBI_ResultType"
FAILED_EVALUATION = "Exception"
OBJECT_PATTERN = re.compile(r"^expression (?:'((?:[^']|'')+)'|(\S+)) =")
RESULT_TYPE_PATTERN = re.compile(rf"^\tannotation {RESULT_TYPE_NAME} = (\S+)\s*$")


def split_result_types(tmdl: str) -> tuple[str, dict[str, str]]:
    """Remove the stored result types from a TMDL document and return them by expression name.

    Args:
        tmdl: The text of an expressions.tmdl file.
    """
    kept_lines: list[str] = []
    stored: dict[str, str] = {}
    name = ""

    for line in tmdl.splitlines(keepends=True):
        if opening := OBJECT_PATTERN.match(line):
            name = opening[1].replace("''", "'") if opening[1] else opening[2]
        if annotation := RESULT_TYPE_PATTERN.match(line):
            stored[name] = annotation[1]
        else:
            kept_lines.append(line)
    return "".join(kept_lines), stored


def collect_typed_queries(artifact: dict[str, Any]) -> list[tuple[str, str, str]]:
    """List the name, M text and stored result type of every query of a decoded .pbix file.

    Args:
        artifact: The decoded artifact.
    """
    model = artifact["semantic_model"] or {}
    typed_objects = [(shared, shared["expression"]) for shared in model.get("expressions", [])]
    typed_objects += [
        (table, partition["expression"])
        for table in model.get("tables", [])
        for partition in table["partitions"]
        if partition["kind"] == "m"
    ]

    queries = [
        (typed_object["name"], expression, annotation["value"])
        for typed_object, expression in typed_objects
        for annotation in typed_object["annotations"]
        if annotation["name"] == RESULT_TYPE_NAME
    ]
    queries += [
        (query["name"], query["expression"], query["result_type"])
        for query in (artifact["mashup"] or {}).get("queries", [])
        if query["result_type"]
    ]
    return queries


def quote_name(name: str) -> str:
    """Write a query name as a quoted M identifier.

    Args:
        name: The name of the query.
    """
    escaped_name = name.replace("#(", "#(#)(").replace('"', '""')
    return f'#"{escaped_name}"'


def write_sample_project(directory: Path, tmdl: str) -> Path:
    """Write a TMDL project that holds only shared expressions.

    Args:
        directory: The folder to write.
        tmdl: The text of its expressions.tmdl file.
    """
    definition = directory / "definition"
    definition.mkdir(parents=True)
    (definition / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
    (definition / "expressions.tmdl").write_text(tmdl, encoding="utf-8")
    return directory


def build_untyped_section(queries: list[tuple[str, str, str]]) -> str:
    """Write queries as an M section document, which has no place for a result type.

    Args:
        queries: The name, M text and stored result type of each query.
    """
    members = [f"shared {quote_name(name)} = {expression}\n;\n" for name, expression, _ in queries]
    return "section Section1;\n" + "".join(members)


def read_expressions(command_line_path: Path, artifact_path: Path) -> dict[str, dict[str, Any]]:
    """Read each extracted expression by name.

    Args:
        command_line_path: The command line program.
        artifact_path: The artifact to read.
    """
    result = run_program(command_line_path, "expressions", artifact_path)
    assert result.returncode == 0, result.stderr
    return {row["name"]: row for row in read_json_lines(result.stdout)}


def assert_modes_match(expressions: dict[str, dict[str, Any]], stored: dict[str, str]) -> None:
    """Compare inferred modes with stored result types, except those of failed evaluations.

    Args:
        expressions: The extracted expression of each query.
        stored: The result type that Power BI stored for each query.
    """
    judged = {name: result_type for name, result_type in stored.items() if result_type != FAILED_EVALUATION}
    assert judged

    wrong = {
        name: (result_type, expressions[name]["mode"])
        for name, result_type in judged.items()
        if expressions[name]["mode"] != ("stmt" if result_type == "Table" else "expr")
    }
    assert wrong == {}


@pytest.mark.parametrize("sample", SAMPLES, ids=TMDL_NAMES)
def test_annotated_sample_matches_its_manifest_entry(sample: dict[str, Any]) -> None:
    """Each annotated sample has its recorded size and digest and an MIT license file.

    Args:
        sample: The manifest entry of the sample.
    """
    content = (TMDL_DIRECTORY / sample["file"]).read_bytes()
    license_text = (TMDL_DIRECTORY / sample["license_file"]).read_text(encoding="utf-8")

    assert sample["spdx"] == "MIT"
    assert "MIT License" in license_text
    assert len(content) == sample["size_bytes"]
    assert hashlib.sha256(content).hexdigest() == sample["sha256"]


@pytest.mark.parametrize("file_name", TMDL_NAMES)
def test_untyped_shared_expressions_get_the_stored_mode(
    file_name: str, command_line_path: Path, tmp_path: Path
) -> None:
    """Shared expressions without their stored result type get the mode of that result type.

    Args:
        file_name: The file name of the sample.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    untyped, stored = split_result_types((TMDL_DIRECTORY / file_name).read_text(encoding="utf-8"))
    project_path = write_sample_project(tmp_path, untyped)

    inspected = read_program_json(command_line_path, "inspect", project_path)
    annotations = [
        annotation["name"]
        for shared in inspected["semantic_model"]["expressions"]
        for annotation in shared["annotations"]
    ]
    assert RESULT_TYPE_NAME not in annotations
    expressions = read_expressions(command_line_path, project_path)
    assert_modes_match(expressions, stored)
    assert all(row["is_mode_decided"] for row in expressions.values())


@pytest.mark.parametrize("file_name", PBIX_NAMES)
def test_untyped_section_queries_get_the_stored_mode(file_name: str, command_line_path: Path, tmp_path: Path) -> None:
    """Queries of a .pbix file written without result types get the mode of the stored result type.

    Args:
        file_name: The file name of the sample.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    queries = collect_typed_queries(read_program_json(command_line_path, "inspect", PBIX_DIRECTORY / file_name))
    section_path = tmp_path / "untyped.pq"
    section_path.write_text(build_untyped_section(queries), encoding="utf-8")

    stored = {name: result_type for name, _, result_type in queries}
    assert len(stored) == len(queries)
    expressions = read_expressions(command_line_path, section_path)
    assert_modes_match(expressions, stored)
    undecided = {name for name, row in expressions.items() if not row["is_mode_decided"]}
    assert undecided == NAVIGATION_QUERIES.get(file_name, set())


@pytest.mark.parametrize("rewrite", VALUE_KEEPING_REWRITES.values(), ids=VALUE_KEEPING_REWRITES.keys())
@pytest.mark.parametrize("file_name", TMDL_NAMES + PBIX_NAMES)
def test_rewritten_queries_keep_the_stored_mode(
    file_name: str, rewrite: str, command_line_path: Path, tmp_path: Path
) -> None:
    """An M rewrite that keeps the value of a query also keeps the mode of its stored result type.

    A null beside a call that nobody can read says nothing about the result, so it stays undecided.

    Args:
        file_name: The file name of the sample.
        rewrite: The M text of a query with the value of another query.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    sample_path = PBIX_DIRECTORY / file_name
    if file_name in TMDL_NAMES:
        sample_path = write_sample_project(
            tmp_path / "sample", (TMDL_DIRECTORY / file_name).read_text(encoding="utf-8")
        )
    queries = collect_typed_queries(read_program_json(command_line_path, "inspect", sample_path))
    rewritten = [
        (f"{name} rewritten", rewrite.format(query=quote_name(name)), result_type)
        for name, _, result_type in queries
    ]

    section_path = tmp_path / "rewritten.pq"
    section_path.write_text(build_untyped_section(queries + rewritten), encoding="utf-8")
    expressions = read_expressions(command_line_path, section_path)
    stored = {name: result_type for name, _, result_type in rewritten}
    if UNREADABLE_CALL in rewrite:
        null_names = {name for name, result_type in stored.items() if result_type == "Null"}
        assert not any(expressions[name]["is_mode_decided"] for name in null_names)
        stored = {name: result_type for name, result_type in stored.items() if name not in null_names}
    assert_modes_match(expressions, stored)


@pytest.mark.parametrize("file_name", LOADED_TABLE_NAMES)
def test_references_to_loaded_tables_are_relational(file_name: str, command_line_path: Path, tmp_path: Path) -> None:
    """An untyped shared expression that references a table with a stored result type is relational.

    Args:
        file_name: The file name of the sample.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    bim_path = tmp_path / "model.bim"
    converted = run_program(command_line_path, "convert-bim", "--out", bim_path, PBIX_DIRECTORY / file_name)
    assert converted.returncode == 0, converted.stderr

    database = json.loads(bim_path.read_text(encoding="utf-8"))
    loaded_names = [
        table["name"]
        for table in database["model"]["tables"]
        for annotation in table.get("annotations", [])
        if (annotation["name"], annotation["value"]) == (RESULT_TYPE_NAME, "Table")
    ]
    assert loaded_names

    database["model"].setdefault("expressions", []).extend(
        {"name": f"{name} reference", "kind": "m", "expression": f"let Source = {quote_name(name)} in Source"}
        for name in loaded_names
    )
    bim_path.write_text(json.dumps(database), encoding="utf-8")
    expressions = read_expressions(command_line_path, bim_path)
    references = [expressions[f"{name} reference"] for name in loaded_names]
    assert {(row["mode"], row["is_mode_decided"]) for row in references} == {("stmt", True)}


def test_queries_that_share_a_large_query_take_bounded_time(command_line_path: Path, tmp_path: Path) -> None:
    """A large query that many others name is read once, so the program ends before its time limit.

    Args:
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    members = [f"shared Big = {{{'1,' * 60_000}1}};\n"]
    members += [f"shared A{index} = Big;\n" for index in range(20_000)]
    section_path = tmp_path / "shared.pq"
    section_path.write_text("section Section1;\n" + "".join(members), encoding="utf-8")

    expressions = read_expressions(command_line_path, section_path)
    assert len(expressions) == 20_001
    assert {(row["mode"], row["is_mode_decided"]) for row in expressions.values()} == {("expr", True)}


def test_nested_queries_get_the_same_modes_in_webassembly(
    command_line_path: Path, webassembly_path: Path, tmp_path: Path
) -> None:
    """Nesting up to and past the depth limit neither fails nor changes a mode on the smaller WebAssembly stack.

    Args:
        command_line_path: The command line program.
        webassembly_path: The WebAssembly module.
        tmp_path: The folder of this test.
    """
    members = []
    for shape_index, (opening, closing) in enumerate(NESTED_SHAPES):
        members += [
            f"shared Q{shape_index}_{depth} = {opening * depth}1{closing * depth};\n"
            for depth in (1, 40, 90, 200, 5_000)
        ]
    aliases = "".join(f", A{index} = [B = A{index - 1}][B]" for index in range(1, 1_000))
    members.append(f"shared Aliases = let A0 = 1{aliases} in A999;\n")
    section_path = tmp_path / "nested.pq"
    section_path.write_text("section Section1;\n" + "".join(members), encoding="utf-8")

    program_result = run_program(command_line_path, "expressions", section_path)
    assert program_result.returncode == 0, program_result.stderr
    webassembly_result = run_webassembly_host(webassembly_path, section_path, "--expressions")
    assert webassembly_result.returncode == 0, webassembly_result.stderr
    assert webassembly_result.stdout == program_result.stdout

    decided = {row["name"] for row in read_json_lines(program_result.stdout) if row["is_mode_decided"]}
    shape_indexes = range(len(NESTED_SHAPES))
    assert {f"Q{index}_{depth}" for index in shape_indexes for depth in (1, 40)} <= decided
    assert decided.isdisjoint({f"Q{index}_{depth}" for index in shape_indexes for depth in (200, 5_000)} | {"Aliases"})
