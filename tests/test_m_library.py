"""Judges the M library table against the symbol table that Microsoft publishes for Power Query."""

from __future__ import annotations

import json
from pathlib import Path

from test_result_types import quote_name, read_expressions

LIBRARY_DIRECTORY = Path(__file__).resolve().parents[1] / "fixtures" / "m-library"
LIBRARY = json.loads((LIBRARY_DIRECTORY / "symbols.json").read_text(encoding="utf-8"))
REFINED_RESULTS = {refinement["name"]: refinement["result"] for refinement in LIBRARY["refinements"]}
DECIDED_ROWS = {"table": ("stmt", True), "value": ("expr", True), "any": ("stmt", False)}
CALLS_BY_ARGUMENT = {
    "List.Accumulate": ("({}, Csv.Document(null), null)", "table"),
    "List.Max": ("({1})", "value"),
    "List.Median": ("({1})", "value"),
    "List.Min": ("({1})", "value"),
    "Table.First": ("(Csv.Document(null))", "value"),
    "Table.Last": ("(Csv.Document(null))", "value"),
    "Table.Max": ('(Csv.Document(null), "Id")', "value"),
    "Table.Min": ('(Csv.Document(null), "Id")', "value"),
    "Value.As": ("(null, type table)", "table"),
    "Value.RemoveMetadata": ("(Csv.Document(null))", "table"),
    "Value.ReplaceMetadata": ("(Csv.Document(null), [])", "table"),
    "Value.ReplaceType": ("(null, type table)", "table"),
}


def write_library_name(name: str) -> str:
    """Write a library name as M text. An intrinsic such as #table has no quoted form.

    Args:
        name: The name of the symbol.
    """
    return name if name.startswith("#") else quote_name(name)


def expected_result(name: str, declared_type: str) -> str:
    """Return whether a call gives a table, a value, or any type.

    Args:
        name: The name of the function.
        declared_type: The return type that Microsoft declares.
    """
    if name in REFINED_RESULTS:
        return REFINED_RESULTS[name]
    return declared_type if declared_type in ("table", "any") else "value"


def test_refinements_explain_only_functions_declared_any() -> None:
    """A refinement adds evidence for a function that is declared to return any type."""
    declared_any = {
        symbol["name"] for symbol in LIBRARY["symbols"] if symbol["is_function"] and symbol["type"] == "any"
    }

    assert LIBRARY["spdx"] == "MIT"
    assert "MIT License" in (LIBRARY_DIRECTORY / LIBRARY["license_file"]).read_text(encoding="utf-8")
    assert set(REFINED_RESULTS) <= declared_any
    assert all(refinement["evidence"] for refinement in LIBRARY["refinements"])
    assert {name for name, result in REFINED_RESULTS.items() if result == "arguments"} == set(CALLS_BY_ARGUMENT)


def test_every_library_symbol_has_its_published_type(command_line_path: Path, tmp_path: Path) -> None:
    """A library name is a value, and a call has the mode of the published return type.

    Args:
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    expected = {}
    members = []
    for symbol in LIBRARY["symbols"]:
        name = symbol["name"]
        text = write_library_name(name)
        expected[f"name {name}"] = DECIDED_ROWS["value"]
        members.append(f"shared {quote_name(f'name {name}')} = {text};\n")
        if not symbol["is_function"]:
            continue

        arguments, result = CALLS_BY_ARGUMENT.get(name, ("(null)", expected_result(name, symbol["type"])))
        expected[f"call {name}"] = DECIDED_ROWS[result]
        members.append(f"shared {quote_name(f'call {name}')} = {text}{arguments};\n")

    section_path = tmp_path / "library.pq"
    section_path.write_text("section Section1;\n" + "".join(members), encoding="utf-8")
    expressions = read_expressions(command_line_path, section_path)
    actual = {name: (row["mode"], row["is_mode_decided"]) for name, row in expressions.items()}
    assert {name: row for name, row in actual.items() if row != expected[name]} == {}
    assert set(actual) == set(expected)
