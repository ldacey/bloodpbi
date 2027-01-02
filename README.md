# bloodpbi

Read, audit, convert, diff, and export Power BI files (`.pbix`, `.pbit`, `.pbip`, `.vpax`, `.rdl`, TMDL, `model.bim`, and Dataflows) on Linux, macOS, and Windows without Power BI Desktop.

- **Export tables and metadata**: Stream embedded VertiPaq tables and 13 metadata catalog tables to Parquet V2 or Apache Arrow for DuckDB and Polars, with column projection and bounded memory on multi-gigabyte `.pbix` files.
- **Audit models and reports**: Catch broken visual and DAX references, unused columns and measures, relationship problems, empty RLS roles, and VertiPaq storage bloat.
- **Extract expressions**: Dump Power Query M, DAX, SQL, and MDX formulas as JSON Lines or Parquet.
- **Convert and share metrics**: Round-trip models between TMDL, `model.bim`, and Tabular Editor folders, or export row-free `.vpax` files for DAX Studio and Bravo.
- **Diff and rewrite**: Compare semantic models and reports across formats, and rewrite PBIR report bindings losslessly.

## Install

Install the prebuilt `bloodpbi` CLI binary from [PyPI](https://pypi.org/project/bloodpbi/) with `uv` or `pip` (Linux x86_64/arm64, macOS Apple Silicon, and Windows x86_64; zero Python runtime dependencies):

```bash
uv tool install bloodpbi
```

Run once without installing globally, or add the binary to a Python project environment:

```bash
uvx bloodpbi inspect Sales.pbix
uv add bloodpbi   # or: pip install bloodpbi
```

Or download a standalone archive from [GitHub Releases](https://github.com/ldacey/bloodpbi/releases) (no Blood or Python toolchain required; archives also include `libbloodpbi`, `bloodpbi.h`, and `bloodpbi.wasm`):

| Platform | Archive | CLI install command |
|---|---|---|
| Linux x86_64 | `bloodpbi-linux-x86_64.tar.gz` | `curl -fsSL https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-linux-x86_64.tar.gz \| tar -xz -C ~/.local/bin bloodpbi` |
| Linux arm64 | `bloodpbi-linux-arm64.tar.gz` | `curl -fsSL https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-linux-arm64.tar.gz \| tar -xz -C ~/.local/bin bloodpbi` |
| macOS Apple Silicon | `bloodpbi-macos-arm64.tar.gz` | `curl -fsSL https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-macos-arm64.tar.gz \| tar -xz -C ~/.local/bin bloodpbi` |
| Windows x86_64 | `bloodpbi-windows-x86_64.zip` | `Invoke-WebRequest https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-windows-x86_64.zip -OutFile $env:TEMP\bloodpbi.zip; Expand-Archive $env:TEMP\bloodpbi.zip "$env:LOCALAPPDATA\Programs\bloodpbi" -Force` |

See [Getting Started](docs/getting-started.md#install) for `PATH` setup or [Build from Source](#build-from-source) to compile with `just install`.

## CLI Usage

Twelve MIT-licensed `.pbix` sample files live under `fixtures/mit-samples/`.

```bash
# Inspect and audit
bloodpbi inspect Sales.pbix
bloodpbi audit --fail-on-error Sales.pbix
bloodpbi audit --jsonl Sales.pbip

# Export data tables and 13-table metadata catalog
bloodpbi export-table --table FactSales --out fact_sales.parquet Sales.pbix
bloodpbi export-table --table FactSales --column OrderDate --column Amount --out - Sales.pbix > fact_sales.ipc
bloodpbi export-tables --out-dir tables/ --format parquet Sales.pbix
bloodpbi export-catalog --out-dir catalog/ --format parquet Sales.pbix
bloodpbi expressions Sales.pbix | bloodglot batch --to duckdb > compiled.jsonl

# Convert, share metrics, rewrite, and diff
bloodpbi convert-tmdl --out-dir Sales.SemanticModel/ Sales.pbix
bloodpbi convert-bim --out model.bim Sales.SemanticModel/
bloodpbi export-vpax --out Sales.vpax Sales.pbix
bloodpbi rewrite-report --map remap.json --out-dir Refactored.Report/ Sales.Report/
bloodpbi diff Before.pbix After.pbip
```

Example audit check (`--fail-on-error` exits with status `1` when any `error` finding is present):

```bash
$ bloodpbi audit --jsonl fixtures/mit-samples/rls_sample_report.pbix \
  | jq -c '{rule_id, severity, object_name}' | head -n 3
{"rule_id":"broken-visual-ref","severity":"error","object_name":"_Measures[Product Code Above Average Sales Conditional Format]"}
{"rule_id":"inactive-relationship","severity":"info","object_name":"Reviews[ProductID] -> Products[ProductID]"}
{"rule_id":"rls-empty-role","severity":"warning","object_name":"Management"}
```

`bloodpbi export-catalog --out-dir catalog/ Report.pbix` writes 13 Parquet tables (`tables`, `columns`, `measures`, `relationships`, `partitions`, `roles`, `mashup_queries`, `pages`, `visuals`, `field_refs`, `storage_footprints`, `audit_findings`, and `expressions`). See [Getting Started](docs/getting-started.md) for walkthroughs of every subcommand.

## DuckDB and Polars

Export any table from a `.pbix` file to Parquet and query it directly in DuckDB or Polars, or pass `--column` to decode only the columns your query needs:

```bash
bloodpbi export-table \
  --table Sales \
  --column OrderDateKey \
  --column SalesTerritoryKey \
  --column "Sales Amount" \
  --out sales.parquet \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix

duckdb -c "SELECT SalesTerritoryKey, SUM(\"Sales Amount\") AS total_sales FROM read_parquet('sales.parquet') GROUP BY 1 ORDER BY 2 DESC;"
```

To skip writing files on disk in Python, stream `--out -` straight into `polars.read_ipc_stream`:

```python
import subprocess
from pathlib import Path

import polars


def read_pbix_table(pbix_path: Path, table_name: str) -> polars.DataFrame:
    """Streams one table from a .pbix file directly into a Polars DataFrame.

    Args:
        pbix_path: Path to the .pbix file.
        table_name: Name of the table to read.
    """
    completed = subprocess.run(
        ["bloodpbi", "export-table", "--table", table_name, "--out", "-", str(pbix_path)],
        capture_output=True,
        check=True,
    )

    return polars.read_ipc_stream(completed.stdout)
```

See [docs/duckdb-and-polars.md](docs/duckdb-and-polars.md) for multi-report Parquet catalog queries covering unused column bytes, physical `VALUE` versus `HASH` encoding and segment RLE metrics, measure-to-visual lineage, and row-level security filters.

## Tabular Editor and DAX Studio

Extract a standalone `model.bim` from any `.pbix`, `.pbit`, `.abf`, or `.vpax` file so you can open it offline in Tabular Editor 2 or 3 without a running Power BI Desktop or Analysis Services instance:

```bash
bloodpbi convert-bim --out model.bim fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

Or audit, compile, and diff a Git-tracked Tabular Editor `Save to Folder` (`database.json`) or `.pbip` `definition/*.tmdl` directory in CI:

```bash
bloodpbi audit --fail-on-error Sales.SemanticModel/
bloodpbi convert-bim --out deploy/model.bim Sales.SemanticModel/
bloodpbi diff fixtures/mit-samples/Adventure_Works_DW_2020.pbix deploy/model.bim
```

Round-trips across `model.bim`, Tabular Editor `Save to Folder`, and `definition/*.tmdl` preserve calculation groups, field parameters, incremental refresh policies, data sources, perspectives, culture translations, annotations, and DAX user-defined functions.

To share VertiPaq storage sizes and column compression metrics without exposing confidential table rows, export a row-free `.vpax` archive (roughly 27 KB on `Adventure_Works_DW_2020.pbix`):

```bash
bloodpbi export-vpax --out AdventureWorks.vpax fixtures/mit-samples/Adventure_Works_DW_2020.pbix
bloodpbi export-catalog --out-dir catalog/ fixtures/mit-samples/Adventure_Works_DW_2020.pbix

duckdb -c "
SELECT table_name, column_name, encoding_hint, physical_encoding,
       segment_count, max_bit_width, packed_row_count, rle_row_count, total_bytes
FROM read_parquet('catalog/storage_footprints.parquet')
WHERE column_name <> '' AND table_name = 'Product'
ORDER BY total_bytes DESC LIMIT 8;
"
```

Open `AdventureWorks.vpax` in DAX Studio (`Advanced -> Import Metrics`) or Bravo (`Analyze Model`), or pass `.vpax` snapshots back into `bloodpbi inspect`, `bloodpbi export-catalog`, and `bloodpbi diff` to compare storage growth over time.

## Supported Formats

`bloodpbi` detects the input format automatically from the file or folder:

- **Power BI Desktop reports (`.pbix`)**: embedded data tables, semantic model, report visuals (legacy `Report/Layout` and PBIR), and Power Query M definitions, including multi-gigabyte ZIP64 files up to 64 GiB.
- **Power BI templates (`.pbit`)**: `DataModelSchema` JSON, report visuals, and Power Query M queries.
- **Power BI Projects (`.pbip`)**: Git-tracked `definition/*.tmdl`, `model.bim`, or Tabular Editor `database.json` semantic models paired with PBIR `visual.json` or `report.json` report folders.
- **Power BI Paginated Reports (`.rdl`)**: datasources, datasets, SQL / DAX / MDX queries, report parameters, page and visual layout, and broken field reference checks.
- **Power BI and Fabric Dataflows**: Gen1 `model.json` schemas and queries, Gen2 `*.Dataflow` folders (`mashup.pq` and `queryMetadata.json`), and standalone `.pq` files.
- **Standalone tabular files**: `model.bim`, Tabular Editor `SaveToFolder` (`database.json`) directories, `definition/*.tmdl` folders, VertiPaq Analyzer `.vpax` archives, `DataMashup` packages, Analysis Services `.abf` backups, and `metadata.sqlitedb` catalogs.

## Benchmarks vs `pbixray`

Measured on an AMD Ryzen 7 9800X3D Linux machine (`just bench-large` and `just bench`) against [`pbixray`](https://github.com/Hugoberry/pbixray) `0.15.6`:

| Workload | `bloodpbi` | `pbixray` `0.15.6` | Result |
|---|---:|---:|---:|
| Export `38.3M` rows (`NYCTaxi_38M.pbix`) to Arrow / DuckDB | `4.85 s` | `32.65 s` | `6.73x` faster |
| Export `38.3M` rows (`NYCTaxi_38M.pbix`) to Zstd Parquet | `9.85 s` | `35.89 s` | `3.65x` faster |
| Project 1 column on `38.3M`-row `FactTrips` | `1.56 s` | `33.11 s` | `21.18x` faster |
| Peak memory on `38.3M` rows (all Parquet / `inspect`) | `571.6 MiB` / `94.5 MiB` | `12,716.0 MiB` | `22x` to `135x` lower |
| Export `21.7M` rows (`Weather_22M.pbix`) to Arrow / Polars | `3.88 s` | `16.01 s` | `4.13x` faster |
| Project 1 column on `21.7M`-row `FactWeather` | `1.11 s` | `12.25 s` | `11.04x` faster |
| Peak memory on `21.7M` rows (all Parquet / `inspect`) | `586.6 MiB` / `86.3 MiB` | `6,532.5 MiB` | `11x` to `76x` lower |
| CI corpus: `91` sample tables (`891,795` rows, `11` `.pbix`) | `142.1 ms` | `1,317.8 ms` | `9.27x` faster |
| Stream `10 GiB` ZIP64 `.pbix` under `512 MiB` RAM cap | `22.6 MiB` | `MemoryError` | Bounded memory |

Full breakdowns, methodology, and trade-offs (including when `pbixray`'s in-process pandas API is simpler) are in [docs/benchmarks-and-pbixray.md](docs/benchmarks-and-pbixray.md).

## Build from Source

Building from source requires [Blood](https://github.com/anomalyco/blood/releases) (`v0.0.30`), Clang 16 or newer (Clang 18+ or Apple Clang 17+ on Linux arm64 and macOS arm64), and `just` (plus optional `uv` and Node.js to run the external Python and WebAssembly test suites):

```bash
curl -fsSL https://raw.githubusercontent.com/anomalyco/blood/HEAD/tools/install/install.sh | sh
export PATH="$HOME/.blood/bin:$PATH"

just install
just check
```

`just install` builds release targets and copies `bloodpbi` into `~/.local/bin` (override with `PREFIX=/custom/dir just install`). Each release archive and `just release` build also produces `libbloodpbi.so` (`libbloodpbi.dylib` on macOS, `bloodpbi.dll` on Windows), `bloodpbi.h`, and `bloodpbi.wasm` for embedding in C, Rust, Node.js, or browsers (see [docs/cabi-and-wasm.md](docs/cabi-and-wasm.md)).

## Documentation

| Guide | Contents |
|---|---|
| [Getting Started](docs/getting-started.md) | Install options, runnable CLI walkthroughs (including Tabular Editor and DAX Studio workflows), flags, exit codes, and supported file types |
| [DuckDB and Polars](docs/duckdb-and-polars.md) | Exporting Parquet and Arrow IPC streams, `--out -` Python pipes, and SQL/Polars queries for storage bloat, physical VertiPaq encoding, visual lineage, and RLS |
| [Catalog and Audit Reference](docs/catalog-and-audit-reference.md) | Column schemas for all 13 catalog tables, data type mappings, the 14 audit rules, expression IDs, and diff rules |
| [Benchmarks vs `pbixray`](docs/benchmarks-and-pbixray.md) | Row-by-row parity checks, speed, column projection, memory usage, and feature comparison with `pbixray` |
| [C Library and WebAssembly](docs/cabi-and-wasm.md) | Embedding `libbloodpbi` (`ctypes`, `ArrowArrayStream`, C11) and `bloodpbi.wasm` (Node.js and browsers) |
| [Architecture](docs/architecture.md) | Internal package layout, Blood capability boundaries, streaming decoders, and clean-room license notes |
| [Agent Skill](skills/bloodpbi/SKILL.md) | Step-by-step workflow guide for coding agents inspecting, auditing, and querying Power BI estates |
| [Contributing](CONTRIBUTING.md) | Test gate, licensing rules, branch workflow, and commit conventions |

## License

`bloodpbi` is released under the MIT License (`LICENSE`). External specifications and clean-room boundaries are recorded in `docs/license_audit.json`.
