# Benchmarks

Speed, column projection, and peak memory measurements comparing `bloodpbi` against [`pbixray`](https://github.com/Hugoberry/pbixray) (`0.15.6`) across four corpora:

- **NYC Yellow Taxi (`NYCTaxi_38M.pbix`)**: `292.34 MB`, 7 tables, `38,311,615` rows.
- **NOAA Weather (`Weather_22M.pbix`)**: `345.64 MB`, 6 tables, `21,704,290` rows.
- **CI MIT samples (`fixtures/mit-samples/`)**: 11 `.pbix` files (`26.61 MB`), 91 tables, `891,795` rows.
- **Sparse ZIP64 stress test**: `10.00 GiB` `.pbix` archive under a `512 MiB` address-space cap.

## Summary

| Workload | `bloodpbi` | `pbixray` `0.15.6` | Result |
| --- | ---: | ---: | ---: |
| Export 38.3M rows (`NYCTaxi_38M.pbix`) to Arrow / DuckDB | 4.85 s | 32.65 s | 6.73x faster |
| Export 38.3M rows (`NYCTaxi_38M.pbix`) to Zstd Parquet | 9.85 s | 35.89 s | 3.65x faster |
| Project 1 / 2 cols on 38.31M-row `FactTrips` | 1.56 s / 1.76 s | 33.11 s / 30.07 s | 21.18x / 17.05x faster |
| Peak memory on 38.3M rows (all Parquet / `inspect`) | 571.6 MiB / 94.5 MiB | 12,716.0 MiB | 22.25x to 134.63x lower |
| Export 21.7M rows (`Weather_22M.pbix`) to Arrow / Polars | 3.88 s | 16.01 s | 4.13x faster |
| Export 21.7M rows (`Weather_22M.pbix`) to Zstd Parquet | 9.56 s | 19.86 s | 2.08x faster |
| Project 1 / 2 cols on 21.68M-row `FactWeather` | 1.11 s / 1.16 s | 12.25 s / 12.11 s | 11.04x / 10.48x faster |
| Peak memory on 21.7M rows (all Parquet / `inspect`) | 586.6 MiB / 86.3 MiB | 6,532.5 MiB | 11.14x to 75.68x lower |
| Read metadata across 11 CI sample `.pbix` files | 131.1 ms | 179.5 ms | 1.37x faster |
| Read all 91 CI sample tables (891,795 rows) to Arrow | 142.1 ms | 1,317.8 ms | 9.27x faster |
| Stream a 10 GiB ZIP64 `.pbix` (512 MiB cap) | 22.6 MiB | `MemoryError` | Bounded memory |

## NYC Yellow Taxi (38.3M Rows)

- **Archive**: `NYCTaxi_38M.pbix` (`292.34 MB`, 7 tables, `38,311,615` rows; local fixture not committed to this repository).
- **Source**: 2023 NYC TLC Yellow Taxi Trip Records and zone lookup, compressed with Analysis Services `msmdsrv.exe` XPress9 VertiPaq.
- **Verification**: Every exported table and column (including DAX calculated columns and `BoroughSummary`) is reconciled in DuckDB for exact row counts, non-null counts, sums, mins, and maxes before timing (`1` warmup + `3` timed runs in isolated child processes via `just bench-large`).

### Full Export (7 Tables, 38,311,615 Rows)

| Runner | Median (ms) | Rows/s | vs `pbixray` |
| --- | ---: | ---: | ---: |
| `bloodpbi` C ABI (`ArrowArrayStream` -> DuckDB) | 4,847.93 | 7,902,679 | 6.73x vs Arrow |
| `bloodpbi` C ABI (`ArrowArrayStream` -> PyArrow) | 5,599.55 | 6,841,916 | 5.83x vs Arrow |
| `bloodpbi` C ABI (`ArrowArrayStream` -> Polars) | 5,752.91 | 6,659,514 | 5.68x vs Arrow |
| `bloodpbi` CLI (`export-tables` -> Zstd Parquet V2) | 9,846.16 | 3,891,021 | 3.65x vs Parquet |
| `pbixray` (`get_table` -> PyArrow) | 32,648.41 | 1,173,460 | baseline |
| `pbixray` (`get_table` -> pandas) | 35,097.60 | 1,091,574 | baseline |
| `pbixray` (`get_table` -> Zstd Parquet) | 35,892.36 | 1,067,403 | baseline |

### Column Projection (`FactTrips`, 38,310,226 Rows, 19 Columns)

| Projection | `bloodpbi` Polars (ms) | `bloodpbi` Parquet (ms) | `pbixray` (ms) | vs `pbixray` | `bloodpbi` vs Full (Polars) |
| --- | ---: | ---: | ---: | ---: | ---: |
| All (19 cols) | 5,431.79 | 9,857.23 | 31,435.62 | 5.79x | 1.00x |
| 1 col (`total_amount`) | 1,563.00 | 1,969.69 | 33,110.14 | 21.18x | 3.48x |
| 2 cols (`pickup_date_key`, `total_amount`) | 1,763.19 | 2,272.94 | 30,070.13 | 17.05x | 3.08x |

### Peak Memory (38.3M Rows, Isolated Subprocesses)

| Runner | Elapsed (ms) | Peak RSS (MiB) | vs `pbixray` RSS |
| --- | ---: | ---: | ---: |
| `bloodpbi` CLI (`inspect`) | 2,006.53 | 94.45 | 134.63x lower |
| `bloodpbi` CLI (`export-table` 1-col Zstd Parquet) | 1,922.16 | 122.23 | 104.03x lower |
| `bloodpbi` CLI (`export-tables` all 38.3M rows Zstd Parquet) | 9,739.72 | 571.57 | 22.25x lower |
| `bloodpbi` C ABI (`ArrowArrayStream` batch scan) | 4,694.72 | 904.28 | 14.06x lower |
| `bloodpbi` C ABI (`ArrowArrayStream` -> Polars materialized) | 5,506.01 | 6,852.53 | 1.86x lower |
| `pbixray` (`get_table`, all 7 tables) | 30,870.13 | 12,715.99 | baseline |

### Metadata Decode (292.34 MB `.pbix`)

| Runner | Median (ms) | Throughput (MB/s) | Speedup vs `pbixray` |
| --- | ---: | ---: | ---: |
| `bloodpbi` C ABI (`mmap inspect_bytes`) | 1,919.37 | 152.31 | 0.58x |
| `bloodpbi` CLI (`inspect`) | 1,950.14 | 149.91 | 0.57x |
| `bloodpbi` C ABI (13-table Arrow catalog) | 1,978.69 | 147.75 | 0.56x |
| `pbixray` (`PBIXRay` + 9 metadata properties) | 1,115.53 | 262.07 | baseline |

On `NYCTaxi_38M.pbix`, `pbixray` metadata decode is faster because it decompresses the XPress9 stream via the C `xpress9` extension and reads only `metadata.sqlitedb`, whereas `bloodpbi` decodes the pure-Blood XPress9 stream together with report visuals, Power Query M, and physical VertiPaq storage footprints while staying at `94.45 MiB` peak RSS.

## NOAA Weather (21.7M Rows)

- **Archive**: `Weather_22M.pbix` (`345.64 MB`, 6 tables, `21,704,290` rows; local fixture not committed to this repository).
- **Source**: CC-BY-4.0 Google COVID-19 Open Data / NOAA GHCN-D weather dataset, compressed with Analysis Services `msmdsrv.exe` XPress9 VertiPaq.
- **Verification**: Every exported table and column (including DAX calculated columns and `CountrySummary`) is reconciled in DuckDB for exact row counts, non-null counts, sums, mins, and maxes before timing (`1` warmup + `3` timed runs via `just bench-large`).

### Full Export (6 Tables, 21,704,290 Rows)

| Runner | Median (ms) | Rows/s | vs `pbixray` |
| --- | ---: | ---: | ---: |
| `bloodpbi` C ABI (`ArrowArrayStream` -> Polars) | 3,875.14 | 5,600,899 | 4.13x vs Arrow |
| `bloodpbi` C ABI (`ArrowArrayStream` -> DuckDB) | 4,491.93 | 4,831,845 | 3.57x vs Arrow |
| `bloodpbi` C ABI (`ArrowArrayStream` -> PyArrow) | 4,675.12 | 4,642,514 | 3.43x vs Arrow |
| `bloodpbi` CLI (`export-tables` -> Zstd Parquet V2) | 9,561.50 | 2,269,966 | 2.08x vs Parquet |
| `pbixray` (`get_table` -> pandas) | 13,416.07 | 1,617,783 | baseline |
| `pbixray` (`get_table` -> PyArrow) | 16,013.78 | 1,355,351 | baseline |
| `pbixray` (`get_table` -> Zstd Parquet) | 19,856.35 | 1,093,065 | baseline |

### Column Projection (`FactWeather`, 21,680,590 Rows, 15 Columns)

| Projection | `bloodpbi` Polars (ms) | `bloodpbi` Parquet (ms) | `pbixray` (ms) | vs `pbixray` | `bloodpbi` vs Full (Polars) |
| --- | ---: | ---: | ---: | ---: | ---: |
| All (15 cols) | 3,596.68 | 7,919.76 | 12,694.33 | 3.53x | 1.00x |
| 1 col (`average_temperature_celsius`) | 1,109.12 | 1,443.85 | 12,246.72 | 11.04x | 3.24x |
| 2 cols (`date_key`, `average_temperature_celsius`) | 1,155.42 | 1,701.22 | 12,114.01 | 10.48x | 3.11x |

### Peak Memory (21.7M Rows, Isolated Subprocesses)

| Runner | Elapsed (ms) | Peak RSS (MiB) | vs `pbixray` RSS |
| --- | ---: | ---: | ---: |
| `bloodpbi` CLI (`inspect`) | 1,406.32 | 86.32 | 75.68x lower |
| `bloodpbi` CLI (`export-table` 1-col Zstd Parquet) | 1,452.35 | 134.99 | 48.39x lower |
| `bloodpbi` CLI (`export-tables` all 21.7M rows Zstd Parquet) | 7,603.97 | 586.59 | 11.14x lower |
| `bloodpbi` C ABI (`ArrowArrayStream` batch scan) | 3,497.55 | 970.19 | 6.73x lower |
| `bloodpbi` C ABI (`ArrowArrayStream` -> Polars materialized) | 4,133.22 | 4,552.21 | 1.44x lower |
| `pbixray` (`get_table`, all 6 tables) | 16,864.37 | 6,532.46 | baseline |

### Metadata Decode (345.64 MB `.pbix`)

| Runner | Median (ms) | Throughput (MB/s) | Speedup vs `pbixray` |
| --- | ---: | ---: | ---: |
| `bloodpbi` C ABI (`mmap inspect_bytes`) | 1,474.80 | 234.37 | 1.58x |
| `bloodpbi` C ABI (13-table Arrow catalog) | 1,588.46 | 217.60 | 1.47x |
| `bloodpbi` CLI (`inspect`) | 2,245.71 | 153.91 | 1.04x |
| `pbixray` (`PBIXRay` + 9 metadata properties) | 2,329.26 | 148.39 | baseline |

## CI Regression Corpus (11 MIT Samples and 10 GiB Sparse ZIP64)

The committed CI suite in `fixtures/mit-samples/` covers 11 model-bearing `.pbix` files (26.61 MB on disk, 91 data tables, 891,795 rows) plus a synthetic 10.00 GiB sparse ZIP64 archive checked under a 512 MiB address-space cap on every build (`just bench`).

### Metadata and Catalog (11 `.pbix` Files, 26.61 MB)

| Runner | Median (ms) | Throughput (MB/s) | Speedup vs `pbixray` |
| --- | ---: | ---: | ---: |
| `bloodpbi` (C library, JSON metadata) | 131.09 | 203.01 | 1.37x |
| `bloodpbi` (C library, 13-table Arrow catalog) | 133.92 | 198.72 | 1.34x |
| `bloodpbi` (CLI `inspect`, 11 runs) | 141.50 | 188.07 | 1.27x |
| `pbixray` (9 metadata properties) | 179.51 | 148.25 | baseline |

### All 91 Sample Tables (891,795 Rows)

| Runner | Median (ms) | Rows/s | Peak RSS (MiB) | vs `pbixray` (Arrow) |
| --- | ---: | ---: | ---: | ---: |
| `bloodpbi` (C library to PyArrow) | 142.09 | 6,276,323 | 110.62 | 9.27x |
| `bloodpbi` (C library to Polars) | 154.75 | 5,762,822 | 99.23 (IPC) | 8.52x |
| `pbixray` (to pandas) | 881.20 | 1,012,021 | 300.28 | baseline |
| `pbixray` (to PyArrow) | 1,317.81 | 676,727 | 300.28 | baseline |

### Sample Column Projection

| Table | Rows | Projection | `bloodpbi` (ms) | `pbixray` (ms) | Speedup vs `pbixray` |
| --- | ---: | --- | ---: | ---: | ---: |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | All (16 cols) | 39.42 | 326.99 | 8.30x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 33.97 | 322.00 | 9.48x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | All (15 cols) | 42.03 | 105.38 | 2.51x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 40.42 | 105.54 | 2.61x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | All (13 cols) | 16.14 | 36.49 | 2.26x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 1 col (`Amount`) | 14.51 | 36.20 | 2.49x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | All (22 cols) | 6.95 | 30.67 | 4.41x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 1 col (`Value`) | 5.45 | 30.24 | 5.54x |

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
| Implementation | Blood (`v0.0.30`) | Python with Cython and C extensions (`xpress9`, `xmhuffman`, `kaitaistruct`) |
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
| Targets | Native CLI (`bloodpbi` / `bloodpbi.exe`), binary PyPI wheels (`uv tool install` / `pip install`), C11 shared library (`libbloodpbi.so` / `libbloodpbi.dylib` / `bloodpbi.dll`), WebAssembly (`bloodpbi.wasm`) | Prebuilt Python wheel (`pip` / `uv`) |

### Trade-offs

- **`bloodpbi`** fits Arrow, Parquet, Polars, and DuckDB workflows, bounded-memory reads on multi-gigabyte `.pbix` archives, `.pbit` and `.pbip` projects, report visual auditing, TMDL conversion, semantic model diffs, and non-Python hosts (CLI, C11 FFI, and WebAssembly).
- **`pbixray`** provides an in-process Python API (`import pbixray`) returning pandas DataFrames without invoking a subprocess or C ABI.

## Why It Is Fast

1. **Bounded XPress9 checkpoints and multi-table staging**: `bloodpbi` seeks via the ZIP or ZIP64 central directory (`pread` in `pkg/cli`, borrowed `mmap` slices in `pkg/cabi`). It caches up to 32 MiB of the decoded XPress9 tail, records 16 MiB checkpoints across uncached prefixes, and stages upcoming table entries within a 32 MiB window so multi-table exports avoid full-stream rewinds.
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
| Iterations | 1 warmup iteration followed by 3 timed iterations (`bench-large`) or 5 (`bench`) |

Reproduce the large-corpus measurements with `just bench-large` (automatically benchmarks both `Weather_22M.pbix` and `NYCTaxi_38M.pbix` under `~/Windows/pbi-bench-factory/artifacts/` when present, or the single archive in `$BLOODPBI_LARGE_CORPUS`, and skips cleanly when absent in CI). `tests/benchmark_large_corpus.py` accepts `--path PATH`, `--table NAME`, `--one-col COL`, `--two-cols C1,C2`, `--iterations N`, `--warmup N`, `--json`, `--quick`, and `--skip-pbixray`.

Reproduce the CI sample corpus measurements from the repository root with `just bench` (or `uv run --offline --with duckdb --with polars --with pyarrow --with pbixray python3 tests/benchmark_pbixray.py` against prebuilt binaries in `build/`). `tests/benchmark_pbixray.py` accepts `--iterations N`, `--warmup N`, `--json`, and `--quick`.
