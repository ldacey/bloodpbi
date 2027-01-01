# Benchmarks

Speed, column projection, and peak memory measurements comparing `bloodpbi` against `pbixray` (`0.15.6`) across the 11 model-bearing MIT `.pbix` samples in `fixtures/mit-samples/` (26.61 MB on disk, 91 data tables, 891,795 rows) and a 10.00 GiB sparse ZIP64 `.pbix` archive.

## Summary

| Workload | `bloodpbi` | `pbixray` `0.15.6` | Comparison |
| --- | --- | --- | --- |
| Read metadata across 11 `.pbix` files | 131.1 ms (JSON) / 133.9 ms (catalog) / 141.5 ms (CLI) | 179.5 ms | 1.37x / 1.34x / 1.27x faster |
| Read all 91 tables (891,795 rows) to Arrow | 142.1 ms (PyArrow) / 154.8 ms (Polars) | 1,317.8 ms (881.2 ms to pandas) | 9.27x vs Arrow / 6.20x vs pandas |
| Read `Sales` (121,253 rows, 16 cols) | 39.4 ms full / 34.0 ms for 1 col | 327.0 ms full / 322.0 ms for 1 col | 8.30x / 9.48x faster |
| Peak memory across all 91 sample tables | 99.2 MiB (IPC) / 110.6 MiB (Arrow stream) | 300.3 MiB | 2.71x to 3.03x lower RSS |
| Stream a 10 GiB ZIP64 `.pbix` (512 MiB cap) | 22.6 to 22.7 MiB CLI (0.9 to 26.0 ms) | `MemoryError` (without `on_disk=True`) | Bounded memory |

## Metadata and Catalog

Decodes all 11 model-bearing `.pbix` files (26.61 MB on disk). `bloodpbi` reads semantic models, report visuals, PBIR definitions, Power Query M queries, and VertiPaq storage metadata, while `pbixray` reads its 9 metadata properties (`.tables`, `.schema`, `.dax_measures`, `.dax_columns`, `.power_query`, `.m_parameters`, `.statistics`, `.relationships`, `.rls`).

| Runner | Median (ms) | Throughput (MB/s) | Speedup vs `pbixray` |
| --- | ---: | ---: | ---: |
| `bloodpbi` (C library, JSON metadata) | 131.09 | 203.01 | 1.37x |
| `bloodpbi` (C library, 13-table Arrow catalog) | 133.92 | 198.72 | 1.34x |
| `bloodpbi` (CLI `inspect`, 11 runs) | 141.50 | 188.07 | 1.27x |
| `pbixray` (9 metadata properties) | 179.51 | 148.25 | 1.00x |

## All Tables

Extracts every row of all 91 data-bearing tables across the 11 `.pbix` files (891,795 rows total), opening each `.pbix` archive once (11 opens). `bloodpbi` streams zero-copy `ArrowArrayStream` batches from a single `ModelSession` per file, while `pbixray` calls `.get_table(table_name)` per table (timed both as pandas DataFrames and converted to Arrow via `pyarrow.Table.from_pandas(..., preserve_index=False)`).

| Runner | Median (ms) | Rows/s | vs `pbixray` (pandas) | vs `pbixray` (Arrow) |
| --- | ---: | ---: | ---: | ---: |
| `bloodpbi` (C library to PyArrow) | 142.09 | 6,276,323 | 6.20x | 9.27x |
| `bloodpbi` (C library to Polars) | 154.75 | 5,762,822 | 5.69x | 8.52x |
| `pbixray` (to pandas) | 881.20 | 1,012,021 | 1.00x | 1.50x |
| `pbixray` (to PyArrow) | 1,317.81 | 676,727 | 0.67x | 1.00x |

Serializing the same `ModelSession` over Arrow IPC instead of `ArrowArrayStream` takes `158.16 ms` to PyArrow (`5,638,461` rows/s) and `170.77 ms` to Polars (`5,222,234` rows/s). Using the stateless single-table `TableStream` API 91 times re-opens the ZIP archive, XPress9 stream, and `metadata.sqlitedb` catalog on every table (`1,212.86 ms`, `735,282` rows/s), so multi-table callers should open one `ModelSession` per file (`bloodpbi_model_*` in C or `bloodpbi export-tables` on the CLI).

## Column Projection

Compares full table reads against 1-column and 2-column projections across four tables in the MIT corpus (`open_table_arrow_reader(..., columns=[...])` into Polars versus `pbixray.PBIXRay(path).get_table(table)[columns]`).

| Table | Rows | Projection | `bloodpbi` (ms) | `pbixray` (ms) | Speedup vs `pbixray` |
| --- | ---: | --- | ---: | ---: | ---: |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | All (16 cols) | 39.42 | 326.99 | 8.30x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 33.97 | 322.00 | 9.48x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 2 cols (`OrderDateKey`, `Sales Amount`) | 35.05 | 323.76 | 9.24x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | All (15 cols) | 42.03 | 105.38 | 2.51x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 40.42 | 105.54 | 2.61x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 2 cols (`OrderDateKey`, `Sales Amount`) | 40.74 | 104.02 | 2.55x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | All (13 cols) | 16.14 | 36.49 | 2.26x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 1 col (`Amount`) | 14.51 | 36.20 | 2.49x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 2 cols (`ID`, `Amount`) | 14.70 | 35.70 | 2.43x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | All (22 cols) | 6.95 | 30.67 | 4.41x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 1 col (`Value`) | 5.45 | 30.24 | 5.54x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 2 cols (`OpportunitySeq`, `Value`) | 5.81 | 33.69 | 5.80x |

Passing column names to `bloodpbi` skips dictionary decoding, bit-unpacking, and Arrow buffer allocation for unselected columns, whereas `pbixray.get_table(table)[columns]` decodes every column before slicing the DataFrame.

## Peak Memory

Measured in isolated child processes (`VmHWM` from `/proc/self/status` for Python probes and `ru_maxrss` from `RUSAGE_CHILDREN` for CLI subprocesses).

### Sample Corpus (91 tables, 891,795 rows)

| Runner | Peak RSS (MiB) | Elapsed (ms) |
| --- | ---: | ---: |
| `bloodpbi` (C library, Arrow IPC stream) | 99.23 | 184.48 |
| `bloodpbi` (C library, `ArrowArrayStream` + PyArrow) | 110.62 | 206.52 |
| `pbixray` (`get_table`) | 300.28 | 930.81 |

Re-opening each table individually with `TableStream` (91 opens) peaks at `104.46 MiB` in `1,390.96 ms`.

### 10 GiB Sparse ZIP64 (512 MiB Address Cap)

| Runner | Status | Peak RSS (MiB) | Elapsed (ms) | Notes |
| --- | --- | ---: | ---: | --- |
| `bloodpbi` CLI (`inspect`) | ok | 22.68 | 0.92 | `pread` ZIP64 + ABF directory |
| `bloodpbi` CLI (`export-table` Parquet) | ok | 22.68 | 24.72 | Streaming Parquet V2 |
| `bloodpbi` CLI (`export-table` Arrow IPC) | ok | 22.69 | 10.52 | Streaming Arrow IPC (`--out -` pipe: `22.55 MiB`, `8.96 ms`) |
| `bloodpbi` CLI (`export-tables` Parquet) | ok | 22.59 | 25.98 | Single-pass multi-table Parquet V2 |
| `bloodpbi` C library (streaming IPC) | ok | 54.68 | 14.36 | 200,000 rows streamed over `mmap` |
| `pbixray` (default) | failed | 111.08 | 0.12 | `MemoryError` under 512 MiB `RLIMIT_AS` |

The test fixture places a 10.00 GiB sparse zero hole inside the uncompressed `DataModel` entry (using 0.95 MiB of disk blocks). `bloodpbi` seeks via the ZIP64 central directory and ABF virtual directory without reading unreferenced spans. Under a 512 MiB virtual address space cap, `pbixray.PBIXRay(str(sparse_path))` raises `MemoryError` when allocating an in-memory buffer for `DataModel`, whereas passing `on_disk=True` to `pbixray` avoids the RAM allocation by writing a 10 GiB temporary file to disk.

## Feature Comparison

| Capability | `bloodpbi` | `pbixray` |
| --- | --- | --- |
| License | MIT (`docs/license_audit.json`) | MIT |
| Implementation | Blood (`v0.0.29`) | Python with Cython and C extensions (`xpress9`, `xmhuffman`, `kaitaistruct`) |
| `.pbix` and ZIP64 (> 4 GiB) | Positioned `pread` or `mmap` streaming | In-memory buffer, or `on_disk=True` temporary disk copy |
| `.pbit` Templates | Yes (`DataModelSchema`, `Report/Layout`, `DataMashup`) | No |
| `.pbip` Projects (`definition/*.tmdl`, PBIR) | Yes | No |
| Standalone `model.bim`, `database.json`, `definition/*.tmdl`, `.vpax`, `DataMashup`, `.abf`, `metadata.sqlitedb` | Yes | No (expects `.pbix`) |
| Power BI Paginated Reports (`.rdl`) | Yes (datasources, datasets, SQL / DAX / MDX queries, parameters, layout, and field audit) | No |
| Power BI Dataflows (`model.json`, Fabric Gen2 `*.Dataflow`, `.pq`) | Yes | No |
| Report Visuals and PBIR Decoding | Yes (`Report/Layout` and PBIR `visual.json` / `page.json`) | No |
| PBIR Report Rewriting | `rewrite-report` (`--out-dir` or `--in-place`, plus C11 and WebAssembly) | No |
| Model and Report Auditing | 14 rules (broken visuals and DAX refs, unused columns and measures, hidden-only columns, auto date/time, RLS and OLS checks, storage size) | VertiPaq size statistics |
| M / DAX / Native SQL / MDX Expression Extraction | `expressions` JSONL stream and `expressions` catalog table | Python properties for Power Query M, M parameters, DAX measures, and calculated columns |
| TMDL, TMSL, and VPAX Conversion | `convert-tmdl`, `convert-bim`, and row-free `export-vpax` | No |
| Cross-Format Model and Report Diffing | `diff` across `.pbix`, `.pbit`, `.pbip`, `.vpax`, `.rdl`, `model.bim`, and TMDL | No |
| Table Row Output Formats | `ArrowArrayStream`, Arrow IPC (`ipc`, `ipc_batches`, `--out -`), and Parquet V2 | pandas DataFrames (`get_table`) |
| Column Projection Before Decode | `--column` CLI flag and `columns` C ABI parameter | No (decodes full table first) |
| Metadata Output Formats | JSON, JSONL, `ArrowArrayStream`, and 13-table Arrow IPC / Parquet catalog | pandas DataFrames and numpy arrays |
| Targets | Native CLI (`bloodpbi` / `bloodpbi.exe`), C11 shared library (`libbloodpbi.so` / `.dylib` / `bloodpbi.dll`), WebAssembly (`bloodpbi.wasm`) | Prebuilt Python wheel (`pip` / `uv`) |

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
| Blood Compiler | `v0.0.29` (`--release --opt 3 --lto thin`) |
| Python | `3.14.3` |
| `pbixray` / `polars` / `pyarrow` / `duckdb` | `0.15.6` / `2.2.0` / `27.0.0` / `2.0.1` |
| Iterations | 1 warmup iteration followed by 5 timed iterations per workload |

Reproduce from the repository root with `just bench` (or `uv run --offline --with duckdb --with polars --with pyarrow --with pbixray python3 tests/benchmark_pbixray.py` against prebuilt binaries in `build/`). `tests/benchmark_pbixray.py` accepts `--iterations N`, `--warmup N`, `--json`, and `--quick`.
