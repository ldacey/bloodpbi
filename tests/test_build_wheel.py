"""Tests binary-only PEP 427 wheel packaging and uv installation for bloodpbi."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
BUILDER_PATH = REPOSITORY_ROOT / "tools" / "build_wheel.py"


def load_builder():
    """Loads tools/build_wheel.py as a module."""
    spec = importlib.util.spec_from_file_location("bloodpbi_build_wheel", BUILDER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_wheel_record(wheel_path: Path) -> list[str]:
    """Verifies every RECORD SHA-256 digest and byte size in a wheel archive.

    Args:
        wheel_path: Path to the generated wheel file.
    """
    with zipfile.ZipFile(wheel_path, "r") as archive:
        names = archive.namelist()
        record_names = [name for name in names if name.endswith(".dist-info/RECORD")]
        assert len(record_names) == 1
        record_name = record_names[0]
        record_rows = [
            line.split(",")
            for line in archive.read(record_name).decode("utf-8").splitlines()
            if line.strip()
        ]
        assert [row[0] for row in record_rows] == names

        for member_name, digest_field, size_field in record_rows:
            if member_name == record_name:
                assert digest_field == ""
                assert size_field == ""
                continue
            payload = archive.read(member_name)
            expected_digest = (
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=").decode("ascii")
            )
            assert digest_field == expected_digest
            assert size_field == str(len(payload))
        return names


def test_windows_wheel_layout_has_zero_python_files(tmp_path: Path) -> None:
    """Packs a Windows wheel with only the executable and PEP 427 metadata.

    Args:
        tmp_path: Temporary directory for output artifacts.
    """
    builder = load_builder()
    wheel_path = builder.build_wheel(
        version="v0.4.2",
        target="windows-x86_64",
        binary_bytes=b"MZ\x90\x00fake-pe-binary",
        license_bytes=(REPOSITORY_ROOT / "LICENSE").read_bytes(),
        readme_text=(REPOSITORY_ROOT / "README.md").read_text(encoding="utf-8"),
        output_directory=tmp_path,
    )

    assert wheel_path.name == "bloodpbi-0.4.2-py3-none-win_amd64.whl"
    names = verify_wheel_record(wheel_path)
    assert names == [
        "bloodpbi-0.4.2.data/scripts/bloodpbi.exe",
        "bloodpbi-0.4.2.dist-info/METADATA",
        "bloodpbi-0.4.2.dist-info/WHEEL",
        "bloodpbi-0.4.2.dist-info/licenses/LICENSE",
        "bloodpbi-0.4.2.dist-info/RECORD",
    ]
    assert not any(name.endswith(".py") for name in names)


def test_glibc_version_parser_detects_ceiling() -> None:
    """Parses GLIBC version strings from readelf output cleanly."""
    builder = load_builder()
    sample = "0x0020: Name: GLIBC_2.2.5\n0x0030: Name: GLIBC_2.34\n0x0040: Name: GLIBC_2.38\n"
    assert builder.extract_glibc_versions(sample) == [(2, 2, 5), (2, 34, 0), (2, 38, 0)]


def test_host_wheel_installs_and_runs_cli(command_line_path: Path, tmp_path: Path) -> None:
    """Builds a wheel from the compiled CLI binary and installs it into a fresh venv.

    Args:
        command_line_path: Compiled bloodpbi CLI path from conftest.
        tmp_path: Temporary directory for the built wheel and venv.
    """
    system_name = platform.system()
    machine_name = platform.machine().lower()
    if system_name == "Linux" and machine_name in {"x86_64", "amd64"}:
        target = "linux-x86_64"
    elif system_name == "Linux" and machine_name in {"aarch64", "arm64"}:
        target = "linux-arm64"
    elif system_name == "Darwin" and machine_name == "arm64":
        target = "macos-arm64"
    elif system_name == "Windows" and machine_name in {"amd64", "x86_64"}:
        target = "windows-x86_64"
    else:
        pytest.skip(f"No wheel target mapping for {system_name} {machine_name}")

    version_output = subprocess.run(
        [str(command_line_path), "--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    version = version_output.split()[-1]

    completed = subprocess.run(
        [
            sys.executable,
            str(BUILDER_PATH),
            "--version",
            version,
            "--target",
            target,
            "--binary",
            str(command_line_path),
            "--out-dir",
            str(tmp_path / "wheels"),
            "--license",
            str(REPOSITORY_ROOT / "LICENSE"),
            "--readme",
            str(REPOSITORY_ROOT / "README.md"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    wheel_path = Path(completed.stdout.strip())
    assert wheel_path.is_file()
    names = verify_wheel_record(wheel_path)
    assert not any(name.endswith(".py") for name in names)

    uv_binary = shutil.which("uv")
    if uv_binary is None:
        pytest.skip("uv is not installed on PATH")

    venv_directory = tmp_path / "venv"
    subprocess.run(
        [uv_binary, "venv", "--python", sys.executable, str(venv_directory)],
        check=True,
        capture_output=True,
        text=True,
    )
    venv_python = (
        venv_directory / "Scripts" / "python.exe"
        if system_name == "Windows"
        else venv_directory / "bin" / "python"
    )
    subprocess.run(
        [
            uv_binary,
            "pip",
            "install",
            "--python",
            str(venv_python),
            "--no-deps",
            "--offline",
            str(wheel_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    installed_binary = (
        venv_directory / "Scripts" / "bloodpbi.exe"
        if system_name == "Windows"
        else venv_directory / "bin" / "bloodpbi"
    )
    installed_version = subprocess.run(
        [str(installed_binary), "--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert installed_version == version_output
