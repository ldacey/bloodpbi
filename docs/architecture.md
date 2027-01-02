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

- **Canonical representation**: All input formats (`.pbix`, `.pbit`, `.pbip`, `model.bim`, Tabular Editor `SaveToFolder` `database.json` folders, `definition/*.tmdl`, `.vpax`, `Report/Layout`, PBIR `visual.json`, `.rdl`, `DataMashup`, Power BI Dataflow `model.json`, Fabric Gen2 `*.Dataflow`, `.pq`, `.abf`, and `metadata.sqlitedb`) decode into `bloodpbi.model.Artifact` before auditing, diffing, converting, or exporting.
- **Double-encoded report layouts**: Legacy `Report/Layout` files store `config`, `filters`, `query`, and `dataTransforms` as JSON strings nested inside UTF-16LE JSON (often without a byte-order mark). `pkg/model` detects text encoding and `pkg/pbir` unescapes and parses the nested payloads.
- **In-memory SQLite B-tree reader**: `metadata.sqlitedb` inside decompressed ABF streams is read by an in-memory SQLite 3 B-tree scanner in `pkg/vertipaq` instead of `pkg/bsqlite` (which requires `[.Clock, .Fs, .Stdio]`), keeping `pkg/vertipaq` compatible with `wasm32-unknown-unknown`.
- **Storage footprints without row decoding**: VertiPaq storage auditing computes per-column and per-table `data_bytes`, `dictionary_bytes`, `hierarchy_bytes`, and `relationship_bytes`, actual physical `VALUE` versus `HASH` encoding, and `.idfmeta` / inline `.idfx` segment metrics (`segment_count`, `partition_count`, `max_bit_width`, `packed_row_count`, `rle_row_count`, and `has_nulls`) from ABF `VirtualDirectory` file sizes, `metadata.sqlitedb` catalog tables, `.idfmeta` headers, and bounded `.idfx` tail reads without decoding row segments.
- **Cross-format diff normalization**: Semantic model diffs in `pkg/export` ignore engine-internal `ColumnKind.RowNumber` columns, `lineage_tag` GUIDs, generated relationship GUIDs, and page tab order (`ordinal`), and treat `Measure.data_type` as unchanged when one side omits it (`DataType.Unknown`) so `.pbix`, `.pbit`, and `.pbip` copies of the same model compare cleanly.
- **Durable command output**: `pkg/cli` prints the path of an output file only after the file, its name, and every new folder above it are flushed to disk. `convert-tmdl` and `rewrite-report --out-dir` write into `.definition.bloodpbi-tmp` and rename it to `definition` once every file in it is complete, so an interrupted run leaves no partial `definition` folder. Crash sweeps in `pkg/cli/src/durability_tests.blood` cut the power at every step of each writing command.
- **Bounded-memory ZIP64 and XPress9 streaming**: Archives up to 64 GiB use a ZIP and ZIP64 central-directory reader in `pkg/frontend`, a forward-advancing `xpress9.StreamCursor` (up to 16 MiB active window), an `abf.CatalogCursor`, and `Fs.read_exact_at` (`pread`) in `pkg/cli` so large files stream without buffering unreferenced ranges.
- **Forward-pass VertiPaq decoding**: `pkg/vertipaq` and `bloodpbi.export.TableStream` read projected `.idfmeta`, bounded `.idfx` inline metadata trailers, `.dictionary` (fixed-width numeric, UTF-16LE, and XM Huffman `0xABA91`/`0xABA92`), and per-partition `.idf` / `.idfx` segments in ascending ABF offset order so single-threaded XPress9 streams advance in one pass without rewinding. `abf.Catalog` retains up to 32 MiB of the final decoded XPress9 tail (`Limits.tail_bytes`) to serve smaller models directly from memory, while `vertipaq.TablePlanner` and `export.ModelTables` (`export-tables` and `bloodpbi_model_*`) parse `metadata.sqlitedb` once across multi-table exports.
- **Parquet V2 and Arrow exports**: `pkg/export` writes nullable Arrow batches (`Int64`, `Float64`, `Boolean`, `Decimal128(38, 4)`, `Timestamp(ns|us)`, and `LargeUtf8`) as multi-row-group Parquet V2 files (`DATA_PAGE_V2`, Zstd compression, `RLE_DICTIONARY` with `PLAIN` fallback, 64-byte UTF-8 truncated statistics, and `ColumnIndex` / `OffsetIndex` page indexes) or Arrow IPC streams. Zero-column measure-only tables return `EmptySchema` in Parquet mode and succeed as 0-column streams in Arrow IPC mode.
- **Arrow C Stream bridge**: `pkg/cabi` exports `bloodpbi_catalog_arrow_stream_open`, `bloodpbi_table_arrow_stream_open`, and `bloodpbi_model_arrow_stream_open` through `pkg/cabi/src/arrow_c_abi.c` (`<stddef.h>` and `<stdint.h>` only, no `std.Unsafe`). Each child array holds its own `std.sync.Shared<arrow.RecordBatch>` reference so PyArrow, Polars, and DuckDB can move individual column arrays out of the parent struct safely.
- **M result types**: `pkg/mquery` parses each query into one flat tree and decides from the M scope rules and the published return types of the standard library whether the query returns a table. An unknown result stays undecided instead of a guess, and `pkg/audit` marks it in `is_mode_decided` (see [M Result Types](catalog-and-audit-reference.md#m-result-types)).
- **License boundaries**: `coderforlife/ms-compress` (GPLv3) is excluded by `docs/license_audit.json`, and `pkg/xpress9` is implemented from Microsoft's MIT `Extensible-Storage-Engine` (`dev/ese/src/_xpress9`) and `[MS-XCA]` specifications.
