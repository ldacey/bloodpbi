"""Judges the library, the program and the WebAssembly module against the MIT-licensed sample corpus."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cabi_harness import (
    CATALOG_TABLE_NAMES,
    BloodPbiError,
    BloodPbiLibrary,
    convert_to_bim,
    convert_to_tmdl,
    diff_artifacts,
    export_catalog,
    export_vpax,
    inspect_artifact,
)
from table_readers import assert_same_rows, read_ipc
from test_external_judges import (
    run_program,
    run_webassembly_host,
    write_converted_project,
)

SAMPLES_DIRECTORY = Path(__file__).resolve().parents[1] / "fixtures" / "mit-samples"
MANIFEST = json.loads((SAMPLES_DIRECTORY / "manifest.json").read_text(encoding="utf-8"))
SAMPLES = MANIFEST["samples"]
SAMPLE_COUNT = 12
CATALOG_TABLE_COUNT = 13
MISSING_MODEL_CODE = -5
OBJECT_TYPE_COLLECTIONS = {
    1: "model",
    3: "tables",
    4: "columns",
    7: "relationships",
    8: "measures",
    9: "hierarchies",
    34: "roles",
    41: "expressions",
}

FILE_NAMES = tuple(sample["file"] for sample in SAMPLES)
FILE_NAMES_WITHOUT_MODEL = ("live_connection_pbiservice.pbix",)
FILE_NAMES_WITH_MODEL = tuple(name for name in FILE_NAMES if name not in FILE_NAMES_WITHOUT_MODEL)
FILE_NAMES_WITH_ANNOTATED_ROW_NUMBERS = ("2018_Fuzzy_Matching.pbix", "old_schema17_DataTable.pbix")


def test_manifest_lists_every_sample() -> None:
    """The manifest names each .pbix file of the corpus once, under the MIT license."""
    stored_names = sorted(path.name for path in SAMPLES_DIRECTORY.glob("*.pbix"))

    assert len(SAMPLES) == SAMPLE_COUNT
    assert sorted(FILE_NAMES) == stored_names
    assert MANIFEST["spdx"] == "MIT"
    assert {sample["spdx"] for sample in SAMPLES} == {"MIT"}


@pytest.mark.parametrize("sample", SAMPLES, ids=FILE_NAMES)
def test_sample_matches_its_manifest_entry(sample: dict[str, Any]) -> None:
    """Each sample has its recorded size and digest, and its MIT license file is present.

    Args:
        sample: The manifest entry of the sample.
    """
    sample_path = SAMPLES_DIRECTORY / sample["file"]
    license_path = SAMPLES_DIRECTORY / sample["license_file"]

    assert sample_path.is_file()
    assert license_path.is_file()
    assert "MIT License" in license_path.read_text(encoding="utf-8")

    content = sample_path.read_bytes()
    assert len(content) == sample["size_bytes"]
    assert hashlib.sha256(content).hexdigest() == sample["sha256"]


@pytest.mark.parametrize("file_name", FILE_NAMES)
def test_sample_decodes_alike_everywhere(
    file_name: str, library: BloodPbiLibrary, command_line_path: Path, webassembly_path: Path
) -> None:
    """The library, the program and the WebAssembly module give the same JSON without diagnostics.

    Args:
        file_name: The file name of the sample.
        library: The open library.
        command_line_path: The command line program.
        webassembly_path: The WebAssembly module.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    artifact = inspect_artifact(library, sample_path)
    expected = library.inspect_bytes(file_name, "", sample_path.read_bytes())

    assert artifact["diagnostics"] == []
    assert json.loads(expected) == artifact

    program_result = run_program(command_line_path, "inspect", sample_path)
    assert program_result.returncode == 0, program_result.stderr
    assert program_result.stdout == expected + b"\n"

    webassembly_result = run_webassembly_host(webassembly_path, sample_path)
    assert webassembly_result.returncode == 0, webassembly_result.stderr
    assert webassembly_result.stdout == expected


@pytest.mark.parametrize("file_name", FILE_NAMES)
def test_sample_catalog_reads_alike_in_both_formats(file_name: str, library: BloodPbiLibrary) -> None:
    """DuckDB finds the rows in the Parquet files that Arrow finds in the IPC streams, without NULLs.

    Args:
        file_name: The file name of the sample.
        library: The open library.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    inspected = inspect_artifact(library, sample_path)
    streams = export_catalog(library, sample_path, "ipc")
    files = export_catalog(library, sample_path, "parquet")

    assert len(CATALOG_TABLE_NAMES) == CATALOG_TABLE_COUNT
    assert tuple(streams) == tuple(files) == CATALOG_TABLE_NAMES
    for table_name, stream in streams.items():
        table = read_ipc(stream)
        assert_same_rows(files[table_name], table)
        assert sum(column.null_count for column in table.columns) == 0, table_name

    pages_rows = read_ipc(streams["pages"]).to_pylist()
    expected_pages = inspected["report"]["pages"] if inspected["report"] is not None else []
    assert len(pages_rows) == len(expected_pages)
    storage_pages = inspected["storage"]["pages"] if inspected["storage"] is not None else []
    if inspected["storage"] is not None:
        assert len(storage_pages) == len(expected_pages)

    for index, (page_row, expected_page) in enumerate(zip(pages_rows, expected_pages, strict=True)):
        assert page_row["artifact_name"] == file_name
        assert page_row["page_id"] == expected_page["id"]
        assert page_row["page_name"] == expected_page["display_name"]
        assert page_row["page_ordinal"] == expected_page["ordinal"]
        assert page_row["page_type"] == expected_page["page_type"]
        assert page_row["width"] == expected_page["width"]
        assert page_row["height"] == expected_page["height"]
        assert page_row["is_hidden"] == expected_page["is_hidden"]
        assert page_row["is_navigation_target"] == expected_page["is_navigation_target"]
        assert page_row["background_color"] == expected_page["background_color"]
        assert page_row["background_image"] == expected_page["background_image"]
        assert page_row["visual_count"] == len(expected_page["visuals"])
        assert page_row["field_ref_count"] == len(expected_page["field_refs"])
        if inspected["storage"] is not None:
            storage_page = storage_pages[index]
            assert storage_page["page_id"] == expected_page["id"]
            assert page_row["footprint_bytes"] == storage_page["footprint_bytes"]
            assert page_row["exclusive_bytes"] == storage_page["exclusive_bytes"]
        else:
            assert page_row["footprint_bytes"] == 0
            assert page_row["exclusive_bytes"] == 0


@pytest.mark.parametrize("file_name", FILE_NAMES_WITH_MODEL)
def test_sample_model_survives_tmdl(file_name: str, library: BloodPbiLibrary, tmp_path: Path) -> None:
    """A project written from converted TMDL differs from its sample only in report pages and visuals.

    Args:
        file_name: The file name of the sample.
        library: The open library.
        tmp_path: The folder of this test.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    artifact = inspect_artifact(library, sample_path)
    assert artifact["semantic_model"] is not None

    texts = convert_to_tmdl(library, sample_path)
    project_path = write_converted_project(tmp_path, texts)
    differences = diff_artifacts(library, sample_path, project_path)

    model_changes = [change for change in differences["changes"] if change["object_type"] not in {"page", "visual"}]
    assert model_changes == []


@pytest.mark.parametrize("file_name", FILE_NAMES_WITH_MODEL)
def test_sample_model_survives_bim_without_spurious_policy_range_fields(
    file_name: str, library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """Converted model.bim files omit policyRange fields on standard partitions and match the source model.

    Args:
        file_name: The file name of the sample.
        library: The open library.
        tmp_path: The folder of this test.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    bim_text = convert_to_bim(library, sample_path)
    bim_document = json.loads(bim_text)
    for table in bim_document["model"].get("tables", []):
        for partition in table.get("partitions", []):
            source = partition.get("source", {})
            if source.get("type") != "policyRange":
                assert "start" not in source
                assert "end" not in source
                assert "granularity" not in source

    bim_path = tmp_path / "model.bim"
    bim_path.write_text(bim_text, encoding="utf-8")
    differences = diff_artifacts(library, sample_path, bim_path)
    model_changes = [change for change in differences["changes"] if change["object_type"] not in {"page", "visual"}]
    assert model_changes == []


@pytest.mark.parametrize("file_name", FILE_NAMES_WITHOUT_MODEL)
def test_sample_without_a_model_refuses_tmdl(file_name: str, library: BloodPbiLibrary) -> None:
    """A live connection report holds no semantic model to convert.

    Args:
        file_name: The file name of the sample.
        library: The open library.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    artifact = inspect_artifact(library, sample_path)
    assert artifact["semantic_model"] is None

    with pytest.raises(BloodPbiError) as missing_model:
        convert_to_tmdl(library, sample_path)
    assert missing_model.value.return_code == MISSING_MODEL_CODE

    with pytest.raises(BloodPbiError) as missing_vpax:
        export_vpax(library, sample_path)
    assert missing_vpax.value.return_code == MISSING_MODEL_CODE


def collect_annotations(node: Any, kind: str) -> Iterator[tuple[str, str]]:
    """Yield the TMSL collection name and the name of every annotation below a JSON node.

    Args:
        node: The JSON value to search.
        kind: The TMSL collection that holds the node.
    """
    if isinstance(node, list):
        for item in node:
            yield from collect_annotations(item, kind)
    elif isinstance(node, dict):
        for annotation in node.get("annotations", []):
            yield kind, annotation["name"]
        for key, child in node.items():
            if key != "annotations":
                yield from collect_annotations(child, key)


@pytest.mark.parametrize(
    "file_name", [name for name in FILE_NAMES_WITH_MODEL if name not in FILE_NAMES_WITH_ANNOTATED_ROW_NUMBERS]
)
def test_sample_annotations_match_pbixray(file_name: str, library: BloodPbiLibrary) -> None:
    """The converted model.bim holds the annotations that pbixray reads, on the same kinds of object.

    Args:
        file_name: The file name of the sample.
        library: The open library.
    """
    pbixray = pytest.importorskip("pbixray")
    sample_path = SAMPLES_DIRECTORY / file_name
    stored = pbixray.PBIXRay(str(sample_path)).tmschema_annotations
    expected = Counter(
        (OBJECT_TYPE_COLLECTIONS[code], name) for code, name in zip(stored["ObjectType"], stored["Name"], strict=True)
    )

    document = json.loads(convert_to_bim(library, sample_path))
    assert Counter(collect_annotations(document["model"], "model")) == expected
