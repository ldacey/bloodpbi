"""Builds and runs the external .NET Dax.Vpax reader oracle cached under .cache/vpax-oracle."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
ORACLE_SOURCE_DIR = REPO_ROOT / "tests" / "vpax_oracle"
ORACLE_CACHE_DIR = REPO_ROOT / ".cache" / "vpax-oracle"
ORACLE_OUTPUT_DIR = ORACLE_CACHE_DIR / "out"
ORACLE_DLL = ORACLE_OUTPUT_DIR / "VpaxOracle.dll"
ORACLE_STAMP = ORACLE_CACHE_DIR / "stamp.json"
DAX_VPAX_VERSION = "1.13.0"
DOCKER_SDK_IMAGE = "mcr.microsoft.com/dotnet/sdk:10.0"


def source_digest() -> str:
    """Computes a combined SHA-256 digest of the C# oracle template files."""
    digest = hashlib.sha256()
    for file_name in ("VpaxOracle.csproj", "Program.cs"):
        digest.update(file_name.encode("utf-8"))
        digest.update(b"\0")
        digest.update((ORACLE_SOURCE_DIR / file_name).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def is_oracle_current() -> bool:
    """Returns whether the cached VpaxOracle.dll matches the current template files and version."""
    if not ORACLE_DLL.is_file() or not ORACLE_STAMP.is_file():
        return False

    try:
        stamp = json.loads(ORACLE_STAMP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    return stamp.get("dax_vpax_version") == DAX_VPAX_VERSION and stamp.get("source_sha256") == source_digest()


def find_dotnet() -> str | None:
    """Returns the path to the host dotnet executable, if installed."""
    return shutil.which("dotnet")


def has_dotnet_sdk(dotnet_path: str) -> bool:
    """Returns whether the host dotnet installation provides at least one SDK.

    Args:
        dotnet_path: Path to the dotnet executable.
    """
    completed = subprocess.run(
        [dotnet_path, "--list-sdks"],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode == 0 and bool(completed.stdout.strip())


def stage_oracle_sources() -> Path:
    """Copies the oracle project sources into the gitignored cache directory for building."""
    stage_dir = ORACLE_CACHE_DIR / "src"
    stage_dir.mkdir(parents=True, exist_ok=True)
    for file_name in ("VpaxOracle.csproj", "Program.cs"):
        shutil.copyfile(ORACLE_SOURCE_DIR / file_name, stage_dir / file_name)
    return stage_dir


def build_with_host_sdk(dotnet_path: str, stage_dir: Path) -> None:
    """Publishes the oracle using the host .NET SDK into the cache output directory.

    Args:
        dotnet_path: Path to the dotnet executable.
        stage_dir: Staged project directory inside .cache/vpax-oracle.
    """
    ORACLE_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [
            dotnet_path,
            "publish",
            str(stage_dir / "VpaxOracle.csproj"),
            "-c",
            "Release",
            "-o",
            str(ORACLE_OUTPUT_DIR),
            "--nologo",
            "-v",
            "minimal",
        ],
        cwd=stage_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"dotnet publish failed:\n{completed.stdout}\n{completed.stderr}")


def build_with_docker_sdk() -> None:
    """Publishes the oracle inside the official .NET SDK Docker container into the cache output directory."""
    docker_path = shutil.which("docker")
    if docker_path is None:
        raise RuntimeError("No .NET SDK found on host and docker is unavailable to build the Dax.Vpax oracle.")

    ORACLE_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    nuget_dir = ORACLE_CACHE_DIR / "nuget"
    nuget_dir.mkdir(parents=True, exist_ok=True)
    command = [docker_path, "run", "--rm"]
    if hasattr(os, "getuid") and hasattr(os, "getgid"):
        command.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
    command.extend(
        [
            "-e",
            "HOME=/tmp",
            "-e",
            "DOTNET_CLI_HOME=/tmp",
            "-e",
            "DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1",
            "-e",
            "DOTNET_NOLOGO=1",
            "-e",
            "NUGET_PACKAGES=/work/nuget",
            "-v",
            f"{ORACLE_CACHE_DIR}:/work",
            DOCKER_SDK_IMAGE,
            "dotnet",
            "publish",
            "/work/src/VpaxOracle.csproj",
            "-c",
            "Release",
            "-o",
            "/work/out",
            "--nologo",
            "-v",
            "minimal",
        ]
    )
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise RuntimeError(f"docker dotnet publish failed:\n{completed.stdout}\n{completed.stderr}")


def build_vpax_oracle(force: bool = False) -> Path:
    """Builds the cached .NET Dax.Vpax oracle if missing or stale and returns its DLL path.

    Args:
        force: Rebuild even if the cached stamp matches.
    """
    if not force and is_oracle_current():
        return ORACLE_DLL

    dotnet_path = find_dotnet()
    if dotnet_path is None:
        raise RuntimeError("The host dotnet runtime is required to execute the Dax.Vpax oracle.")

    stage_dir = stage_oracle_sources()
    if has_dotnet_sdk(dotnet_path):
        build_with_host_sdk(dotnet_path, stage_dir)
    else:
        build_with_docker_sdk()

    if not ORACLE_DLL.is_file():
        raise RuntimeError(f"Expected built oracle at {ORACLE_DLL}")

    ORACLE_STAMP.write_text(
        json.dumps({"dax_vpax_version": DAX_VPAX_VERSION, "source_sha256": source_digest()}, indent=2) + "\n",
        encoding="utf-8",
    )
    return ORACLE_DLL


def inspect_vpax_files(paths: list[Path]) -> list[dict[str, Any]]:
    """Runs the cached Dax.Vpax oracle against one or more .vpax files and returns parsed JSON summaries.

    Args:
        paths: Paths to .vpax archives to import with VpaxTools.ImportVpax.
    """
    dotnet_path = find_dotnet()
    if dotnet_path is None:
        raise RuntimeError("The host dotnet runtime is not installed.")
    if not is_oracle_current():
        raise RuntimeError("The Dax.Vpax oracle is missing or stale; run just vpax-oracle.")

    completed = subprocess.run(
        [dotnet_path, str(ORACLE_DLL), *[str(path) for path in paths]],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"VpaxOracle exited with {completed.returncode}:\n{completed.stdout}\n{completed.stderr}")

    return json.loads(completed.stdout)


def main(argv: list[str]) -> int:
    """Builds or invokes the Dax.Vpax oracle from the command line.

    Args:
        argv: Command line arguments excluding the program name.
    """
    if not argv or argv[0] == "build":
        force = "--force" in argv[1:]
        dll_path = build_vpax_oracle(force=force)
        sys.stdout.write(f"{dll_path}\n")
        return 0

    if argv[0] == "inspect" and len(argv) >= 2:
        results = inspect_vpax_files([Path(item) for item in argv[1:]])
        sys.stdout.write(json.dumps(results, indent=2) + "\n")
        return 0

    sys.stderr.write("usage: vpax_oracle.py build [--force] | inspect <vpax-path> [...]\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
