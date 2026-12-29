"""Shares built artifacts and binaries between the external judges."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import fixture_builders
import pytest
from cabi_harness import BUILD_DIRECTORY, BloodPbiLibrary


@pytest.fixture(scope="session")
def artifact_paths(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Writes one artifact of each container format, and a .pbit file without a broken visual.

    Args:
        tmp_path_factory: The pytest factory for shared folders.
    """
    directory = tmp_path_factory.mktemp("artifacts")
    fixture_builders.write_files(directory / "project", fixture_builders.build_pbip_files())
    fixture_builders.write_files(directory / "Sales.Dataflow", fixture_builders.build_dataflow_gen2_files())
    fixture_builders.write_files(
        directory,
        {
            "Sales.pbix": fixture_builders.build_pbix(),
            "Sales.pbit": fixture_builders.build_pbit(),
            "Healthy.pbit": fixture_builders.build_pbit(has_broken_visual=False),
            "model.json": fixture_builders.build_dataflow_model_json(),
        },
    )
    return {
        "pbix": directory / "Sales.pbix",
        "pbit": directory / "Sales.pbit",
        "pbip": directory / "project" / "Sales.pbip",
        "healthy": directory / "Healthy.pbit",
        "dataflow": directory / "model.json",
        "dataflow_gen2": directory / "Sales.Dataflow",
    }


@pytest.fixture(scope="session")
def library() -> Iterator[BloodPbiLibrary]:
    """Opens the shared library, or skips the test when none is built."""
    try:
        open_library = BloodPbiLibrary()
    except FileNotFoundError as error:
        pytest.skip(str(error))

    with open_library:
        yield open_library


@pytest.fixture(scope="session")
def command_line_path() -> Path:
    """Finds the command line program, or skips the test when it is not built."""
    program_path = BUILD_DIRECTORY / ("bloodpbi.exe" if sys.platform == "win32" else "bloodpbi")
    if not program_path.is_file():
        pytest.skip("Run just cli to build the command line program.")
    return program_path


@pytest.fixture(scope="session")
def webassembly_path() -> Path:
    """Builds the WebAssembly module, or finds an earlier build when blood is not installed."""
    module_path = BUILD_DIRECTORY / "bloodpbi.wasm"
    blood_path = shutil.which("blood")
    if blood_path is not None:
        BUILD_DIRECTORY.mkdir(exist_ok=True)
        subprocess.run(
            [
                blood_path,
                "build",
                "bloodpbi.cabi",
                "--target",
                "wasm32-unknown-unknown",
                "--emit",
                "cdylib",
                "-o",
                str(module_path),
            ],
            cwd=BUILD_DIRECTORY.parent,
            check=True,
            capture_output=True,
        )
    if not module_path.is_file():
        pytest.skip("Run just wasm to build the WebAssembly module.")
    return module_path
