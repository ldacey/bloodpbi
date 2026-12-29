"""Measures the peak memory of one export in a process of its own and writes it to standard output as JSON."""

from __future__ import annotations

import hashlib
import json
import resource
import subprocess
import sys
from pathlib import Path

from cabi_harness import BloodPbiLibrary, TableStream

KIBIBYTE = 1024


def read_peak_bytes() -> int:
    """Reads the largest resident size that this process ever had."""
    status = Path("/proc/self/status").read_text(encoding="ascii")
    peak_line = next(line for line in status.splitlines() if line.startswith("VmHWM:"))
    return int(peak_line.split()[1]) * KIBIBYTE


def measure_program(command: list[str]) -> dict[str, int]:
    """Runs a program without keeping its output and gives its status and peak size.

    Args:
        command: The program and its arguments.
    """
    result = subprocess.run(command, stdout=subprocess.DEVNULL, check=False)
    peak_kibibytes = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return {"status": result.returncode, "peak_bytes": peak_kibibytes * KIBIBYTE}


def measure_stream(source_path: str, table_name: str, stream_format: str) -> dict[str, int | str]:
    """Streams a table of a mapped file and gives the peak size and a digest of the chunks.

    Args:
        source_path: The .pbix file.
        table_name: The table to stream.
        stream_format: The content of the chunks.
    """
    digest = hashlib.sha256()
    with BloodPbiLibrary() as library:
        first_peak_bytes = read_peak_bytes()
        with TableStream(library, source_path, table_name, stream_format=stream_format) as stream:
            for chunk in stream:
                digest.update(chunk)
            row_count = stream.row_count

    peak_bytes = read_peak_bytes()
    return {
        "row_count": row_count,
        "digest": digest.hexdigest(),
        "peak_bytes": peak_bytes,
        "added_bytes": peak_bytes - first_peak_bytes,
    }


if __name__ == "__main__":
    mode, *mode_arguments = sys.argv[1:]
    measurement = measure_program(mode_arguments) if mode == "program" else measure_stream(*mode_arguments)
    sys.stdout.write(json.dumps(measurement))
