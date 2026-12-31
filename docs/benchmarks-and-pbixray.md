# Benchmarks

Speed, column projection, and peak memory measurements comparing `bloodpbi` against `pbixray` (`0.15.6`) across the 11 model-bearing MIT `.pbix` samples in `fixtures/mit-samples/` (26.61 MB on disk, 91 data tables, 891,795 rows) and a 10.00 GiB sparse ZIP64 `.pbix` archive.

## Summary

| Workload | `bloodpbi` | `pbixray` `0.15.6` | Comparison |
| --- | --- | --- | --- |
| Read metadata across 11 `.pbix` files | 116.8 ms (C library) / 138.0 ms (CLI) | 174.1 ms | 1.49x / 1.26x faster |
| Read all 91 tables (891,795 rows) to Arrow | 143.7 ms (PyArrow) / 151.6 ms (Polars) | 1,303.1 ms (892.8 ms to pandas) | 9.07x vs Arrow / 6.21x vs pandas |
| Read `Sales` (121,253 rows, 16 cols) | 38.8 ms full / 34.1 ms for 1 col | 337.2 ms full / 331.8 ms for 1 col | 8.68x / 9.72x faster |
| Peak memory across all 91 sample tables | 93.3 MiB (IPC) / 112.4 MiB (Arrow stream) | 299.5 MiB | 2.67x to 3.21x lower RSS |
| Stream a 10 GiB ZIP64 `.pbix` (512 MiB cap) | 22.0 to 22.7 MiB CLI (1.1 to 29.7 ms) | `MemoryError` (without `on_disk=True`) | Bounded memory |

## Metadata and Catalog

Decodes all 11 model-bearing `.pbix` files (26.61 MB on disk). `bloodpbi` reads semantic models, report visuals, PBIR definitions, Power Query M queries, and VertiPaq storage metadata, while `pbixray` reads its 9 metadata properties (`.tables`, `.schema`, `.dax_measures`, `.dax_columns`, `.power_query`, `.m_parameters`, `.statistics`, `.relationships`, `.rls`).

| Runner | Median (ms) | Throughput (MB/s) | Speedup vs `pbixray` |
| --- | ---: | ---: | ---: |
| `bloodpbi` (C library, 12-table Arrow catalog) | 116.84 | 227.78 | 1.49x |
| `bloodpbi` (C library, JSON metadata) | 117.24 | 226.99 | 1.48x |
| `bloodpbi` (CLI `inspect`, 11 runs) | 138.00 | 192.84 | 1.26x |
| `pbixray` (9 metadata properties) | 174.05 | 152.90 | 1.00x |

## All Tables

Extracts every row of all 91 data-bearing tables across the 11 `.pbix` files (891,795 rows total), opening each `.pbix` archive once (11 opens). `bloodpbi` streams zero-copy `ArrowArrayStream` batches from a single `ModelSession` per file, while `pbixray` calls `.get_table(table_name)` per table (timed both as pandas DataFrames and converted to Arrow via `pyarrow.Table.from_pandas(..., preserve_index=False)`).

| Runner | Median (ms) | Rows/s | vs `pbixray` (pandas) | vs `pbixray` (Arrow) |
| --- | ---: | ---: | ---: | ---: |
| `bloodpbi` (C library to PyArrow) | 143.69 | 6,206,147 | 6.21x | 9.07x |
| `bloodpbi` (C library to Polars) | 151.61 | 5,882,223 | 5.89x | 8.60x |
| `pbixray` (to pandas) | 892.81 | 998,862 | 1.00x | 1.46x |
| `pbixray` (to PyArrow) | 1,303.10 | 684,364 | 0.69x | 1.00x |

Serializing the same `ModelSession` over Arrow IPC instead of `ArrowArrayStream` takes `155.47 ms` to PyArrow (`5,736,182` rows/s) and `168.56 ms` to Polars (`5,290,724` rows/s). Using the stateless single-table `TableStream` API 91 times re-opens the ZIP archive, XPress9 stream, and `metadata.sqlitedb` catalog on every table (`1,227.61 ms`, `726,448` rows/s), so multi-table callers should open one `ModelSession` per file (`bloodpbi_model_*` in C or `bloodpbi export-tables` on the CLI).

## Column Projection

Compares full table reads against 1-column and 2-column projections across four tables in the MIT corpus (`open_table_arrow_reader(..., columns=[...])` into Polars versus `pbixray.PBIXRay(path).get_table(table)[columns]`).

| Table | Rows | Projection | `bloodpbi` (ms) | `pbixray` (ms) | Speedup vs `pbixray` |
| --- | ---: | --- | ---: | ---: | ---: |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | All (16 cols) | 38.84 | 337.20 | 8.68x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 34.13 | 331.77 | 9.72x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 2 cols (`OrderDateKey`, `Sales Amount`) | 35.70 | 333.91 | 9.35x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | All (15 cols) | 42.94 | 105.32 | 2.45x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 38.98 | 105.81 | 2.71x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 2 cols (`OrderDateKey`, `Sales Amount`) | 39.71 | 110.00 | 2.77x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | All (13 cols) | 16.64 | 40.54 | 2.44x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 1 col (`Amount`) | 16.41 | 44.94 | 2.74x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 2 cols (`ID`, `Amount`) | 15.80 | 42.80 | 2.71x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | All (22 cols) | 8.62 | 39.56 | 4.59x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 1 col (`Value`) | 7.26 | 43.58 | 6.00x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 2 cols (`OpportunitySeq`, `Value`) | 6.64 | 37.34 | 5.63x |

Passing column names to `bloodpbi` skips dictionary decoding, bit-unpacking, and Arrow buffer allocation for unselected columns, whereas `pbixray.get_table(table)[columns]` decodes every column before slicing the DataFrame.

## Peak Memory

Measured in isolated child processes (`VmHWM` from `/proc/self/status` for Python probes and `ru_maxrss` from `RUSAGE_CHILDREN` for CLI subprocesses).

### Sample Corpus (91 tables, 891,795 rows)

| Runner | Peak RSS (MiB) | Elapsed (ms) |
| --- | ---: | ---: |
| `bloodpbi` (C library, Arrow IPC stream) | 93.27 | 203.75 |
| `bloodpbi` (C library, `ArrowArrayStream` + PyArrow) | 112.38 | 234.84 |
| `pbixray` (`get_table`) | 299.52 | 1,032.22 |

Re-opening each table individually with `TableStream` (91 opens) peaks at `119.14 MiB` in `1,538.81 ms`.

### 10 GiB Sparse ZIP64 (512 MiB Address Cap)

| Runner | Status | Peak RSS (MiB) | Elapsed (ms) | Notes |
| --- | --- | ---: | ---: | --- |
| `bloodpbi` CLI (`inspect`) | ok | 22.73 | 1.08 | `pread` ZIP64 + ABF directory |
| `bloodpbi` CLI (`export-table` Parquet) | ok | 22.00 | 29.27 | Streaming Parquet V2 |
| `bloodpbi` CLI (`export-table` Arrow IPC) | ok | 22.56 | 10.55 | Streaming Arrow IPC (`--out -` pipe: `22.18 MiB`, `9.76 ms`) |
| `bloodpbi` CLI (`export-tables` Parquet) | ok | 22.21 | 29.66 | Single-pass multi-table Parquet V2 |
| `bloodpbi` C library (streaming IPC) | ok | 54.80 | 12.31 | 200,000 rows streamed over `mmap` |
| `pbixray` (default) | failed | 110.99 | 0.20 | `MemoryError` under 512 MiB `RLIMIT_AS` |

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
