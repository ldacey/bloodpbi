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

On Windows x86_64 (PowerShell), extract `bloodpbi.exe` and `bloodpbi.dll` into `%LOCALAPPDATA%\Programs\bloodpbi`:

```powershell
$dir = Join-Path $env:LOCALAPPDATA 'Programs\bloodpbi'
Invoke-WebRequest -Uri 'https://github.com/ldacey/bloodpbi/releases/latest/download/bloodpbi-windows-x86_64.zip' -OutFile "$env:TEMP\bloodpbi.zip"
Expand-Archive -Path "$env:TEMP\bloodpbi.zip" -DestinationPath $dir -Force
Remove-Item "$env:TEMP\bloodpbi.zip"
$env:PATH = "$dir;$env:PATH"
```

To build from source instead, see [Building from Source](#building-from-source) below.

## Quickstart

The repository includes twelve MIT-licensed `.pbix` samples under `fixtures/mit-samples/` that you can run directly from a repository clone.

### `inspect`

`inspect` reads a Power BI file, project folder, or Dataflow and writes one JSON object to standard output with eight top-level keys: `kind`, `name`, `semantic_model`, `report`, `mashup`, `storage`, `files`, and `diagnostics`. Sections absent from the input appear as `null`.

```bash
bloodpbi inspect fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

Inspect a live-connection `.pbix` file that carries report pages and Power Query definitions without an embedded data model:

```bash
bloodpbi inspect fixtures/mit-samples/live_connection_pbiservice.pbix
```

On `live_connection_pbiservice.pbix`, `semantic_model` and `storage` are `null`, while `report` and `mashup` hold the pages, visuals, field references, and Power Query M definitions.

### `audit`

`audit` runs fourteen model, DAX formula, visual, relationship, row-level security, and column storage checks. The default output is one JSON object containing `artifact_name`, `counts`, `total_bytes`, `reclaimable_bytes`, and `findings`.

```bash
bloodpbi audit fixtures/mit-samples/Sales_and_Returns_201912.pbix
```

Pass `--jsonl` to write one finding JSON object per line for `jq` or log pipelines:

```bash
bloodpbi audit --jsonl fixtures/mit-samples/rls_sample_report.pbix
```

Pass `--fail-on-error` in CI jobs to exit with status `1` when one or more `error`-severity findings exist (`counts.errors > 0`), and status `0` when only `warning` or `info` findings exist:

```bash
bloodpbi audit --fail-on-error fixtures/mit-samples/Adventure_Works_DW_2020.pbix > /dev/null
echo $?
```

`Adventure_Works_DW_2020.pbix` has zero error-level findings, so the command exits with status `0`. Running the same command on `Sales_and_Returns_201912.pbix` (which has broken visual column references) exits with status `1`:

```bash
bloodpbi audit --fail-on-error fixtures/mit-samples/Sales_and_Returns_201912.pbix > /dev/null
echo $?
```

### `export-table`

`export-table` exports stored table rows from a `.pbix` file or `.abf` backup to Parquet or Arrow IPC.

Export every user column of the `Sales` table to Parquet (internal `rowNumber` columns are omitted automatically):

```bash
bloodpbi export-table --table Sales --out /tmp/bloodpbi-quickstart/sales.parquet fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

Select and reorder specific columns with repeated `--column` flags so `bloodpbi` skips decoding unused columns, and adjust the row batch size with `--batch-rows` (default `65536`):

```bash
bloodpbi export-table \
  --table Sales \
  --column OrderDateKey \
  --column CustomerKey \
  --column "Sales Amount" \
  --batch-rows 32768 \
  --out /tmp/bloodpbi-quickstart/sales_projected.ipc \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

When `--format` is omitted, `--out -` and output paths ending in `.ipc` or `.arrow` write Arrow IPC streams and all other output paths write Parquet. Pass `--format ipc` or `--format parquet` to override extension detection.

Pass `--out -` to stream Arrow IPC directly to standard output (for example into `polars.read_ipc_stream` in Python) without temporary disk files:

```bash
bloodpbi export-table \
  --table Sales \
  --column OrderDateKey \
  --column "Sales Amount" \
  --out - \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix | wc -c
```

With `--out -`, `export-table` validates all flags, table names, and column names before writing any bytes so a failed invocation leaves standard output empty and exits with status `2`.

### `export-tables`

`export-tables` opens a `.pbix` file once and writes every table into `<out-dir>/<stem>.<parquet|ipc>` in a single pass.

Export every visible data-bearing table to Parquet (0-column measure-only tables are skipped automatically when `--table` is omitted):

```bash
bloodpbi export-tables \
  --out-dir /tmp/bloodpbi-quickstart/tables-parquet \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

Export a specific subset of tables as Arrow IPC:

```bash
bloodpbi export-tables \
  --out-dir /tmp/bloodpbi-quickstart/tables-ipc \
  --table Sales \
  --table Customer \
  --batch-rows 32768 \
  --format ipc \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

### `export-catalog`

`export-catalog` writes thirteen flat metadata and audit tables (`tables`, `columns`, `measures`, `relationships`, `partitions`, `roles`, `mashup_queries`, `pages`, `visuals`, `field_refs`, `storage_footprints`, `audit_findings`, and `expressions`) into `--out-dir` and prints each written file path.

The default format is Zstd-compressed Parquet (`--format parquet`):

```bash
bloodpbi export-catalog --out-dir /tmp/bloodpbi-quickstart/catalog-parquet fixtures/mit-samples/rls_sample_report.pbix
```

Pass `--format ipc` to write Apache Arrow IPC stream files instead:

```bash
bloodpbi export-catalog --out-dir /tmp/bloodpbi-quickstart/catalog-ipc --format ipc fixtures/mit-samples/rls_sample_report.pbix
```

For SQL and Polars join queries across these thirteen tables, see [DuckDB and Polars](duckdb-and-polars.md) and [Catalog and Audit Reference](catalog-and-audit-reference.md).

### `expressions`

`expressions` extracts every non-blank Power Query M, DAX, native SQL, and MDX formula as JSON Lines with stable IDs. Each line includes both `expression` and `text` keys so the stream pipes straight into `bloodglot batch`:

```bash
bloodpbi expressions fixtures/mit-samples/rls_sample_report.pbix
bloodpbi expressions fixtures/mit-samples/Sales_and_Returns_201912.pbix | bloodglot batch --to duckdb > /tmp/bloodpbi-quickstart/compiled.jsonl
```

### `export-vpax`

`export-vpax` writes an offline, row-free VertiPaq Analyzer (`.vpax`) OPC ZIP archive containing `[Content_Types].xml`, `DaxModel.json`, `DaxVpaView.json`, and (when a semantic model is present) `Model.bim`, plus `CompatabilityMode.txt` for `.pbix`, `.pbit`, and `.pbip` inputs, to `--out <FILE>` (printing the written path) or streams raw archive bytes to standard output with `--out -`:

```bash
bloodpbi export-vpax --out /tmp/bloodpbi-quickstart/aw.vpax fixtures/mit-samples/Adventure_Works_DW_2020.pbix
bloodpbi inspect /tmp/bloodpbi-quickstart/aw.vpax
```

The archive omits stored table rows (`Adventure_Works_DW_2020.pbix` shrinks from 8.1 MB to 27 KB) and keeps column dictionary and data byte sizes, actual physical `VALUE` versus `HASH` encoding, and `.idfmeta` segment metrics (`segment_count`, `partition_count`, `max_bit_width`, `packed_row_count`, `rle_row_count`, `has_nulls`).

The sizes in `DaxModel.json` are measured at these levels:

- `ColumnSegments` holds one entry for each column and partition, not one for each segment. The entry gives the total bytes, rows, and segment count of that partition and its largest bit width.
- `ColumnHierarchies` holds one entry for each column with the total bytes of its attribute hierarchy.
- `UserHierarchies` and `Relationships` hold the bytes of each hierarchy and relationship. All bytes of a relationship count towards its from side.

The member names and JSON keys follow the `Dax.Vpax` library that DAX Studio, VertiPaq Analyzer, Bravo, and Tabular Editor use. The differential test suite verifies exported archives both with Python `zipfile` and `json` checks and by importing them directly with upstream `Dax.Vpax` (`VpaxTools.ImportVpax`, `Dax.Metadata`, `Dax.ViewVpaExport`, and `Microsoft.AnalysisServices.Tabular.JsonSerializer`). It does not automate desktop GUI tools such as DAX Studio or Bravo.

`export-vpax` exits with status `2` (and writes zero bytes to standard output for `--out -`) when the input holds neither a semantic model nor VertiPaq storage (such as `live_connection_pbiservice.pbix`).

### `convert-tmdl`

`convert-tmdl` writes a `definition/*.tmdl` folder tree under `--out-dir` and prints each written path:

```bash
bloodpbi convert-tmdl --out-dir /tmp/bloodpbi-quickstart/aw-tmdl fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

`convert-tmdl` exits with status `2` when `<out-dir>/definition` already exists (preventing mixed TMDL files) or when the input has no semantic model (such as `live_connection_pbiservice.pbix`).

### `convert-bim`

`convert-bim` writes the semantic model as a canonical 2-space-indented TMSL `model.bim` JSON file (or to standard output with `--out -`) and prints the written path when writing to disk:

```bash
bloodpbi convert-bim --out /tmp/bloodpbi-quickstart/model.bim fixtures/mit-samples/Adventure_Works_DW_2020.pbix
bloodpbi convert-bim --out - fixtures/mit-samples/Adventure_Works_DW_2020.pbix | head -n 20
```

`convert-bim` exits with status `2` when the input has no semantic model (such as `live_connection_pbiservice.pbix`).

### `diff`

`diff` compares semantic models, report pages and visuals, and storage sizes across any pair of supported input formats. When comparing a report-bearing `.pbix` file against a model-only `definition/` folder or `model.bim`, `summary.table`, `column`, `measure`, `relationship`, and `role` are all `0` (only `summary.page.removed` and `summary.visual.removed` reflect report pages and visuals absent from model-only formats), and comparing two model-only formats directly returns `changes: []`:

```bash
bloodpbi diff fixtures/mit-samples/Adventure_Works_DW_2020.pbix /tmp/bloodpbi-quickstart/aw-tmdl/definition
bloodpbi convert-bim --out /tmp/bloodpbi-quickstart/from-tmdl.bim /tmp/bloodpbi-quickstart/aw-tmdl/definition
bloodpbi diff /tmp/bloodpbi-quickstart/model.bim /tmp/bloodpbi-quickstart/from-tmdl.bim
rm -rf /tmp/bloodpbi-quickstart
```

### `rewrite-report`

`rewrite-report` applies a declarative JSON rename map to a PBIR report folder (or a `.pbip` project referencing one) without disturbing unrelated visual formatting, untouched files, or static resources. Write a `remap.json` specifying any combination of `tables`, `fields`, and `dataset_reference`:

```json
{
  "tables": {
    "FactSales": "Sales"
  },
  "fields": [
    {
      "kind": "column",
      "from_table": "FactSales",
      "from_name": "RevAmt",
      "to_table": "Sales",
      "to_name": "Sales Amount"
    },
    {
      "kind": "measure",
      "from_table": "LegacyMetrics",
      "from_name": "Gross Rev",
      "to_table": "Sales",
      "to_name": "Total Sales"
    }
  ],
  "dataset_reference": {
    "by_path": "../Gold.SemanticModel"
  }
}
```

Write the rewritten report into a new folder with `--out-dir`, or modify only changed files directly with `--in-place`, then verify zero broken visual or DAX references with `bloodpbi audit --fail-on-error`:

```bash
bloodpbi rewrite-report --map remap.json --out-dir Refactored.Report/ Sales.Report/
bloodpbi audit --fail-on-error Refactored.Report/

bloodpbi rewrite-report --map remap.json --in-place Sales.pbip
bloodpbi audit --fail-on-error Sales.pbip
```

`rewrite-report` exits with status `2` when neither or both of `--out-dir` and `--in-place` are supplied, when `<out-dir>/definition` already exists, or when the mapping JSON contains unknown keys.

## Tabular Editor and DAX Studio Workflows

### Tabular Editor (`model.bim`, `SaveToFolder`, and TMDL)

1. **Open `.pbix` models offline in Tabular Editor**: Run `bloodpbi convert-bim --out model.bim Report.pbix` (or `bloodpbi convert-tmdl --out-dir Report.SemanticModel Report.pbix`) to extract the semantic model without opening Power BI Desktop on Windows.
2. **Audit and compile Tabular Editor `Save to Folder` projects**: Point any `bloodpbi` command (`inspect`, `audit --fail-on-error`, `expressions`, `export-catalog`, `convert-bim`, `convert-tmdl`, or `diff`) directly at a Tabular Editor `database.json` directory (or a `.pbip` project whose `*.SemanticModel` folder uses `database.json`). `bloodpbi` automatically assembles flat (`tables/<Table>.json`) and deeply split (`tables/<Table>/<Table>.json` plus `columns/`, `measures/`, `partitions/`, `hierarchies/`, and `calculationItems/`, alongside top-level `relationships/`, `roles/`, `expressions/`, `dataSources/`, `perspectives/`, `cultures/`, and `functions/`) JSON trees.
3. **Preserve TOM authoring metadata**: Round-trips across `model.bim`, Tabular Editor `SaveToFolder`, and `definition/*.tmdl` preserve calculation group `precedence` and selection expressions (`multipleOrEmptySelectionExpression` and `noSelectionExpression`), Field Parameter `relatedColumnDetails` (`groupByColumns`) and `ParameterMetadata` `extendedProperties`, legacy provider and structured M `dataSources`, table `refreshPolicy` and `policyRange` partitions, `perspectives`, `cultures` translations, `annotations`, and DAX user-defined `functions`.

### DAX Studio, VertiPaq Analyzer, and Bravo (`.vpax`)

1. **Export row-free `.vpax` snapshots in CI or on Linux/macOS**: Run `bloodpbi export-vpax --out Model.vpax Report.pbix` on a `.pbix` or `.abf` backup to write the `.vpax` layout that DAX Studio (`Advanced -> Import Metrics`) and Bravo (`Analyze Model`) import, or archive `.vpax` snapshots per build and compare storage growth with `bloodpbi diff Before.vpax After.vpax`.
2. **Inspect physical VertiPaq encoding and segment compression**: Both `bloodpbi inspect` (`storage.tables[].columns[]`) and `bloodpbi export-catalog` (`storage_footprints`) report actual physical `VALUE` versus `HASH` encoding (`physical_encoding` alongside the metadata `encoding_hint`) and `.idfmeta` segment metrics (`segment_count`, `partition_count`, `max_bit_width`, `packed_row_count`, `rle_row_count`, and `has_nulls`). On `Adventure_Works_DW_2020.pbix`, for example, `Product[Standard Cost]` and `Product[List Price]` carry `encoding_hint: "Default"` in model metadata while `physical_encoding` reveals `"VALUE"`, and `packed_row_count + rle_row_count` equals the exact table `row_count`.

## CLI Reference

Run `bloodpbi --help` or `bloodpbi <subcommand> --help` to print usage text, and `bloodpbi --version` (or `-V`) to print the release version (`bloodpbi 0.3.0`). Subcommands write data or output paths to standard output and write errors prefixed with `bloodpbi:` to standard error.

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
| Power BI Paginated Report (`.rdl`) | `rdl` | `[MS-RDL]` XML datasources, datasets, T-SQL / `EVALUATE` DAX / MDX query extraction, parameters, 96-DPI visual layout, and `Fields!` audit and lineage |
| Power Query package (`DataMashup`, `*.mashup`) | `dataMashup` | Mashup package metadata and `Formulas/Section1.m` queries |
| Analysis Services backup (`DataModel`, `*.abf`) | `abf` | Semantic model, VertiPaq storage sizes, and stored table rows |
| Standalone VertiPaq SQLite catalog (`metadata.sqlitedb`) | `metadataSqlite` | Semantic model and row/distinct counts (plus byte sizes when unpacked storage files sit beside it) |
| VertiPaq Analyzer export (`.vpax`, `DaxModel.json`) | `vpax` | Semantic model (from embedded `Model.bim` or synthesized from `DaxModel.json`) and VertiPaq storage footprints |

If a folder contains two distinct semantic models, two distinct report roots, two mashup files, or two dataflows, `bloodpbi` exits with status `2` instead of guessing which one to load.

## Building from Source

Building from source requires [Blood](https://github.com/anomalyco/blood/releases) (`v0.0.28`), Clang 16 or newer, and `just` (plus optional `uv` and Node.js to run the external Python and WebAssembly test suites):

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
