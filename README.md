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

On Linux and macOS, make sure `~/.local/bin` exists and is on `PATH` (`mkdir -p ~/.local/bin && export PATH="$HOME/.local/bin:$PATH"`). On Windows, add `$env:LOCALAPPDATA\Programs\bloodpbi` to user `PATH`. You can also [build from source](#build-from-source) with `just install`.

## CLI Usage

The repository includes twelve MIT-licensed `.pbix` sample files under `fixtures/mit-samples/` that work with every command below.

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

- `inspect` prints the semantic model, report pages and visuals, Power Query definitions, and table storage sizes as JSON.
- `audit` checks 14 model, DAX formula, visual, relationship, row-level security, and storage rules (`--fail-on-error` exits with status `1` when any broken reference or error-level finding is found).
- `export-table` and `export-tables` write embedded table rows to Parquet or Arrow IPC files, or stream Arrow IPC to standard output when `--out -` is passed.
- `export-catalog` writes 13 flat metadata and audit tables (`tables`, `columns`, `measures`, `relationships`, `partitions`, `roles`, `mashup_queries`, `pages`, `visuals`, `field_refs`, `storage_footprints`, `audit_findings`, and `expressions`) as Parquet or Arrow IPC files.
- `expressions` extracts every Power Query M, DAX, native SQL, and MDX formula as JSON Lines ready to pipe into `bloodglot batch`.
- `convert-tmdl` and `convert-bim` convert semantic models bidirectionally between `.pbix`, `.pbit`, `.pbip`, `definition/*.tmdl`, Tabular Editor `database.json` folders, and `model.bim`, `export-vpax` writes row-free `.vpax` archives (`DaxModel.json`, `DaxVpaView.json`, and `Model.bim`) offline, `rewrite-report` applies a JSON table, field, and `dataset_reference` remap to PBIR report folders (`--out-dir` or `--in-place`) for verification with `bloodpbi audit --fail-on-error`, and `diff` compares models, report pages and visuals, and storage sizes across any two supported formats.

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

`convert-bim`, `convert-tmdl`, and `SaveToFolder` assembly preserve TOM authoring metadata across round-trips, including calculation group precedence and selection expressions, Field Parameter `groupByColumns` and `ParameterMetadata` extended properties, legacy and structured `dataSources`, incremental refresh `refreshPolicy` and `policyRange` partitions, perspectives, culture translations, annotations, and DAX user-defined functions.

To share VertiPaq storage sizes and physical compression metrics without exposing confidential table rows, export a row-free `.vpax` archive (`DaxModel.json`, `DaxVpaView.json`, and `Model.bim`, roughly 27 KB on `Adventure_Works_DW_2020.pbix`):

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

The archive follows the `Dax.Vpax` layout that DAX Studio (`Advanced -> Import Metrics`) and Bravo (`Analyze Model`) import. The differential test suite imports exported `.vpax` archives directly with upstream `Dax.Vpax` (`VpaxTools.ImportVpax`, `Dax.Metadata`, `Dax.ViewVpaExport`, and `Microsoft.AnalysisServices.Tabular.JsonSerializer`) and compares every model object and byte footprint against `bloodpbi inspect`. Pass `.vpax` archives back into `bloodpbi inspect`, `bloodpbi export-catalog`, and `bloodpbi diff` to compare storage snapshots over time.

## Supported Formats

`bloodpbi` detects the input format automatically from the file or folder:

- **Power BI Desktop reports (`.pbix`)**: embedded data tables, semantic model, report visuals (legacy `Report/Layout` and PBIR), and Power Query M definitions, including multi-gigabyte ZIP64 files up to 64 GiB.
- **Power BI templates (`.pbit`)**: `DataModelSchema` JSON, report visuals, and Power Query M queries.
- **Power BI Projects (`.pbip`)**: Git-tracked `definition/*.tmdl`, `model.bim`, or Tabular Editor `database.json` semantic models paired with PBIR `visual.json` or `report.json` report folders.
- **Power BI Paginated Reports (`.rdl`)**: `[MS-RDL]` XML datasources, datasets, T-SQL / `EVALUATE` DAX / MDX query extraction, report parameters, 96-DPI visual layout, and `Fields!` audit and lineage.
- **Power BI and Fabric Dataflows**: Gen1 `model.json` schemas and queries, Gen2 `*.Dataflow` folders (`mashup.pq` and `queryMetadata.json`), and standalone `.pq` files.
- **Standalone tabular files**: `model.bim`, Tabular Editor `SaveToFolder` (`database.json`) directories, `definition/*.tmdl` folders, VertiPaq Analyzer `.vpax` archives, `DataMashup` packages, Analysis Services `.abf` backups, and `metadata.sqlitedb` catalogs.

## Benchmarks vs `pbixray`

Measured across the 11 model-bearing sample `.pbix` files (`91` tables, `891,795` rows, `26.61` MB on disk) and a 10 GiB `.pbix` archive on an AMD Ryzen 7 9800X3D Linux machine (`just bench`):

| Workload | `bloodpbi` | `pbixray` `0.15.6` |
|---|---|---|
| Read metadata across 11 `.pbix` files | `120.4 ms` (JSON) / `123.3 ms` (13-table catalog) / `138.9 ms` (CLI) | `181.6 ms` (9 metadata properties) |
| Read all 91 tables (`891,795` rows) into Arrow / Polars | `148.5 ms` to PyArrow / `155.9 ms` to Polars | `1,266.0 ms` to PyArrow (`869.3 ms` to pandas) |
| Read `Adventure_Works_DW_2020.pbix` `Sales` (`121,253` rows, 16 cols) | `38.2 ms` to Polars (`33.5 ms` reading 1 column) | `318.5 ms` to pandas |
| Peak memory across all 91 sample tables | `95.1 MiB` to `115.5 MiB` | `301.9 MiB` |
| Stream a 10 GiB `.pbix` archive under a 512 MiB memory limit | `22.5` to `22.8 MiB` CLI peak memory (`0.9` to `24.8 ms`) | `MemoryError` (unless `on_disk=True` writes a 10 GiB temp file) |

Full methodology, column-projection timings, and trade-offs (including when `pip install pbixray` is simpler) are in [docs/benchmarks-and-pbixray.md](docs/benchmarks-and-pbixray.md).

## Build from Source

Building from source requires [Blood](https://github.com/anomalyco/blood/releases) (`v0.0.28`), Clang 16 or newer, and `just` (plus optional `uv` and Node.js to run the external Python and WebAssembly test suites):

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
