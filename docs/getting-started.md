# Getting Started

This guide covers installing `bloodpbi`, running each CLI subcommand on the sample `.pbix` files in `fixtures/mit-samples/`, and checking supported file formats and exit codes.

## Install

Download a prebuilt archive (`bloodpbi-linux-x86_64.tar.gz`, `bloodpbi-linux-arm64.tar.gz`, `bloodpbi-macos-arm64.tar.gz`, or `bloodpbi-windows-x86_64.zip`) from [GitHub Releases](https://github.com/ldacey/bloodpbi/releases).

On Linux or macOS, extract `bloodpbi` into `~/.local/bin`:

```bash
mkdir -p ~/.local/bin
curl -fsSL https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-linux-x86_64.tar.gz \
  | tar -xz -C ~/.local/bin bloodpbi
export PATH="$HOME/.local/bin:$PATH"
```

On Windows x86_64 (PowerShell), extract `bloodpbi.exe` and `bloodpbi.dll` into `%LOCALAPPDATA%\Programs\bloodpbi` and add the folder to `PATH`:

```powershell
$dir = Join-Path $env:LOCALAPPDATA 'Programs\bloodpbi'
Invoke-WebRequest -Uri 'https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-windows-x86_64.zip' -OutFile "$env:TEMP\bloodpbi.zip"
Expand-Archive -Path "$env:TEMP\bloodpbi.zip" -DestinationPath $dir -Force
Remove-Item "$env:TEMP\bloodpbi.zip"
$env:PATH = "$dir;$env:PATH"
[Environment]::SetEnvironmentVariable('Path', "$dir;" + [Environment]::GetEnvironmentVariable('Path', 'User'), 'User')
```

To build from source instead, see [Building from Source](#building-from-source) below.

## Quickstart

Twelve MIT-licensed `.pbix` samples live under `fixtures/mit-samples/` in a repository clone.

### `inspect`

Print the decoded model, report pages and visuals, Power Query definitions, and VertiPaq storage sizes as one JSON object (`null` for absent sections):

```bash
$ bloodpbi inspect fixtures/mit-samples/Adventure_Works_DW_2020.pbix \
  | jq '{kind, name, tables: (.semantic_model.tables | length), pages: [.report.pages[].display_name], total_bytes: .storage.total_bytes}'
{
  "kind": "pbix",
  "name": "Adventure_Works_DW_2020.pbix",
  "tables": 11,
  "pages": [
    "Introduction"
  ],
  "total_bytes": 18178828
}
```

```bash
$ bloodpbi inspect fixtures/mit-samples/live_connection_pbiservice.pbix \
  | jq '{kind, name, semantic_model, pages: [.report.pages[].display_name], storage}'
{
  "kind": "pbix",
  "name": "live_connection_pbiservice.pbix",
  "semantic_model": null,
  "pages": [
    "Page 1",
    "Month and Country"
  ],
  "storage": null
}
```

### `audit`

Run all 14 model, DAX, visual, relationship, RLS, and storage rules:

```bash
$ bloodpbi audit fixtures/mit-samples/rls_sample_report.pbix \
  | jq '{artifact_name, counts, total_bytes, reclaimable_bytes}'
{
  "artifact_name": "rls_sample_report.pbix",
  "counts": {
    "tables": 11,
    "columns": 79,
    "measures": 66,
    "relationships": 7,
    "roles": 5,
    "pages": 3,
    "visuals": 122,
    "field_refs": 143,
    "unused_columns": 20,
    "unused_measures": 10,
    "errors": 1,
    "warnings": 33,
    "infos": 1
  },
  "total_bytes": 249803,
  "reclaimable_bytes": 89555
}
```

Stream one finding per line with `--jsonl`:

```bash
$ bloodpbi audit --jsonl fixtures/mit-samples/rls_sample_report.pbix | head -n 3
{"artifact_name":"rls_sample_report.pbix","rule_id":"broken-visual-ref","severity":"error","category":"reference","object_type":"measure","object_name":"_Measures[Product Code Above Average Sales Conditional Format]","path":"report/pages/485a09413c81a8a6d26e/visuals/54afa2b00acc5a91a970","wasted_bytes":0,"message":"Visual '54afa2b00acc5a91a970' reads _Measures[Product Code Above Average Sales Conditional Format], but the model has no such measure."}
{"artifact_name":"rls_sample_report.pbix","rule_id":"inactive-relationship","severity":"info","category":"relationship","object_type":"relationship","object_name":"Reviews[ProductID] -> Products[ProductID]","path":"relationships/AutoDetected_35c5e69a-e007-4995-a9a4-2fd66ffa4b11","wasted_bytes":0,"message":"The relationship Reviews[ProductID] -> Products[ProductID] is inactive and applies only where DAX calls USERELATIONSHIP."}
{"artifact_name":"rls_sample_report.pbix","rule_id":"rls-empty-role","severity":"warning","category":"security","object_type":"role","object_name":"Management","path":"roles/Management","wasted_bytes":0,"message":"Role 'Management' filters no table and hides no object, so its members read every row."}
```

Exit with status `1` in CI when `counts.errors > 0`:

```bash
$ bloodpbi audit --fail-on-error fixtures/mit-samples/Adventure_Works_DW_2020.pbix > /dev/null; echo $?
0

$ bloodpbi audit --fail-on-error fixtures/mit-samples/Sales_and_Returns_201912.pbix > /dev/null; echo $?
1
```

### `export-table`

Export one stored table from a `.pbix` or `.abf` file to Parquet or Arrow IPC (internal `rowNumber` columns are excluded automatically):

```bash
$ bloodpbi export-table --table Sales --out /tmp/bloodpbi-quickstart/sales.parquet fixtures/mit-samples/Adventure_Works_DW_2020.pbix
/tmp/bloodpbi-quickstart/sales.parquet
```

Project specific columns with repeatable `--column` flags (`.ipc`, `.arrow`, and `--out -` default to Arrow IPC; other extensions default to Parquet):

```bash
$ bloodpbi export-table \
  --table Sales \
  --column OrderDateKey \
  --column CustomerKey \
  --column "Sales Amount" \
  --batch-rows 32768 \
  --out /tmp/bloodpbi-quickstart/sales_projected.ipc \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix
/tmp/bloodpbi-quickstart/sales_projected.ipc
```

Stream Arrow IPC bytes straight to standard output (`--out -` validates all arguments before writing any bytes):

```bash
$ bloodpbi export-table \
  --table Sales \
  --column OrderDateKey \
  --column "Sales Amount" \
  --out - \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix | wc -c
2913216
```

### `export-tables`

Export all visible data-bearing tables (or a `--table` subset) in one pass over the archive:

```bash
$ bloodpbi export-tables \
  --out-dir /tmp/bloodpbi-quickstart/tables \
  fixtures/mit-samples/rls_sample_report.pbix
/tmp/bloodpbi-quickstart/tables/DateTableTemplate_ab5c2ea0-9b35-4f92-b27d-635c56fb6330.parquet
/tmp/bloodpbi-quickstart/tables/Employee.parquet
/tmp/bloodpbi-quickstart/tables/Products.parquet
/tmp/bloodpbi-quickstart/tables/Regions.parquet
/tmp/bloodpbi-quickstart/tables/Sales.parquet
/tmp/bloodpbi-quickstart/tables/LocalDateTable_8c493ee4-3ad6-4e77-801a-7c5f9c8e129c.parquet
/tmp/bloodpbi-quickstart/tables/DateTable.parquet
/tmp/bloodpbi-quickstart/tables/_Measures.parquet
/tmp/bloodpbi-quickstart/tables/Reviews.parquet
/tmp/bloodpbi-quickstart/tables/Sales Metric.parquet
/tmp/bloodpbi-quickstart/tables/Icons.parquet
```

### `export-catalog`

Write all 13 metadata and audit catalog tables (`--format parquet` by default, or `--format ipc`):

```bash
$ bloodpbi export-catalog --out-dir /tmp/bloodpbi-quickstart/catalog fixtures/mit-samples/rls_sample_report.pbix
/tmp/bloodpbi-quickstart/catalog/tables.parquet
/tmp/bloodpbi-quickstart/catalog/columns.parquet
/tmp/bloodpbi-quickstart/catalog/measures.parquet
/tmp/bloodpbi-quickstart/catalog/relationships.parquet
/tmp/bloodpbi-quickstart/catalog/partitions.parquet
/tmp/bloodpbi-quickstart/catalog/roles.parquet
/tmp/bloodpbi-quickstart/catalog/mashup_queries.parquet
/tmp/bloodpbi-quickstart/catalog/pages.parquet
/tmp/bloodpbi-quickstart/catalog/visuals.parquet
/tmp/bloodpbi-quickstart/catalog/field_refs.parquet
/tmp/bloodpbi-quickstart/catalog/storage_footprints.parquet
/tmp/bloodpbi-quickstart/catalog/audit_findings.parquet
/tmp/bloodpbi-quickstart/catalog/expressions.parquet
```

See [DuckDB and Polars](duckdb-and-polars.md) and [Catalog and Audit Reference](catalog-and-audit-reference.md) for schemas and SQL/Polars queries.

### `expressions`

Extract non-blank M, DAX, SQL, and MDX formulas as JSON Lines ready for `bloodglot batch`:

```bash
$ bloodpbi expressions fixtures/mit-samples/rls_sample_report.pbix | head -n 2
{"id":"calculatedTable-39903f3f38169f49f38f44266b9ddeda","source_lang":"dax","mode":"expr","is_mode_decided":true,"kind":"calculatedTable","table":"DateTableTemplate_ab5c2ea0-9b35-4f92-b27d-635c56fb6330","name":"DateTableTemplate_ab5c2ea0-9b35-4f92-b27d-635c56fb6330","path":"tables/DateTableTemplate_ab5c2ea0-9b35-4f92-b27d-635c56fb6330/partitions/DateTableTemplate_ab5c2ea0-9b35-4f92-b27d-635c56fb6330","expression":"Calendar(Date(2015,1,1), Date(2015,1,1))","text":"Calendar(Date(2015,1,1), Date(2015,1,1))"}
{"id":"calculatedColumn-00f66f419ae14ce749b7a2c2308de9e0","source_lang":"dax","mode":"expr","is_mode_decided":true,"kind":"calculatedColumn","table":"DateTableTemplate_ab5c2ea0-9b35-4f92-b27d-635c56fb6330","name":"Year","path":"tables/DateTableTemplate_ab5c2ea0-9b35-4f92-b27d-635c56fb6330/columns/Year","expression":"YEAR([Date])","text":"YEAR([Date])"}
```

### `export-vpax`

Write a row-free VertiPaq Analyzer `.vpax` archive (`DaxModel.json`, `DaxVpaView.json`, and `Model.bim`, shrinking `Adventure_Works_DW_2020.pbix` from 8.1 MB to 27 KB) for DAX Studio (`Advanced -> Import Metrics`), Bravo (`Analyze Model`), or offline `bloodpbi` snapshots:

```bash
$ bloodpbi export-vpax --out /tmp/bloodpbi-quickstart/aw.vpax fixtures/mit-samples/Adventure_Works_DW_2020.pbix
/tmp/bloodpbi-quickstart/aw.vpax

$ bloodpbi inspect /tmp/bloodpbi-quickstart/aw.vpax \
  | jq '{kind, name, tables: (.semantic_model.tables | length), total_bytes: .storage.total_bytes}'
{
  "kind": "vpax",
  "name": "aw.vpax",
  "tables": 11,
  "total_bytes": 18178828
}
```

### `convert-tmdl`

Write a `definition/*.tmdl` folder tree (exits with status `2` if `<out-dir>/definition` already exists):

```bash
$ bloodpbi convert-tmdl --out-dir /tmp/bloodpbi-quickstart/aw-tmdl fixtures/mit-samples/Adventure_Works_DW_2020.pbix | head -n 6
/tmp/bloodpbi-quickstart/aw-tmdl/definition/database.tmdl
/tmp/bloodpbi-quickstart/aw-tmdl/definition/model.tmdl
/tmp/bloodpbi-quickstart/aw-tmdl/definition/relationships.tmdl
/tmp/bloodpbi-quickstart/aw-tmdl/definition/expressions.tmdl
/tmp/bloodpbi-quickstart/aw-tmdl/definition/cultures/en-US.tmdl
/tmp/bloodpbi-quickstart/aw-tmdl/definition/tables/Customer.tmdl
```

### `convert-bim`

Write a 2-space-indented TMSL `model.bim` file (or stream to standard output with `--out -`):

```bash
$ bloodpbi convert-bim --out /tmp/bloodpbi-quickstart/model.bim fixtures/mit-samples/Adventure_Works_DW_2020.pbix
/tmp/bloodpbi-quickstart/model.bim
```

### `diff`

Compare models, report pages and visuals, and storage sizes across any pair of supported formats:

```bash
$ bloodpbi diff /tmp/bloodpbi-quickstart/model.bim /tmp/bloodpbi-quickstart/aw-tmdl/definition \
  | jq '{before_name, after_name, changes}'
{
  "before_name": "model.bim",
  "after_name": "definition",
  "changes": []
}
```

When objects differ, `changes` lists each `added`, `removed`, or `modified` item and its `changed_properties`:

```json
{
  "before_name": "before.bim",
  "after_name": "after.bim",
  "changes": [
    {
      "kind": "added",
      "object_type": "column",
      "object_name": "Sales[Region]",
      "path": "tables/Sales/columns/Region",
      "changed_properties": []
    },
    {
      "kind": "modified",
      "object_type": "measure",
      "object_name": "Sales[Total Sales]",
      "path": "tables/Sales/measures/Total Sales",
      "changed_properties": [
        "expression"
      ]
    }
  ]
}
```

### `rewrite-report`

Apply a JSON rename map (`tables`, `fields`, `dataset_reference`) to a PBIR report folder or `.pbip` project (`--out-dir` writes a full copy; `--in-place` writes and prints only modified files):

```json
{
  "tables": { "FactSales": "Sales" },
  "fields": [
    {
      "kind": "column",
      "from_table": "FactSales",
      "from_name": "RevAmt",
      "to_table": "Sales",
      "to_name": "Sales Amount"
    }
  ],
  "dataset_reference": { "by_path": "../Gold.SemanticModel" }
}
```

```bash
$ bloodpbi rewrite-report --map remap.json --in-place Sales.Report/
Sales.Report/definition.pbir
Sales.Report/definition/pages/p1/visuals/v1/visual.json

$ bloodpbi audit --fail-on-error Sales.pbip > /dev/null; echo $?
0
```

### Paginated Reports (`.rdl`)

Pass any `.rdl` file to `inspect`, `audit`, `expressions`, `export-catalog`, or `diff` to extract SQL/DAX/MDX dataset queries and check report visuals for broken dataset field bindings:

```bash
$ bloodpbi expressions RegionalSales.rdl
{"id":"nativeQuery-2f097c810592d70b7ae0f1d145d5157a","source_lang":"tsql","mode":"stmt","is_mode_decided":true,"kind":"nativeQuery","table":"Orders","name":"Orders","path":"tables/Orders/partitions/Orders","expression":"SELECT Region, Amount FROM dbo.Orders WHERE OrderYear = @Year","text":"SELECT Region, Amount FROM dbo.Orders WHERE OrderYear = @Year"}

$ bloodpbi audit --jsonl RegionalSales.rdl | head -n 1
{"artifact_name":"RegionalSales.rdl","rule_id":"broken-visual-ref","severity":"error","category":"reference","object_type":"column","object_name":"Orders[MissingCol]","path":"report/pages/Section1/visuals/TotalBox","wasted_bytes":0,"message":"Visual 'TotalBox' reads Orders[MissingCol], but the table has no such column."}
```

## Tabular Editor and DAX Studio Workflows

### Tabular Editor (`model.bim`, `SaveToFolder`, and TMDL)

1. **Open `.pbix` models offline in Tabular Editor**: Run `bloodpbi convert-bim --out model.bim Report.pbix` (or `bloodpbi convert-tmdl --out-dir Report.SemanticModel Report.pbix`) to extract the semantic model without opening Power BI Desktop on Windows.
2. **Audit and compile Tabular Editor `Save to Folder` projects**: Point any `bloodpbi` command (`inspect`, `audit --fail-on-error`, `expressions`, `export-catalog`, `convert-bim`, `convert-tmdl`, or `diff`) directly at a Tabular Editor `database.json` directory (or a `.pbip` project whose `*.SemanticModel` folder uses `database.json`). `bloodpbi` automatically assembles flat (`tables/<Table>.json`) and deeply split (`tables/<Table>/<Table>.json` plus `columns/`, `measures/`, `partitions/`, `hierarchies/`, and `calculationItems/`, alongside top-level `relationships/`, `roles/`, `expressions/`, `dataSources/`, `perspectives/`, `cultures/`, and `functions/`) JSON trees.
3. **Preserve full model metadata**: Round-trips across `model.bim`, Tabular Editor `Save to Folder`, and `definition/*.tmdl` preserve calculation groups, field parameters, incremental refresh policies, legacy and M data sources, perspectives, culture translations, annotations, and DAX user-defined functions.

### DAX Studio, VertiPaq Analyzer, and Bravo (`.vpax`)

1. **Export row-free `.vpax` snapshots in CI or on Linux/macOS**: Run `bloodpbi export-vpax --out Model.vpax Report.pbix` on a `.pbix` or `.abf` backup to write the `.vpax` layout that DAX Studio (`Advanced -> Import Metrics`) and Bravo (`Analyze Model`) import, or archive `.vpax` snapshots per build and compare storage growth with `bloodpbi diff Before.vpax After.vpax`.
2. **Inspect physical VertiPaq encoding and segment compression**: Both `bloodpbi inspect` (`storage.tables[].columns[]`) and `bloodpbi export-catalog` (`storage_footprints`) report actual physical `VALUE` versus `HASH` encoding alongside `encoding_hint`, `segment_count`, `partition_count`, `max_bit_width`, `packed_row_count`, `rle_row_count`, and `has_nulls`. On `Adventure_Works_DW_2020.pbix`, for example, `Product[Standard Cost]` and `Product[List Price]` carry `encoding_hint: "Default"` in model metadata while `physical_encoding` shows `"VALUE"`.

## CLI Reference

Run `bloodpbi --help` or `bloodpbi <subcommand> --help` to print usage text, and `bloodpbi --version` (or `-V`) to print the release version (`bloodpbi 0.4.1`). Subcommands write data or output paths to standard output and write errors prefixed with `bloodpbi:` to standard error.

### Subcommands

| Subcommand | Positional Arguments | Options and Defaults | Output Behavior |
|---|---|---|---|
| `inspect` | `<PATH>` | `-h`, `--help` | Prints one JSON object describing the artifact to standard output |
| `audit` | `<PATH>` | `--jsonl` (default `false`), `--fail-on-error` (default `false`), `-h`, `--help` | Prints one audit summary JSON object, or one finding JSON object per line with `--jsonl` |
| `expressions` | `<PATH>` | `-h`, `--help` | Prints one extracted expression JSON object per line (empty output when no expressions exist) |
| `export-catalog` | `<PATH>` | `--out-dir <DIR>` (required), `--format <parquet\|ipc>` (default `parquet`), `-h`, `--help` | Writes all thirteen catalog tables into `<DIR>` and prints each written path |
| `export-table` | `<PATH>` | `--table <TABLE>` (required), `--out <FILE\|->` (required), `--column <COLUMN>` (repeatable, or omit for all non-`rowNumber` columns), `--batch-rows <ROWS>` (default `65536`, minimum `1`), `--format <parquet\|ipc>` (default `ipc` for `-`, `.ipc`, and `.arrow`, else `parquet`), `-h`, `--help` | Writes table rows to `<FILE>` and prints the path, or streams Arrow IPC / Parquet bytes to standard output when `--out -` is given |
| `export-tables` | `<PATH>` | `--out-dir <DIR>` (required), `--table <TABLE>` (repeatable, or omit for all visible data-bearing tables), `--batch-rows <ROWS>` (default `65536`, minimum `1`), `--format <parquet\|ipc>` (default `parquet`), `-h`, `--help` | Opens the `DataModel` once, validates requested tables before writing, writes `<DIR>/<unique_stem>.<parquet\|ipc>`, and prints each written path |
| `export-vpax` | `<PATH>` | `--out <FILE\|->` (required), `-h`, `--help` | Writes an offline, row-free `.vpax` OPC ZIP archive (`[Content_Types].xml`, `DaxModel.json`, `DaxVpaView.json`, plus `Model.bim` when a semantic model is present and `CompatabilityMode.txt` for Power BI files) to `<FILE>` and prints the path, or streams raw archive bytes to standard output when `--out -` is given |
| `convert-tmdl` | `<PATH>` | `--out-dir <DIR>` (required), `-h`, `--help` | Writes `definition/*.tmdl` under `<DIR>` if `<DIR>/definition` does not already exist, and prints each written path |
| `convert-bim` | `<PATH>` | `--out <FILE\|->` (required), `-h`, `--help` | Writes a canonical 2-space-indented TMSL `model.bim` JSON file to `<FILE>` and prints the path, or writes the JSON directly to standard output when `--out -` is given |
| `diff` | `<BEFORE_PATH>` `<AFTER_PATH>` | `-h`, `--help` | Prints one semantic and storage diff JSON object to standard output |
| `rewrite-report` | `<PATH>` | `--map <FILE>` (required), `--out-dir <DIR>` or `--in-place` (exactly one required), `-h`, `--help` | Applies a JSON table, field, and `dataset_reference` rename map losslessly to a PBIR report folder or `.pbip` project, writing the full report to `<DIR>` (refusing an existing `<DIR>/definition`) or rewriting only changed files in place, and prints each written path |

### Exit Codes

| Exit Code | Meaning | Typical Causes |
|---|---|---|
| `0` | Success | Command completed normally, `--help` or `--version` was printed, `audit --fail-on-error` found zero `error`-severity findings (even with warnings or info findings), or standard output was closed early by a downstream reader such as `head` |
| `1` | Audit error gate triggered | `audit --fail-on-error` completed with `counts.errors > 0` |
| `2` | Invalid invocation, input, or output | Unknown flag or subcommand, missing or unreadable file, file exceeding size limits, unrecognized or ambiguous Power BI input, damaged archive, missing semantic model on `convert-tmdl` or `convert-bim`, missing row storage on `export-table`, unknown table or column name, `--batch-rows 0`, existing `<out-dir>/definition` directory, invalid `rewrite-report` output mode or mapping JSON, or Parquet export on a 0-column measure-only table |

## Supported Input Formats

`bloodpbi` detects formats automatically from file headers, extensions, and folder structure. Single `.pbix`, `.pbit`, and `.abf` files up to 64 GiB stream only the required file ranges without loading the entire archive into memory, while other single-file formats are capped at 1 GiB and project folders are capped at 4 GiB (`65,535` files).

| Format | Canonical `kind` | Supported Parts |
|---|---|---|
| Power BI Desktop report (`.pbix`, including ZIP64 up to 64 GiB) | `pbix` | Semantic model, VertiPaq storage sizes and table rows, legacy `Report/Layout` or PBIR visuals, and Power Query M |
| Power BI Desktop template (`.pbit`) | `pbit` | Semantic model (`DataModelSchema`), report visuals, and Power Query M |
| Power BI Project file or folder (`.pbip`, `*.SemanticModel`, `*.Dataset`, `*.Report`) | `pbip` | Semantic model (`definition/*.tmdl`, `model.bim`, or Tabular Editor `SaveToFolder` `database.json`), PBIR `visual.json` or legacy `report.json`, and Power Query M |
| Power BI or Fabric Dataflow (`model.json`, `*.Dataflow`, `*.pq`) | `dataflow` | Common Data Model entities, attributes, partitions, and relationships (`model.json`) plus `pbi:mashup` or `mashup.pq` queries, query groups, and load flags |
| Standalone TMSL model (`model.bim`, `DataModelSchema`, or Tabular Editor `SaveToFolder` `database.json` directory) | `bim` | Semantic model |
| TMDL folder or standalone `.tmdl` file (`definition/*.tmdl`) | `tmdl` | Semantic model |
| Standalone PBIR report folder (`definition/report.json`) | `pbir` | Report pages, visuals, filters, and field references |
| Legacy report layout (`Report/Layout` or standalone `report.json`) | `reportLayout` | Report pages, visuals, filters, and field references |
| Power BI Paginated Report (`.rdl`) | `rdl` | Datasources, datasets, SQL / DAX / MDX query extraction, parameters, page and visual layout, and broken field reference checks |
| Power Query package (`DataMashup`, `*.mashup`) | `dataMashup` | Mashup package metadata and `Formulas/Section1.m` queries |
| Analysis Services backup (`DataModel`, `*.abf`) | `abf` | Semantic model, VertiPaq storage sizes, and stored table rows |
| Standalone VertiPaq SQLite catalog (`metadata.sqlitedb`) | `metadataSqlite` | Semantic model and row/distinct counts (plus byte sizes when unpacked storage files sit beside it) |
| VertiPaq Analyzer export (`.vpax`, `DaxModel.json`) | `vpax` | Semantic model (from embedded `Model.bim` or synthesized from `DaxModel.json`) and VertiPaq storage footprints |

If a folder contains two distinct semantic models, two distinct report roots, two mashup files, or two dataflows, `bloodpbi` exits with status `2` instead of guessing which one to load.

## Building from Source

Building from source requires [Blood](https://github.com/anomalyco/blood/releases) (`v0.0.30`), Clang 16 or newer (Clang 18+ or Apple Clang 17+ on Linux arm64 and macOS arm64), and `just` (plus optional `uv` and Node.js to run the external Python and WebAssembly test suites):

```bash
curl -fsSL https://raw.githubusercontent.com/anomalyco/blood/HEAD/tools/install/install.sh | sh
export PATH="$HOME/.blood/bin:$PATH"
```

| Command | Summary | Output |
|---|---|---|
| `just install` | Builds optimized release targets and installs `bloodpbi` into `$PREFIX/bin` (default `~/.local/bin`) | `~/.local/bin/bloodpbi` |
| `just release` | Builds optimized CLI, C11 shared library and header, and WebAssembly module | `build/bloodpbi` (`bloodpbi.exe` on Windows), `build/libbloodpbi.so` (`libbloodpbi.dylib` on macOS, `bloodpbi.dll` on Windows), `build/bloodpbi.h`, `build/bloodpbi.wasm` |
| `just dist` | Packages the stripped release tarball under `build/dist/` | `build/dist/bloodpbi-<target>.tar.gz` |
| `just cli` / `just cabi` / `just wasm` | Builds an individual target during development | `build/` |
| `just check` | Runs Blood typechecking, lints, dead-code check, native unit tests, target builds, and differential `pytest` checks against DuckDB, Polars, PyArrow, and `pbixray` | `build/` |
| `just bench` | Builds release targets and runs `tests/benchmark_pbixray.py` | Benchmark summary |

### Cross-Compiling for Windows x86_64 from Linux or macOS

To cross-compile standalone `bloodpbi.exe` and `bloodpbi.dll` binaries that depend only on inbox Windows system DLLs (with no Visual C++ Redistributable / `VCRUNTIME140.dll` requirement), install `lld-link` and splat the Windows x86_64 SDK and CRT import libraries with [`xwin`](https://github.com/Jake-Shadle/xwin) (`v0.10.0` or newer), shadowing `vcruntime.lib` with static `libvcruntime.lib`:

```bash
xwin --accept-license --arch x86_64 splat --output /tmp/xwin
mkdir -p /tmp/xwin-static-vcrt build
cp /tmp/xwin/crt/lib/x86_64/libvcruntime.lib /tmp/xwin-static-vcrt/vcruntime.lib
export LIB="/tmp/xwin-static-vcrt;/tmp/xwin/crt/lib/x86_64;/tmp/xwin/sdk/lib/um/x86_64;/tmp/xwin/sdk/lib/ucrt/x86_64"
blood build --target x86_64-pc-windows-msvc bloodpbi.cli.main -o build/bloodpbi.exe
blood build --target x86_64-pc-windows-msvc bloodpbi.cabi --emit cdylib --emit-header build/bloodpbi.h -o build/bloodpbi.dll
```

## See Also

- [DuckDB and Polars](duckdb-and-polars.md): Parquet, Arrow IPC, `--out -` pipes, and SQL/Polars catalog queries.
- [Catalog and Audit Reference](catalog-and-audit-reference.md): schemas for the 13 catalog tables, type mappings, audit rules, expression IDs, and diff rules.
- [Benchmarks vs `pbixray`](benchmarks-and-pbixray.md): speed, memory usage, and feature comparison with `pbixray`.
- [C Library and WebAssembly](cabi-and-wasm.md): embedding `libbloodpbi` and `bloodpbi.wasm`.
