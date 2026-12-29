# Benchmarks

Latency, column projection, and resident memory measurements comparing `bloodpbi` and `pbixray` on the 11 model-bearing MIT `.pbix` samples in `fixtures/mit-samples/` (26.61 MB total, 91 data tables, 891,795 rows) and a 10.00 GiB sparse ZIP64 `.pbix` archive.

## Correctness Checks

Before measuring timings, the pytest suite in `tests/` compares decoded output against external engines:

- `tests/test_phase2_rows.py::test_every_sample_row_matches_pbixray` compares all 91 data-bearing tables (`891,795` rows) across the 11 sample `.pbix` files against `pyarrow.Table.from_pandas(reference.get_table(table_name), preserve_index=False)`, checking table names, column names and order, Arrow types, per-column `NULL` counts, and cell values.
- `tests/test_phase2_rows.py`, `tests/test_parquet_v2.py`, and `tests/test_arrow_c_stream.py` check that the CLI (files and `--out -` stdout pipes), C11 shared library (`ArrowArrayStream` and IPC or Parquet chunks), and WebAssembly module emit matching rows, and read the exported files and streams with PyArrow, Polars, and DuckDB.

## Environment

Measurements below were recorded on the following machine:

| Component | Version or Specification |
| --- | --- |
| CPU | AMD Ryzen 7 9800X3D 8-Core Processor (`x86_64`, 16 logical CPUs) |
| Operating System | Linux `7.3.10-1-omarchy` |
| Blood Compiler | `v0.0.26` (`--release --opt 3 --lto thin`) |
| Python | `3.14.3` |
| `pbixray` | `0.15.6` |
| `polars` | `2.2.0` |
| `pyarrow` | `27.0.0` |
| `duckdb` | `2.0.1` |

Run the benchmark suite (1 warmup iteration followed by 5 timed iterations per workload) from the repository root:

```bash
just bench
```

In an offline environment with cached `uv` wheels, run the script directly against prebuilt binaries in `build/`:

```bash
uv run --offline --with duckdb --with polars --with pyarrow --with pbixray python3 tests/benchmark_pbixray.py
```

`tests/benchmark_pbixray.py` accepts `--iterations N`, `--warmup N`, `--json` for machine-readable output, and `--quick` for the smoke check run by `tests/test_benchmark_pbixray.py` during `just pytest`.

## Results

### Metadata and Catalog

Workload 1 decodes all 11 model-bearing `.pbix` files in `fixtures/mit-samples/` (26.61 MB on disk). For `bloodpbi`, the benchmark measures C ABI `inspect_bytes` over read-only `mmap` slices (decoding the semantic model, report visuals, PBIR definitions, M queries, and VertiPaq `.idfmeta` footprints), C ABI `export_all_catalog(..., "ipc")` producing all 12 catalog and audit tables in Arrow IPC format, and 11 separate `bloodpbi inspect` CLI subprocess calls. For `pbixray`, the benchmark opens `PBIXRay(str(path))` and reads its 9 metadata properties (`.tables`, `.schema`, `.dax_measures`, `.dax_columns`, `.power_query`, `.m_parameters`, `.statistics`, `.relationships`, `.rls`).

| Implementation | Median (ms) | Min (ms) | Max (ms) | Throughput (MB/s) | Ratio vs `pbixray` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `bloodpbi` C ABI (`mmap` + `inspect_bytes`) | 117.24 | 114.88 | 122.12 | 226.99 | 1.48x |
| `bloodpbi` C ABI (`mmap` + `export_all_catalog` IPC) | 116.84 | 116.69 | 118.45 | 227.78 | 1.49x |
| `bloodpbi` CLI (`inspect` subprocess per file) | 138.00 | 137.64 | 140.01 | 192.84 | 1.26x |
| `pbixray` (`PBIXRay` + 9 metadata properties) | 174.05 | 171.05 | 190.06 | 152.90 | 1.00x |

### All Tables

Workload 2 extracts every row of all 91 data-bearing tables across the 11 `.pbix` files (891,795 rows total). For `bloodpbi`, the benchmark measures `ArrowArrayStream` on `ModelSession` (`bloodpbi_model_arrow_stream_open`, 11 archive opens imported via `RecordBatchReader._import_from_c` into PyArrow and Polars), `ModelSession` Arrow IPC (`bloodpbi_model_next_into`, 11 archive opens), and stateless single-table `TableStream` (91 separate archive opens, one per table). For `pbixray`, one `PBIXRay(str(path))` instance is opened per file (11 opens) and `.get_table(table_name)` is called for each table, timed both as pandas DataFrames and converted to Arrow via `pyarrow.Table.from_pandas(..., preserve_index=False)`.

| Implementation | Median (ms) | Min (ms) | Max (ms) | Rows/s | vs `pbixray` (pandas) | vs `pbixray` (Arrow) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `bloodpbi` C ABI `ArrowArrayStream` (11 opens to PyArrow) | 143.69 | 143.06 | 144.33 | 6,206,147 | 6.21x | 9.07x |
| `bloodpbi` C ABI `ArrowArrayStream` (11 opens to Polars) | 151.61 | 151.15 | 152.99 | 5,882,223 | 5.89x | 8.60x |
| `bloodpbi` C ABI `ModelSession` IPC (11 opens to PyArrow) | 155.47 | 155.28 | 156.85 | 5,736,182 | 5.74x | 8.38x |
| `bloodpbi` C ABI `ModelSession` IPC (11 opens to Polars) | 168.56 | 167.22 | 170.00 | 5,290,724 | 5.30x | 7.73x |
| `bloodpbi` C ABI `TableStream` (91 opens to Polars) | 1,227.61 | 1,214.41 | 1,229.02 | 726,448 | 0.73x | 1.06x |
| `pbixray` (11 cached opens to pandas) | 892.81 | 886.63 | 914.36 | 998,862 | 1.00x | 1.46x |
| `pbixray` (11 cached opens to PyArrow) | 1,303.10 | 1,281.22 | 1,341.40 | 684,364 | 0.69x | 1.00x |

`TableStream` re-opens the ZIP archive, XPress9 stream, and `metadata.sqlitedb` catalog on every table call (91 times instead of 11), so multi-table callers should open one `ModelSession` per file (`bloodpbi_model_*` in C or `bloodpbi export-tables` on the CLI).

### Column Projection

Workload 3 compares single-table extraction on four tables in the MIT corpus across full table reads and 1-column or 2-column projections (`open_table_arrow_reader(..., columns=[...])` into Polars vs `pbixray.PBIXRay(path).get_table(table)[columns]`).

| Table | Rows | Projection | `bloodpbi` (ms) | `pbixray` (ms) | Ratio vs `pbixray` | `bloodpbi` vs Full |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | All (16 cols) | 38.84 | 337.20 | 8.68x | 1.00x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 34.13 | 331.77 | 9.72x | 1.14x |
| `Adventure_Works_DW_2020.pbix::Sales` | 121,253 | 2 cols (`OrderDateKey`, `Sales Amount`) | 35.70 | 333.91 | 9.35x | 1.09x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | All (15 cols) | 42.94 | 105.32 | 2.45x | 1.00x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 1 col (`Sales Amount`) | 38.98 | 105.81 | 2.71x | 1.10x |
| `2026_AdventureWorks_Sales.pbix::Sales` | 121,253 | 2 cols (`OrderDateKey`, `Sales Amount`) | 39.71 | 110.00 | 2.77x | 1.08x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | All (13 cols) | 16.64 | 40.54 | 2.44x | 1.00x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 1 col (`Amount`) | 16.41 | 44.94 | 2.74x | 1.01x |
| `Sales_and_Returns_201912.pbix::Customer` | 29,875 | 2 cols (`ID`, `Amount`) | 15.80 | 42.80 | 2.71x | 1.05x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | All (22 cols) | 8.62 | 39.56 | 4.59x | 1.00x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 1 col (`Value`) | 7.26 | 43.58 | 6.00x | 1.19x |
| `2026_Regional_Sales.pbix::Opportunities` | 20,000 | 2 cols (`OpportunitySeq`, `Value`) | 6.64 | 37.34 | 5.63x | 1.30x |

Passing column names to `bloodpbi` skips dictionary decoding, bit-unpacking, and Arrow buffer allocation for unselected columns, whereas `pbixray.get_table(table)[columns]` decodes every column before slicing the DataFrame.

### Memory Usage

Workload 4 measures peak resident memory in isolated child processes (`VmHWM` from `/proc/self/status` for Python probes and `ru_maxrss` from `RUSAGE_CHILDREN` for CLI subprocesses).

#### Sample Corpus

| Implementation | Tables | Rows | Elapsed (ms) | Peak RSS (MiB) |
| --- | ---: | ---: | ---: | ---: |
| `bloodpbi` C ABI `ModelSession` (`mmap` `ipc_batches`) | 91 | 891,795 | 203.75 | 93.27 |
| `bloodpbi` C ABI `ArrowArrayStream` (`mmap` + PyArrow) | 91 | 891,795 | 234.84 | 112.38 |
| `bloodpbi` C ABI `TableStream` (`mmap` `ipc_batches`) | 91 | 891,795 | 1,538.81 | 119.14 |
| `pbixray` (`get_table`) | 91 | 891,795 | 1,032.22 | 299.52 |

#### 10 GiB Sparse ZIP64

| Implementation | Status | Elapsed (ms) | Peak RSS (MiB) | Notes |
| --- | --- | ---: | ---: | --- |
| `bloodpbi` CLI `inspect` | ok | 1.08 | 22.73 | `pread` ZIP64 + ABF directory |
| `bloodpbi` CLI `export-table` (parquet) | ok | 29.27 | 22.00 | Streaming Parquet V2 |
| `bloodpbi` CLI `export-table` (ipc) | ok | 10.55 | 22.56 | Streaming Arrow IPC |
| `bloodpbi` CLI `export-table` (`--out -` ipc) | ok | 9.76 | 22.18 | Stdout Arrow IPC pipe |
| `bloodpbi` CLI `export-tables` (parquet) | ok | 29.66 | 22.21 | Single-pass multi-table Parquet V2 |
| `bloodpbi` C ABI (`mmap` stream `ipc_batches`) | ok | 12.31 | 54.80 | 200,000 rows streamed |
| `pbixray` (512 MiB `RLIMIT_AS` cap) | failed | 0.20 | 110.99 | `MemoryError` |

The test fixture builds a sparse ZIP64 `.pbix` with a 10.00 GiB zero hole inside the uncompressed `DataModel` entry (using 0.95 MiB of disk blocks). `bloodpbi` seeks via the ZIP64 central directory and ABF virtual directory without reading unreferenced spans. Under a 512 MiB virtual address space cap (`RLIMIT_AS`), `pbixray.PBIXRay(str(sparse_path))` raises `MemoryError` when allocating an in-memory buffer for the 10 GiB `DataModel` entry, whereas passing `on_disk=True` to `pbixray` avoids the RAM allocation by writing a 10 GiB temporary file to disk.

## Implementation Factors

Three choices in `bloodpbi` drive the numbers above:

1. **ABF tail window and forward cursor**: `bloodpbi` locates the ZIP or ZIP64 central directory at the end of the file (`pread` in `pkg/cli`, borrowed `mmap` slices in `pkg/cabi`), reads the ABF directory offsets, and keeps up to 32 MiB of the final decoded XPress9 tail on `Catalog`. Models up to 32 MiB read their VertiPaq segments from that window without a second XPress9 pass, while larger models sort tables by ascending ABF byte offset and advance one forward `CatalogCursor`.
2. **Pre-decode column projection**: `TablePlanner` resolves only the requested columns before reading VertiPaq files, skipping `.idfmeta`, `.dictionary`, and `.idf` entries for unrequested columns.
3. **Direct Arrow buffer assembly**: VertiPaq RLE and bit-packed segments decode straight into nullable Arrow buffers (`Int64`, `Float64`, `Boolean`, `Decimal128(38, 4)`, `Timestamp`, and `LargeUtf8`) in fixed-size batches (default 65,536 rows) and hand those buffers to callers through `struct ArrowArrayStream`, Arrow IPC streams, or Parquet files without intermediate row objects.

## Feature Comparison

| Capability | `bloodpbi` | `pbixray` |
| --- | --- | --- |
| License | MIT (`docs/license_audit.json`) | MIT |
| Implementation | Blood (`v0.0.26`) | Python with Cython and C extensions (`xpress9`, `xmhuffman`, `kaitaistruct`) |
| `.pbix` and ZIP64 (> 4 GiB) | Positioned `pread` or `mmap` streaming | In-memory buffer, or `on_disk=True` temporary disk copy |
| `.pbit` Templates | Yes (`DataModelSchema`, `Report/Layout`, `DataMashup`) | No |
| `.pbip` Projects (`definition/*.tmdl`, PBIR) | Yes | No |
| Standalone `model.bim`, `definition/*.tmdl`, `DataMashup`, `.abf`, `metadata.sqlitedb` | Yes | No (expects `.pbix`) |
| Power BI Dataflows (`model.json`, Fabric Gen2 `*.Dataflow`, `.pq`) | Yes | No |
| Report Visuals and PBIR Decoding | Yes (`Report/Layout` and PBIR `visual.json` / `page.json`) | No |
| Model and Report Auditing | 11 rules (broken visuals, unused columns, auto date/time, RLS checks, storage size) | VertiPaq size statistics |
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
