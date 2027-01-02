# Architecture

`bloodpbi` is a Blood (`v0.0.30`) workspace with no Python runtime dependency. Python files under `tests/` are used only as an external test and benchmark harness against `build/bloodpbi`, `build/libbloodpbi.so`, and `build/bloodpbi.wasm`.

## Workspace Packages

In Blood, `caps` in `package.blood` lists the host operating-system permissions a package can use (such as filesystem, standard I/O, environment variables, clock, or randomness). Core packages declare `caps: []` so they perform no host OS calls and compile cleanly into `bloodpbi.wasm` (`wasm32-unknown-unknown`) with no host imports.

| Package | Role | `package.blood` Capabilities |
|---|---|---|
| `pkg/model` | Canonical semantic model, report, mashup, and VertiPaq footprint representation | `caps: []` |
| `pkg/mquery` | Power Query M scanner (also used by the `pkg/mashup` section parser), expression parser, and table or non-table result type inference | `caps: []` |
| `pkg/mashup` | `[MS-QDEFF]` binary `DataMashup` framing and `Formulas/Section1.m` parser | `caps: []` |
| `pkg/dataflow` | Power BI Dataflow `model.json` (Common Data Model + `pbi:mashup`), Fabric Gen2 `*.Dataflow`, and `.pq` section decoder | `caps: []` |
| `pkg/tmsl` | Tabular `model.bim`, `DataModelSchema`, and Tabular Editor `SaveToFolder` (`database.json`) decoder and canonical `model.bim` emitter | `caps: []` |
| `pkg/tmdl` | Tabular Model Definition Language (`definition/*.tmdl`) parser and emitter | `caps: []` |
| `pkg/pbir` | Double-encoded UTF-16LE `Report/Layout` and PBIR `visual.json` decoder, and lossless PBIR JSON report rewriter | `caps: []` |
| `pkg/rdl` | Power BI Paginated Report (`.rdl`) `[MS-RDL]` XML datasources, datasets, parameters, 96-DPI visual layout, and VB.NET `Fields!` decoder | `caps: []` |
| `pkg/xpress9` | ESE XPress9 single-threaded and multithreaded block decoder and stream cursor | `caps: []` |
| `pkg/abf` | Analysis Services ABF virtual directory catalog, forward cursor, and `[MS-XCA]` LZ77 decoder | `caps: []` |
| `pkg/vertipaq` | In-memory SQLite 3 B-tree `metadata.sqlitedb` reader, `.idfmeta` and inline `.idfx` physical encoding and segment footprint mapper, and chunked VertiPaq `.idf` / `.idfx` / Huffman row decoder | `caps: []` |
| `pkg/audit` | DAX lexical scanner, 14 model and report health rules, spatial visual attribution, and M/DAX/SQL/MDX expression extractor | `caps: []` |
| `pkg/export` | RFC 8259 JSON/JSONL, 13-table catalog writers, offline `.vpax` exporter, streaming Parquet V2 and Arrow IPC table writers, and semantic model differ | `caps: []` |
| `pkg/frontend` | ZIP and ZIP64 central-directory reader, format auto-detection, `.vpax` decoder, and `.pbip` / `SaveToFolder` project loader | `caps: []` |
| `pkg/cabi` | C11 shared library (`libbloodpbi.so` and `bloodpbi.h`) and `bloodpbi.wasm` exports (`ffi: bloodpbi_*`) | `caps: []` |
| `pkg/cli` | Command-line executable (`bloodpbi`) backed by positioned `pread` reads | `caps: [.Fs, .Stdio, .Env]` |
| `tools/testfixtures` | Binary fixture builders and the random semantic model generator, used in `test_deps` only (excluded from release builds) | `caps: []` |

## Design Notes

- **Canonical representation**: All supported input formats decode into `bloodpbi.model.Artifact` before auditing, diffing, converting, or exporting.
- **Double-encoded report layouts**: Legacy `Report/Layout` files nest JSON strings (`config`, `filters`, `query`, `dataTransforms`) inside UTF-16LE JSON, often without a BOM. `pkg/model` detects the text encoding and `pkg/pbir` unescapes and parses the nested payloads.
- **In-memory SQLite B-tree reader**: `pkg/vertipaq` reads `metadata.sqlitedb` with an in-memory SQLite 3 B-tree scanner instead of `pkg/bsqlite` (which needs `[.Clock, .Fs, .Stdio]`), keeping `pkg/vertipaq` compatible with `wasm32-unknown-unknown`.
- **Storage footprints without row decoding**: VertiPaq auditing computes per-column and per-table byte sizes, physical `VALUE` vs `HASH` encoding, and `.idfmeta` / inline `.idfx` segment metrics directly from ABF file sizes, `metadata.sqlitedb`, and bounded header/tail reads without decoding row segments.
- **Cross-format diff normalization**: Semantic model diffs ignore `ColumnKind.RowNumber` columns, `lineage_tag` GUIDs, generated relationship GUIDs, and page `ordinal`, and treat missing `Measure.data_type` (`DataType.Unknown`) as unchanged across `.pbix`, `.pbit`, and `.pbip` copies.
- **Durable command output**: `pkg/cli` prints an output path only after flushing the file and parent directories to disk. `convert-tmdl` and `rewrite-report --out-dir` stage into `.definition.bloodpbi-tmp` and rename to `definition` once complete, verified by crash sweeps in `pkg/cli/src/durability_tests.blood`.
- **Bounded-memory ZIP64 and XPress9 streaming**: Archives up to 64 GiB stream through a ZIP64 central-directory reader (`pkg/frontend`), a forward `xpress9.StreamCursor` (16 MiB active window), an `abf.CatalogCursor`, and positioned `pread` reads (`pkg/cli`).
- **Forward-pass VertiPaq decoding**: Projected `.idfmeta`, `.idfx` trailers, `.dictionary` (fixed-width numeric, UTF-16LE, and XM Huffman), and `.idf` segments read in ascending ABF offset order so single-threaded XPress9 streams advance without rewinding. `abf.Catalog` keeps up to 32 MiB of the decoded tail in memory, and `export-tables` / `bloodpbi_model_*` parse `metadata.sqlitedb` once per archive.
- **Parquet V2 and Arrow exports**: `pkg/export` writes nullable Arrow batches (`Int64`, `Float64`, `Boolean`, `Decimal128(38, 4)`, `Timestamp`, `LargeUtf8`) as Zstd Parquet V2 (`DATA_PAGE_V2`, `RLE_DICTIONARY` with `PLAIN` fallback, 64-byte UTF-8 stats, page indexes) or Arrow IPC streams. Zero-column measure-only tables return `EmptySchema` in Parquet mode and succeed as 0-column Arrow IPC streams.
- **Arrow C Stream bridge**: `pkg/cabi` exposes `ArrowArrayStream` entry points through `pkg/cabi/src/arrow_c_abi.c` (`<stddef.h>` and `<stdint.h>` only, no `std.Unsafe`). Each child array retains its own `std.sync.Shared<arrow.RecordBatch>` so PyArrow, Polars, and DuckDB can safely move individual columns out of the parent struct.
- **M result types**: `pkg/mquery` parses each query into a flat tree and infers table vs non-table results from M scope rules and published library return types, marking uncertain queries undecided (`is_mode_decided = false`).
- **License boundaries**: `coderforlife/ms-compress` (GPLv3) is excluded by `docs/license_audit.json`. `pkg/xpress9` is implemented from Microsoft's MIT `Extensible-Storage-Engine` (`dev/ese/src/_xpress9`) and `[MS-XCA]` specifications.
