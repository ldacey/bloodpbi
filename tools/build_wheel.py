"""Packages a prebuilt bloodpbi executable into a binary-only PEP 427 Python wheel."""

from __future__ import annotations

import argparse
import base64
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile

PACKAGE_NAME = "bloodpbi"
EXECUTABLE_STEM = "bloodpbi"
REPOSITORY_URL = "https://github.com/ldacey/bloodpbi"
PACKAGE_SUMMARY = (
    "Read, audit, convert, diff, and export Power BI files and projects without Power BI Desktop."
)
FIXED_ZIP_TIME = (2020, 2, 2, 0, 0, 0)
VERSION_PATTERN = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?$")
GLIBC_PATTERN = re.compile(r"GLIBC_([0-9]+)\.([0-9]+)(?:\.([0-9]+))?")

PLATFORM_TARGETS: dict[str, tuple[str, str, int]] = {
    "linux-x86_64": ("manylinux_2_34_x86_64", EXECUTABLE_STEM, 3),
    "linux-arm64": ("manylinux_2_34_aarch64", EXECUTABLE_STEM, 3),
    "macos-arm64": ("macosx_15_0_arm64", EXECUTABLE_STEM, 3),
    "windows-x86_64": ("win_amd64", f"{EXECUTABLE_STEM}.exe", 0),
}


def normalize_version(raw_version: str) -> str:
    """Strips an optional leading v and validates the PEP 440 release version.

    Args:
        raw_version: Version string such as 0.4.2 or v0.4.2.
    """
    normalized = raw_version.strip()
    if normalized.startswith("v"):
        normalized = normalized[1:]
    if not VERSION_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid wheel version: {raw_version!r}")
    return normalized


def parse_version_tuple(version_text: str) -> tuple[int, int, int]:
    """Parses a dotted numeric version string into a three-part integer tuple.

    Args:
        version_text: Dotted numeric version such as 2.34 or 2.2.5.
    """
    parts = [int(part) for part in version_text.split(".")]
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


def extract_glibc_versions(readelf_output: str) -> list[tuple[int, int, int]]:
    """Extracts sorted unique GLIBC version tuples from readelf version output.

    Args:
        readelf_output: Standard output from readelf --version-info.
    """
    found: set[tuple[int, int, int]] = set()
    for match in GLIBC_PATTERN.finditer(readelf_output):
        major = int(match.group(1))
        minor = int(match.group(2))
        patch = int(match.group(3) or 0)
        found.add((major, minor, patch))
    return sorted(found)


def verify_linux_glibc(binary_path: Path, max_glibc: str) -> None:
    """Verifies that a Linux ELF binary requires no GLIBC symbol newer than max_glibc.

    Args:
        binary_path: Path to the compiled Linux executable.
        max_glibc: Maximum allowed GLIBC version such as 2.34.
    """
    header = binary_path.read_bytes()[:4]
    if header != b"\x7fELF":
        raise ValueError(f"Expected Linux ELF executable at {binary_path}")

    completed = subprocess.run(
        ["readelf", "--version-info", str(binary_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    ceiling = parse_version_tuple(max_glibc)
    versions = extract_glibc_versions(completed.stdout)
    too_new = [version for version in versions if version > ceiling]
    if too_new:
        highest = ".".join(str(part) for part in too_new[-1])
        raise ValueError(f"{binary_path} requires GLIBC_{highest}, exceeding limit GLIBC_{max_glibc}")


def read_binary_from_archive(archive_path: Path, script_name: str) -> bytes:
    """Extracts the target executable bytes from a release tar.gz or zip archive.

    Args:
        archive_path: Path to the release archive.
        script_name: Expected executable filename inside the archive.
    """
    if archive_path.name.endswith(".tar.gz"):
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                if member.isfile() and Path(member.name).name == script_name:
                    extracted = archive.extractfile(member)
                    if extracted is not None:
                        return extracted.read()
        raise FileNotFoundError(f"Could not find {script_name} in {archive_path}")

    if archive_path.suffix == ".zip":
        with zipfile.ZipFile(archive_path, "r") as archive:
            for member_name in archive.namelist():
                if not member_name.endswith("/") and Path(member_name).name == script_name:
                    return archive.read(member_name)
        raise FileNotFoundError(f"Could not find {script_name} in {archive_path}")

    raise ValueError(f"Unsupported archive format: {archive_path}")


def format_metadata(version: str, readme_text: str) -> bytes:
    """Builds PEP 639 Core Metadata 2.4 content for the binary wheel.

    Args:
        version: Normalized PEP 440 version string.
        readme_text: UTF-8 Markdown README text used as the long description.
    """
    headers = [
        "Metadata-Version: 2.4",
        f"Name: {PACKAGE_NAME}",
        f"Version: {version}",
        f"Summary: {PACKAGE_SUMMARY}",
        "License-Expression: MIT",
        "License-File: LICENSE",
        f"Home-Page: {REPOSITORY_URL}",
        f"Project-URL: Repository, {REPOSITORY_URL}",
        f"Project-URL: Issues, {REPOSITORY_URL}/issues",
        "Requires-Python: >=3.8",
        "Classifier: Development Status :: 4 - Beta",
        "Classifier: Environment :: Console",
        "Classifier: Intended Audience :: Developers",
        "Classifier: Operating System :: MacOS",
        "Classifier: Operating System :: Microsoft :: Windows",
        "Classifier: Operating System :: POSIX :: Linux",
        "Classifier: Programming Language :: Python :: 3",
        "Description-Content-Type: text/markdown; charset=UTF-8; variant=GFM",
    ]
    body = "\n".join(headers) + "\n\n" + readme_text.lstrip("\ufeff")
    if not body.endswith("\n"):
        body += "\n"
    return body.encode("utf-8")


def format_wheel_file(platform_tag: str) -> bytes:
    """Builds PEP 427 WHEEL metadata for a platform-specific binary wheel.

    Args:
        platform_tag: Wheel platform tag such as manylinux_2_34_x86_64 or win_amd64.
    """
    lines = [
        "Wheel-Version: 1.0",
        f"Generator: {PACKAGE_NAME}-build-wheel",
        "Root-Is-Purelib: false",
        f"Tag: py3-none-{platform_tag}",
        "",
    ]
    return "\n".join(lines).encode("utf-8")


def format_record_line(member_path: str, payload: bytes) -> str:
    """Formats one PEP 427 RECORD line with a URL-safe base64 SHA-256 digest.

    Args:
        member_path: Archive-relative path inside the wheel.
        payload: Raw member bytes to hash and measure.
    """
    digest = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=").decode("ascii")
    return f"{member_path},sha256={digest},{len(payload)}"


def build_wheel(
    version: str,
    target: str,
    binary_bytes: bytes,
    license_bytes: bytes,
    readme_text: str,
    output_directory: Path,
    max_glibc: str = "2.34",
    check_glibc: bool = True,
) -> Path:
    """Writes one binary-only PEP 427 wheel to output_directory and returns its path.

    Args:
        version: Release version string such as 0.4.2 or v0.4.2.
        target: Target key from PLATFORM_TARGETS.
        binary_bytes: Compiled executable bytes.
        license_bytes: Raw LICENSE file bytes.
        readme_text: README Markdown text for package metadata.
        output_directory: Destination folder for the generated wheel file.
        max_glibc: Maximum permitted Linux GLIBC version.
        check_glibc: Whether to verify Linux ELF GLIBC symbol bounds with readelf.
    """
    normalized_version = normalize_version(version)
    if target not in PLATFORM_TARGETS:
        supported = ", ".join(sorted(PLATFORM_TARGETS))
        raise ValueError(f"Unsupported target {target!r}; expected one of: {supported}")
    if not binary_bytes:
        raise ValueError("Executable payload is empty")

    platform_tag, script_name, create_system = PLATFORM_TARGETS[target]

    if target.startswith("linux-") and check_glibc:
        with tempfile.TemporaryDirectory(prefix=f"{PACKAGE_NAME}-glibc-") as scratch_directory:
            staged_binary = Path(scratch_directory) / script_name
            staged_binary.write_bytes(binary_bytes)
            verify_linux_glibc(staged_binary, max_glibc)

    output_directory.mkdir(parents=True, exist_ok=True)
    distribution_prefix = f"{PACKAGE_NAME}-{normalized_version}"
    wheel_path = output_directory / f"{distribution_prefix}-py3-none-{platform_tag}.whl"

    members: list[tuple[str, bytes, int]] = [
        (f"{distribution_prefix}.data/scripts/{script_name}", binary_bytes, 0o100755),
        (f"{distribution_prefix}.dist-info/METADATA", format_metadata(normalized_version, readme_text), 0o100644),
        (f"{distribution_prefix}.dist-info/WHEEL", format_wheel_file(platform_tag), 0o100644),
        (f"{distribution_prefix}.dist-info/licenses/LICENSE", license_bytes, 0o100644),
    ]

    record_lines = [format_record_line(member_path, payload) for member_path, payload, _ in members]
    record_path = f"{distribution_prefix}.dist-info/RECORD"
    record_lines.append(f"{record_path},,")
    record_bytes = ("\n".join(record_lines) + "\n").encode("utf-8")
    members.append((record_path, record_bytes, 0o100644))

    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as wheel_archive:
        for member_path, payload, unix_mode in members:
            info = zipfile.ZipInfo(filename=member_path, date_time=FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = create_system
            info.external_attr = unix_mode << 16
            wheel_archive.writestr(info, payload)

    return wheel_path


def parse_arguments(argument_list: list[str] | None = None) -> argparse.Namespace:
    """Parses command-line options for the wheel builder.

    Args:
        argument_list: Optional explicit argument list, or None to read sys.argv.
    """
    parser = argparse.ArgumentParser(description=f"Build a binary-only PEP 427 wheel for {PACKAGE_NAME}.")
    parser.add_argument("--version", required=True, help="Release version such as 0.4.2 or v0.4.2.")
    parser.add_argument("--target", required=True, choices=sorted(PLATFORM_TARGETS), help="Release target platform.")
    source_group = parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--binary", type=Path, help="Path to the compiled executable.")
    source_group.add_argument("--archive", type=Path, help="Path to the release .tar.gz or .zip archive.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for the wheel file.")
    parser.add_argument("--license", type=Path, default=Path("LICENSE"), help="Path to the LICENSE file.")
    parser.add_argument("--readme", type=Path, default=Path("README.md"), help="Path to the README.md file.")
    parser.add_argument("--max-glibc", default="2.34", help="Maximum allowed Linux GLIBC version.")
    parser.add_argument("--skip-glibc-check", action="store_true", help="Skip readelf GLIBC verification.")
    return parser.parse_args(argument_list)


def main(argument_list: list[str] | None = None) -> int:
    """Builds the requested wheel and prints its output path to standard output.

    Args:
        argument_list: Optional explicit argument list, or None to read sys.argv.
    """
    arguments = parse_arguments(argument_list)
    _, script_name, _ = PLATFORM_TARGETS[arguments.target]

    if arguments.binary is not None:
        binary_bytes = arguments.binary.read_bytes()
    else:
        binary_bytes = read_binary_from_archive(arguments.archive, script_name)

    wheel_path = build_wheel(
        version=arguments.version,
        target=arguments.target,
        binary_bytes=binary_bytes,
        license_bytes=arguments.license.read_bytes(),
        readme_text=arguments.readme.read_text(encoding="utf-8"),
        output_directory=arguments.out_dir,
        max_glibc=arguments.max_glibc,
        check_glibc=not arguments.skip_glibc_check,
    )
    sys.stdout.write(f"{wheel_path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
