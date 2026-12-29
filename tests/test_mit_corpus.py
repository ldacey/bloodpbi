"""Judges the library, the program and the WebAssembly module against the MIT-licensed sample corpus."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from cabi_harness import (
    CATALOG_TABLE_NAMES,
    BloodPbiError,
    BloodPbiLibrary,
    convert_to_tmdl,
    diff_artifacts,
    export_catalog,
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
CATALOG_TABLE_COUNT = 12
MISSING_MODEL_CODE = -5

FILE_NAMES = tuple(sample["file"] for sample in SAMPLES)
FILE_NAMES_WITHOUT_MODEL = ("live_connection_pbiservice.pbix",)
FILE_NAMES_WITH_MODEL = tuple(name for name in FILE_NAMES if name not in FILE_NAMES_WITHOUT_MODEL)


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
    streams = export_catalog(library, sample_path, "ipc")
    files = export_catalog(library, sample_path, "parquet")

    assert len(CATALOG_TABLE_NAMES) == CATALOG_TABLE_COUNT
    assert tuple(streams) == tuple(files) == CATALOG_TABLE_NAMES
    for table_name, stream in streams.items():
        table = read_ipc(stream)
        assert_same_rows(files[table_name], table)
        assert sum(column.null_count for column in table.columns) == 0, table_name


@pytest.mark.parametrize("file_name", FILE_NAMES_WITH_MODEL)
def test_sample_model_survives_tmdl(file_name: str, library: BloodPbiLibrary, tmp_path: Path) -> None:
    """A project written from converted TMDL differs from its sample only in visuals.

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

    model_changes = [change for change in differences["changes"] if change["object_type"] != "visual"]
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
