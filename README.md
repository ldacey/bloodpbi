# bloodpbi

`bloodpbi` reads Power BI files, project folders, Tabular Editor folders, VertiPaq Analyzer `.vpax` archives, Paginated Reports (`.rdl`), and Dataflows on Linux, macOS, and Windows without Power BI Desktop. Use it to export embedded tables and model metadata to Parquet or Apache Arrow for DuckDB and Polars, check reports for broken visual references and unused columns, extract Power Query M, DAX, SQL, and MDX formulas, convert models bidirectionally between TMDL and `model.bim`, export row-free `.vpax` storage metrics, rewrite PBIR report references losslessly, and diff two versions of a report.

## Install

Download a prebuilt archive from [GitHub Releases](https://github.com/ldacey/bloodpbi/releases) and extract `bloodpbi` onto `PATH` (no Blood or Python toolchain required):

| Platform | Archive | CLI install command |
|---|---|---|
| Linux x86_64 | `bloodpbi-linux-x86_64.tar.gz` | `curl -fsSL https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-linux-x86_64.tar.gz \| tar -xz -C ~/.local/bin bloodpbi` |
| Linux arm64 | `bloodpbi-linux-arm64.tar.gz` | `curl -fsSL https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-linux-arm64.tar.gz \| tar -xz -C ~/.local/bin bloodpbi` |
| macOS Apple Silicon | `bloodpbi-macos-arm64.tar.gz` | `curl -fsSL https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-macos-arm64.tar.gz \| tar -xz -C ~/.local/bin bloodpbi` |
| Windows x86_64 | `bloodpbi-windows-x86_64.zip` | `Invoke-WebRequest https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-windows-x86_64.zip -OutFile $env:TEMP\bloodpbi.zip; Expand-Archive $env:TEMP\bloodpbi.zip "$env:LOCALAPPDATA\Programs\bloodpbi" -Force` |

On Linux and macOS, create `~/.local/bin` and ensure it is on `PATH`:

```bash
mkdir -p ~/.local/bin && export PATH="$HOME/.local/bin:$PATH"
```

On Windows (PowerShell), add `%LOCALAPPDATA%\Programs\bloodpbi` to `PATH` for the current session and your user profile:

```powershell
$dir = "$env:LOCALAPPDATA\Programs\bloodpbi"; $env:PATH = "$dir;$env:PATH"
[Environment]::SetEnvironmentVariable('Path', "$dir;" + [Environment]::GetEnvironmentVariable('Path', 'User'), 'User')
```

You can also [build from source](#build-from-source) with `just install`.

## CLI Usage

Twelve MIT-licensed `.pbix` sample files live under `fixtures/mit-samples/`.

```bash
bloodpbi inspect Sales.pbix
bloodpbi audit --fail-on-error Sales.pbix
bloodpbi audit --jsonl Sales.pbip
bloodpbi export-table --table FactSales --out fact_sales.parquet Sales.pbix
bloodpbi export-table --table FactSales --column OrderDate --column Amount --out - Sales.pbix > fact_sales.ipc
bloodpbi export-tables --out-dir tables/ --format parquet Sales.pbix
bloodpbi export-catalog --out-dir catalog/ --format parquet Sales.pbix
bloodpbi expressions Sales.pbix | bloodglot batch --to duckdb > compiled.jsonl
bloodpbi convert-tmdl --out-dir Sales.SemanticModel/ Sales.pbix
bloodpbi convert-bim --out model.bim Sales.SemanticModel/
bloodpbi export-vpax --out Sales.vpax Sales.pbix
bloodpbi rewrite-report --map remap.json --out-dir Refactored.Report/ Sales.Report/
bloodpbi diff Before.pbix After.pbip
```

Audit a report as JSON Lines (`--fail-on-error` exits with status `1` when any `error` finding is present):

```bash
$ bloodpbi audit --jsonl fixtures/mit-samples/rls_sample_report.pbix | head -n 3
{"artifact_name":"rls_sample_report.pbix","rule_id":"broken-visual-ref","severity":"error","category":"reference","object_type":"measure","object_name":"_Measures[Product Code Above Average Sales Conditional Format]","path":"report/pages/485a09413c81a8a6d26e/visuals/54afa2b00acc5a91a970","wasted_bytes":0,"message":"Visual '54afa2b00acc5a91a970' reads _Measures[Product Code Above Average Sales Conditional Format], but the model has no such measure."}
{"artifact_name":"rls_sample_report.pbix","rule_id":"inactive-relationship","severity":"info","category":"relationship","object_type":"relationship","object_name":"Reviews[ProductID] -> Products[ProductID]","path":"relationships/AutoDetected_35c5e69a-e007-4995-a9a4-2fd66ffa4b11","wasted_bytes":0,"message":"The relationship Reviews[ProductID] -> Products[ProductID] is inactive and applies only where DAX calls USERELATIONSHIP."}
{"artifact_name":"rls_sample_report.pbix","rule_id":"rls-empty-role","severity":"warning","category":"security","object_type":"role","object_name":"Management","path":"roles/Management","wasted_bytes":0,"message":"Role 'Management' filters no table and hides no object, so its members read every row."}
```

Export all 13 metadata and audit catalog tables to Parquet:

```bash
$ bloodpbi export-catalog --out-dir catalog/ fixtures/mit-samples/rls_sample_report.pbix
catalog/tables.parquet
catalog/columns.parquet
catalog/measures.parquet
catalog/relationships.parquet
catalog/partitions.parquet
catalog/roles.parquet
catalog/mashup_queries.parquet
catalog/pages.parquet
catalog/visuals.parquet
catalog/field_refs.parquet
catalog/storage_footprints.parquet
catalog/audit_findings.parquet
catalog/expressions.parquet
```

Extract M, DAX, SQL, and MDX formulas as JSON Lines:

```bash
$ bloodpbi expressions fixtures/mit-samples/rls_sample_report.pbix | grep '"kind":"measure"' | head -n 1
{"id":"measure-e1ebf6508755db506d45e7b945d91991","source_lang":"dax","mode":"expr","is_mode_decided":true,"kind":"measure","table":"_Measures","name":"Total Sales","path":"tables/_Measures/measures/Total Sales","expression":"SUM(Sales[Amount])","text":"SUM(Sales[Amount])"}
```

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

Measured across two real XPress9 VertiPaq star-schema `.pbix` archives (`NYCTaxi_38M.pbix` with `38,311,615` rows across `7` tables, and `Weather_22M.pbix` with `21,704,290` rows across `6` tables), the 11 committed MIT sample `.pbix` files (`891,795` rows across `91` tables), and a `10 GiB` ZIP64 `.pbix` archive on an AMD Ryzen 7 9800X3D Linux machine (`just bench-large` and `just bench`):

| Workload | `bloodpbi` | `pbixray` `0.15.6` |
|---|---|---|
| Export all `38.3M` rows (`NYCTaxi_38M.pbix`, `292.34 MB`) | `4.85 s` DuckDB / `5.60 s` PyArrow / `5.75 s` Polars / `9.85 s` Zstd Parquet | `32.65 s` PyArrow / `35.10 s` pandas / `35.89 s` Zstd Parquet |
| Project 1 or 2 columns on `38.31M`-row `FactTrips` | `1.56 s` (1 col, `21.18x`) / `1.76 s` (2 cols, `17.05x`) to Polars | `33.11 s` (1 col) / `30.07 s` (2 cols) |
| Peak memory on `38.3M`-row `NYCTaxi_38M.pbix` | `94.5 MiB` (`inspect`) / `122.2 MiB` (1-col Parquet) / `571.6 MiB` (all Parquet) | `12,716.0 MiB` (`12.42 GiB`, `get_table`) |
| Export all `21.7M` rows (`Weather_22M.pbix`, `345.64 MB`) | `3.88 s` Polars / `4.49 s` DuckDB / `4.68 s` PyArrow / `9.56 s` Zstd Parquet | `13.42 s` pandas / `16.01 s` PyArrow / `19.86 s` Zstd Parquet |
| Project 1 or 2 columns on `21.68M`-row `FactWeather` | `1.11 s` (1 col, `11.04x`) / `1.16 s` (2 cols, `10.48x`) to Polars | `12.25 s` (1 col) / `12.11 s` (2 cols) |
| Peak memory on `21.7M`-row `Weather_22M.pbix` | `86.3 MiB` (`inspect`) / `135.0 MiB` (1-col Parquet) / `586.6 MiB` (all Parquet) | `6,532.5 MiB` (`6.38 GiB`, `get_table`) |
| CI corpus: read all `91` sample tables (`891,795` rows, `11` `.pbix` files) | `142.1 ms` PyArrow / `154.8 ms` Polars (`99.2` to `110.6 MiB` RSS) | `1,317.8 ms` PyArrow / `881.2 ms` pandas (`300.3 MiB` RSS) |
| Stream a `10 GiB` `.pbix` archive under a `512 MiB` memory limit | `22.6` to `22.7 MiB` CLI peak memory (`0.9` to `26.0 ms`) | `MemoryError` (unless `on_disk=True` writes a `10 GiB` temp file) |

Full methodology, column-projection timings, and trade-offs (including when `pip install pbixray` is simpler) are in [docs/benchmarks-and-pbixray.md](docs/benchmarks-and-pbixray.md).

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
