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

`audit` runs eleven model, visual, relationship, row-level security, and column storage checks. The default output is one JSON object containing `artifact_name`, `counts`, `total_bytes`, `reclaimable_bytes`, and `findings`.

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

`Adventure_Works_DW_2020.pbix` has `0` errors (`29` warnings and `2` info findings), so the command exits with status `0`. Running the same command on `Sales_and_Returns_201912.pbix` (which has `2` broken visual column references) exits with status `1`:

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

`export-catalog` writes twelve flat metadata and audit tables (`tables`, `columns`, `measures`, `relationships`, `partitions`, `roles`, `mashup_queries`, `visuals`, `field_refs`, `storage_footprints`, `audit_findings`, and `expressions`) into `--out-dir` and prints each written file path.

The default format is Zstd-compressed Parquet (`--format parquet`):

```bash
bloodpbi export-catalog --out-dir /tmp/bloodpbi-quickstart/catalog-parquet fixtures/mit-samples/rls_sample_report.pbix
```

Pass `--format ipc` to write Apache Arrow IPC stream files instead:

```bash
bloodpbi export-catalog --out-dir /tmp/bloodpbi-quickstart/catalog-ipc --format ipc fixtures/mit-samples/rls_sample_report.pbix
```

For SQL and Polars join queries across these twelve tables, see [DuckDB and Polars](duckdb-and-polars.md) and [Catalog and Audit Reference](catalog-and-audit-reference.md).

### `expressions`

`expressions` extracts every non-blank Power Query M, DAX, and native SQL formula as JSON Lines with stable IDs. Each line includes both `expression` and `text` keys so the stream pipes straight into `bloodglot batch`:

```bash
bloodpbi expressions fixtures/mit-samples/rls_sample_report.pbix
bloodpbi expressions fixtures/mit-samples/Sales_and_Returns_201912.pbix | bloodglot batch --to duckdb > /tmp/bloodpbi-quickstart/compiled.jsonl
```

### `convert-tmdl`

`convert-tmdl` writes a `definition/*.tmdl` folder tree under `--out-dir` and prints each written path:

```bash
bloodpbi convert-tmdl --out-dir /tmp/bloodpbi-quickstart/aw-tmdl fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

`convert-tmdl` exits with status `2` when `<out-dir>/definition` already exists (preventing mixed TMDL files) or when the input has no semantic model (such as `live_connection_pbiservice.pbix`).

### `diff`

`diff` compares semantic models, report visuals, and storage sizes across any pair of supported input formats. Comparing a `.pbix` file against its converted TMDL `definition/` folder confirms that the semantic model round-tripped cleanly:

```bash
bloodpbi diff fixtures/mit-samples/Adventure_Works_DW_2020.pbix /tmp/bloodpbi-quickstart/aw-tmdl/definition
rm -rf /tmp/bloodpbi-quickstart
```

## CLI Reference

Run `bloodpbi --help` or `bloodpbi <subcommand> --help` to print usage text. Subcommands write data or output paths to standard output and write errors prefixed with `bloodpbi:` to standard error.

### Subcommands

| Subcommand | Positional Arguments | Options and Defaults | Output Behavior |
|---|---|---|---|
| `inspect` | `<PATH>` | `-h`, `--help` | Prints one JSON object describing the artifact to standard output |
| `audit` | `<PATH>` | `--jsonl` (default `false`), `--fail-on-error` (default `false`), `-h`, `--help` | Prints one audit summary JSON object, or one finding JSON object per line with `--jsonl` |
| `expressions` | `<PATH>` | `-h`, `--help` | Prints one extracted expression JSON object per line (empty output when no expressions exist) |
| `export-catalog` | `<PATH>` | `--out-dir <DIR>` (required), `--format <parquet\|ipc>` (default `parquet`), `-h`, `--help` | Writes all twelve catalog tables into `<DIR>` and prints each written path |
| `export-table` | `<PATH>` | `--table <TABLE>` (required), `--out <FILE\|->` (required), `--column <COLUMN>` (repeatable, or omit for all non-`rowNumber` columns), `--batch-rows <ROWS>` (default `65536`, minimum `1`), `--format <parquet\|ipc>` (default `ipc` for `-`, `.ipc`, and `.arrow`, else `parquet`), `-h`, `--help` | Writes table rows to `<FILE>` and prints the path, or streams Arrow IPC / Parquet bytes to standard output when `--out -` is given |
| `export-tables` | `<PATH>` | `--out-dir <DIR>` (required), `--table <TABLE>` (repeatable, or omit for all visible data-bearing tables), `--batch-rows <ROWS>` (default `65536`, minimum `1`), `--format <parquet\|ipc>` (default `parquet`), `-h`, `--help` | Opens the `DataModel` once, validates requested tables before writing, writes `<DIR>/<unique_stem>.<parquet\|ipc>`, and prints each written path |
| `convert-tmdl` | `<PATH>` | `--out-dir <DIR>` (required), `-h`, `--help` | Writes `definition/*.tmdl` under `<DIR>` if `<DIR>/definition` does not already exist, and prints each written path |
| `diff` | `<BEFORE_PATH>` `<AFTER_PATH>` | `-h`, `--help` | Prints one semantic and storage diff JSON object to standard output |

### Exit Codes

| Exit Code | Meaning | Typical Causes |
|---|---|---|
| `0` | Success | Command completed normally, `--help` was printed, `audit --fail-on-error` found zero `error`-severity findings (even with warnings or info findings), or standard output was closed early by a downstream reader such as `head` |
| `1` | Audit error gate triggered | `audit --fail-on-error` completed with `counts.errors > 0` |
| `2` | Invalid invocation, input, or output | Unknown flag or subcommand, missing or unreadable file, file exceeding size limits, unrecognized or ambiguous Power BI input, damaged archive, missing semantic model on `convert-tmdl`, missing row storage on `export-table`, unknown table or column name, `--batch-rows 0`, existing `<out-dir>/definition` directory, or Parquet export on a 0-column measure-only table |

## Supported Input Formats

`bloodpbi` detects formats automatically from file headers, extensions, and folder structure. Single `.pbix`, `.pbit`, and `.abf` files up to 64 GiB stream only the required file ranges without loading the entire archive into memory, while other single-file formats are capped at 1 GiB and project folders are capped at 4 GiB (`65,535` files).

| Format | Canonical `kind` | Supported Parts |
|---|---|---|
| Power BI Desktop report (`.pbix`, including ZIP64 up to 64 GiB) | `pbix` | Semantic model, VertiPaq storage sizes and table rows, legacy `Report/Layout` or PBIR visuals, and Power Query M |
| Power BI Desktop template (`.pbit`) | `pbit` | Semantic model (`DataModelSchema`), report visuals, and Power Query M |
| Power BI Project file or folder (`.pbip`, `*.SemanticModel`, `*.Dataset`, `*.Report`) | `pbip` | Semantic model (`definition/*.tmdl` or `model.bim`), PBIR `visual.json` or legacy `report.json`, and Power Query M |
| Power BI or Fabric Dataflow (`model.json`, `*.Dataflow`, `*.pq`) | `dataflow` | Common Data Model entities, attributes, partitions, and relationships (`model.json`) plus `pbi:mashup` or `mashup.pq` queries, query groups, and load flags |
| Standalone TMSL model (`model.bim`, `DataModelSchema`) | `bim` | Semantic model |
| TMDL folder or standalone `.tmdl` file (`definition/*.tmdl`) | `tmdl` | Semantic model |
| Standalone PBIR report folder (`definition/report.json`) | `pbir` | Report pages, visuals, filters, and field references |
| Legacy report layout (`Report/Layout` or standalone `report.json`) | `reportLayout` | Report pages, visuals, filters, and field references |
| Power Query package (`DataMashup`, `*.mashup`) | `dataMashup` | Mashup package metadata and `Formulas/Section1.m` queries |
| Analysis Services backup (`DataModel`, `*.abf`) | `abf` | Semantic model, VertiPaq storage sizes, and stored table rows |
| Standalone VertiPaq SQLite catalog (`metadata.sqlitedb`) | `metadataSqlite` | Semantic model and row/distinct counts (plus byte sizes when unpacked storage files sit beside it) |
| VertiPaq Analyzer export (`.vpax`, `DaxModel.json`) | `vpax` | Semantic model (from embedded `Model.bim` or synthesized from `DaxModel.json`) and VertiPaq storage footprints |

If a folder contains two distinct semantic models, two distinct report roots, two mashup files, or two dataflows, `bloodpbi` exits with status `2` instead of guessing which one to load.

## Building from Source

Building from source requires [Blood](https://github.com/anomalyco/blood/releases) (`v0.0.26`), Clang 16 or newer, and `just` (plus optional `uv` and Node.js to run the external Python and WebAssembly test suites):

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
- [Catalog and Audit Reference](catalog-and-audit-reference.md): schemas for the 12 catalog tables, type mappings, audit rules, expression IDs, and diff rules.
- [Benchmarks vs `pbixray`](benchmarks-and-pbixray.md): speed, memory usage, and feature comparison with `pbixray`.
- [C Library and WebAssembly](cabi-and-wasm.md): embedding `libbloodpbi` and `bloodpbi.wasm`.
