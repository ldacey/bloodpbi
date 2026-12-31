# Benchmarks

Speed, column projection, and peak memory measurements comparing `bloodpbi` against `pbixray` (`0.15.6`) across the 11 model-bearing MIT `.pbix` samples in `fixtures/mit-samples/` (26.61 MB on disk, 91 data tables, 891,795 rows) and a 10.00 GiB sparse ZIP64 `.pbix` archive.

## Summary

| Workload | `bloodpbi` | `pbixray` `0.15.6` | Comparison |
| --- | --- | --- | --- |
| Read metadata across 11 `.pbix` files | 120.4 ms (JSON) / 123.3 ms (catalog) / 138.9 ms (CLI) | 181.6 ms | 1.51x / 1.47x / 1.31x faster |
| Read all 91 tables (891,795 rows) to Arrow | 148.5 ms (PyArrow) / 155.9 ms (Polars) | 1,266.0 ms (869.3 ms to pandas) | 8.52x vs Arrow / 5.85x vs pandas |
| Read `Sales` (121,253 rows, 16 cols) | 38.2 ms full / 33.5 ms for 1 col | 318.5 ms full / 319.0 ms for 1 col | 8.33x / 9.53x faster |
| Peak memory across all 91 sample tables | 95.1 MiB (IPC) / 115.5 MiB (Arrow stream) | 301.9 MiB | 2.61x to 3.17x lower RSS |
| Stream a 10 GiB ZIP64 `.pbix` (512 MiB cap) | 22.5 to 22.8 MiB CLI (0.9 to 24.8 ms) | `MemoryError` (without `on_disk=True`) | Bounded memory |

## Metadata and Catalog

Decodes all 11 model-bearing `.pbix` files (26.61 MB on disk). `bloodpbi` reads semantic models, report visuals, PBIR definitions, Power Query M queries, and VertiPaq storage metadata, while `pbixray` reads its 9 metadata properties (`.tables`, `.schema`, `.dax_measures`, `.dax_columns`, `.power_query`, `.m_parameters`, `.statistics`, `.relationships`, `.rls`).

| Runner | Median (ms) | Throughput (MB/s) | Speedup vs `pbixray` |
| --- | ---: | ---: | ---: |
| `bloodpbi` (C library, JSON metadata) | 120.35 | 221.13 | 1.51x |
| `bloodpbi` (C library, 12-table Arrow catalog) | 123.26 | 215.90 | 1.47x |
| `bloodpbi` (CLI `inspect`, 11 runs) | 138.89 | 191.61 | 1.31x |
| `pbixray` (9 metadata properties) | 181.57 | 146.57 | 1.00x |

## All Tables

Extracts every row of all 91 data-bearing tables across the 11 `.pbix` files (891,795 rows total), opening each `.pbix` archive once (11 opens). `bloodpbi` streams zero-copy `ArrowArrayStream` batches from a single `ModelSession` per file, while `pbixray` calls `.get_table(table_name)` per table (timed both as pandas DataFrames and converted to Arrow via `pyarrow.Table.from_pandas(..., preserve_index=False)`).

| Runner | Median (ms) | Rows/s | vs `pbixray` (pandas) | vs `pbixray` (Arrow) |
| --- | ---: | ---: | ---: | ---: |
| `bloodpbi` (C library to PyArrow) | 148.52 | 6,004,599 | 5.85x | 8.52x |
| `bloodpbi` (C library to Polars) | 155.94 | 5,719,009 | 5.57x | 8.12x |
| `pbixray` (to pandas) | 869.27 | 1,025,910 | 1.00x | 1.46x |
| `pbixray` (to PyArrow) | 1,265.98 | 704,431 | 0.69x | 1.00x |

Serializing the same `ModelSession` over Arrow IPC instead of `ArrowArrayStream` takes `157.95 ms` to PyArrow (`5,645,934` rows/s) and `169.57 ms` to Polars (`5,259,220` rows/s). Using the stateless single-table `TableStream` API 91 times re-opens the ZIP archive, XPress9 stream, and `metadata.sqlitedb` catalog on every table (`1,225.80 ms`, `727,522` rows/s), so multi-table callers should open one `ModelSession` per file (`bloodpbi_model_*` in C or `bloodpbi export-tables` on the CLI).

## Column Projection

Compares full table reads against 1-column and 2-column projections across four tables in the MIT corpus (`open_table_arrow_reader(..., columns=[...])` into Polars versus `pbixray.PBIXRay(path).get_table(table)[columns]`).

| Table | Rows | Projection | `bloodpbi` (ms) | `pbixray` (ms) | Speedup vs `pbixray` |
| --- | ---: | --- | ---: | ---: | ---: |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | All (16 cols) | 38.21 | 318.48 | 8.33x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 33.48 | 319.00 | 9.53x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 2 cols (`OrderDateKey`, `Sales Amount`) | 34.05 | 317.64 | 9.33x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | All (15 cols) | 42.63 | 101.99 | 2.39x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 37.81 | 103.54 | 2.74x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 2 cols (`OrderDateKey`, `Sales Amount`) | 38.45 | 104.02 | 2.71x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | All (13 cols) | 16.12 | 35.88 | 2.23x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 1 col (`Amount`) | 14.51 | 35.97 | 2.48x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 2 cols (`ID`, `Amount`) | 14.65 | 35.26 | 2.41x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | All (22 cols) | 7.04 | 29.24 | 4.15x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 1 col (`Value`) | 5.58 | 29.62 | 5.31x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 2 cols (`OpportunitySeq`, `Value`) | 5.71 | 30.45 | 5.33x |

Passing column names to `bloodpbi` skips dictionary decoding, bit-unpacking, and Arrow buffer allocation for unselected columns, whereas `pbixray.get_table(table)[columns]` decodes every column before slicing the DataFrame.

## Peak Memory

Measured in isolated child processes (`VmHWM` from `/proc/self/status` for Python probes and `ru_maxrss` from `RUSAGE_CHILDREN` for CLI subprocesses).

### Sample Corpus (91 tables, 891,795 rows)

| Runner | Peak RSS (MiB) | Elapsed (ms) |
| --- | ---: | ---: |
| `bloodpbi` (C library, Arrow IPC stream) | 95.08 | 165.72 |
| `bloodpbi` (C library, `ArrowArrayStream` + PyArrow) | 115.48 | 183.10 |
| `pbixray` (`get_table`) | 301.87 | 881.46 |

Re-opening each table individually with `TableStream` (91 opens) peaks at `121.13 MiB` in `1,321.69 ms`.

### 10 GiB Sparse ZIP64 (512 MiB Address Cap)

| Runner | Status | Peak RSS (MiB) | Elapsed (ms) | Notes |
| --- | --- | ---: | ---: | --- |
| `bloodpbi` CLI (`inspect`) | ok | 22.72 | 0.92 | `pread` ZIP64 + ABF directory |
| `bloodpbi` CLI (`export-table` Parquet) | ok | 22.45 | 24.71 | Streaming Parquet V2 |
| `bloodpbi` CLI (`export-table` Arrow IPC) | ok | 22.79 | 8.96 | Streaming Arrow IPC (`--out -` pipe: `22.61 MiB`, `8.40 ms`) |
| `bloodpbi` CLI (`export-tables` Parquet) | ok | 22.74 | 24.82 | Single-pass multi-table Parquet V2 |
| `bloodpbi` C library (streaming IPC) | ok | 56.22 | 10.97 | 200,000 rows streamed over `mmap` |
| `pbixray` (default) | failed | 110.93 | 0.12 | `MemoryError` under 512 MiB `RLIMIT_AS` |

The test fixture places a 10.00 GiB sparse zero hole inside the uncompressed `DataModel` entry (using 0.95 MiB of disk blocks). `bloodpbi` seeks via the ZIP64 central directory and ABF virtual directory without reading unreferenced spans. Under a 512 MiB virtual address space cap, `pbixray.PBIXRay(str(sparse_path))` raises `MemoryError` when allocating an in-memory buffer for `DataModel`, whereas passing `on_disk=True` to `pbixray` avoids the RAM allocation by writing a 10 GiB temporary file to disk.

## Feature Comparison

| Capability | `bloodpbi` | `pbixray` |
| --- | --- | --- |
| License | MIT (`docs/license_audit.json`) | MIT |
| Implementation | Blood (`v0.0.28`) | Python with Cython and C extensions (`xpress9`, `xmhuffman`, `kaitaistruct`) |
| `.pbix` and ZIP64 (> 4 GiB) | Positioned `pread` or `mmap` streaming | In-memory buffer, or `on_disk=True` temporary disk copy |
| `.pbit` Templates | Yes (`DataModelSchema`, `Report/Layout`, `DataMashup`) | No |
| `.pbip` Projects (`definition/*.tmdl`, PBIR) | Yes | No |
| Standalone `model.bim`, `definition/*.tmdl`, `DataMashup`, `.abf`, `metadata.sqlitedb` | Yes | No (expects `.pbix`) |
| Power BI Dataflows (`model.json`, Fabric Gen2 `*.Dataflow`, `.pq`) | Yes | No |
| Report Visuals and PBIR Decoding | Yes (`Report/Layout` and PBIR `visual.json` / `page.json`) | No |
| Model and Report Auditing | 14 rules (broken visuals and DAX refs, unused columns and measures, hidden-only columns, auto date/time, RLS checks, storage size) | VertiPaq size statistics |
| M / DAX / Native SQL Expression Extraction | `expressions` JSONL stream and `expressions` catalog table | Python properties for Power Query M, M parameters, DAX measures, and calculated columns |
| TMDL Conversion | `convert-tmdl` writes `definition/*.tmdl` | No |
| Cross-Format Semantic Diffing | `diff` across `.pbix`, `.pbit`, `.pbip`, `model.bim`, and TMDL | No |
| Table Row Output Formats | `ArrowArrayStream`, Arrow IPC (`ipc`, `ipc_batches`, `--out -`), and Parquet V2 | pandas DataFrames (`get_table`) |
| Column Projection Before Decode | `--column` CLI flag and `columns` C ABI parameter | No (decodes full table first) |
| Metadata Output Formats | JSON, JSONL, `ArrowArrayStream`, and 12-table Arrow IPC / Parquet catalog | pandas DataFrames and numpy arrays |
| Targets | Native CLI (`bloodpbi`), C11 shared library (`libbloodpbi.so`), WebAssembly (`bloodpbi.wasm`) | Prebuilt Python wheel (`pip` / `uv`) |

### Trade-offs

- **`bloodpbi`** fits Arrow, Parquet, Polars, and DuckDB workflows, bounded-memory reads on multi-gigabyte `.pbix` archives, `.pbit` and `.pbip` projects, report visual auditing, TMDL conversion, semantic model diffs, and non-Python hosts (CLI, C11 FFI, and WebAssembly).
- **`pbixray`** installs directly from PyPI (`pip install pbixray`) as a prebuilt Python wheel and returns pandas DataFrames without building or bundling a native binary.

## Why It Is Fast

1. **ABF tail window and forward cursor**: `bloodpbi` reads the ZIP or ZIP64 central directory (`pread` in `pkg/cli`, borrowed `mmap` slices in `pkg/cabi`), reads ABF offsets, and caches up to 32 MiB of the decoded XPress9 tail on `Catalog`. Models up to 32 MiB read VertiPaq segments without a second XPress9 pass, while larger models sort tables by ascending ABF byte offset and advance one forward `CatalogCursor`.
2. **Pre-decode column projection**: `TablePlanner` resolves only the requested columns before reading VertiPaq entries, skipping `.idfmeta`, `.dictionary`, and `.idf` files for unrequested columns.
3. **Direct Arrow buffer assembly**: VertiPaq RLE and bit-packed segments decode straight into nullable Arrow buffers (`Int64`, `Float64`, `Boolean`, `Decimal128(38, 4)`, `Timestamp`, and `LargeUtf8`) in 65,536-row batches without intermediate row objects.

## Method and Environment

Before measuring timings, `tests/test_phase2_rows.py::test_every_sample_row_matches_pbixray` checks all 91 tables (891,795 rows) across the 11 sample `.pbix` files against `pyarrow.Table.from_pandas(reference.get_table(table_name), preserve_index=False)`, verifying table names, column names and order, Arrow types, per-column `NULL` counts, and cell values. `tests/test_parquet_v2.py` and `tests/test_arrow_c_stream.py` check that the CLI, C11 shared library, and WebAssembly module emit matching rows across PyArrow, Polars, and DuckDB.

| Component | Version or Specification |
| --- | --- |
| CPU | AMD Ryzen 7 9800X3D 8-Core Processor (`x86_64`, 16 logical CPUs) |
| Operating System | Linux `7.3.10-1-omarchy` |
| Blood Compiler | `v0.0.28` (`--release --opt 3 --lto thin`) |
| Python | `3.14.3` |
| `pbixray` / `polars` / `pyarrow` / `duckdb` | `0.15.6` / `2.2.0` / `27.0.0` / `2.0.1` |
| Iterations | 1 warmup iteration followed by 5 timed iterations per workload |

Reproduce from the repository root with `just bench` (or `uv run --offline --with duckdb --with polars --with pyarrow --with pbixray python3 tests/benchmark_pbixray.py` against prebuilt binaries in `build/`). `tests/benchmark_pbixray.py` accepts `--iterations N`, `--warmup N`, `--json`, and `--quick`.
