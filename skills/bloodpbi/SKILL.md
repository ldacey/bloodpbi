---
name: bloodpbi
description: >-
  Inspect, audit, diff, convert, rewrite PBIR reports, and extract metadata, expressions, VPAX metrics,
  and stored VertiPaq table rows from Power BI files and project folders (.pbix, .pbit, .pbip, model.bim,
  Tabular Editor database.json folders, definition/*.tmdl, .vpax, Report/Layout, PBIR visual.json, .rdl,
  DataMashup, Dataflow model.json, *.Dataflow, .pq, .abf, metadata.sqlitedb) using bloodpbi, DuckDB, and
  Polars. Use whenever a task touches Power BI artifacts, paginated reports, dataflows, or VertiPaq models.
---

# bloodpbi Workflow Guide

Never unzip `.pbix` or `.pbit` archives by hand, never write ad-hoc UTF-16LE parsers for `Report/Layout`, and never open compressed `DataModel` ABF blobs with `sqlite3`. Run `bloodpbi` once in the narrowest mode that answers the question and query the typed Parquet or Arrow IPC outputs with DuckDB or Polars.

## 1. Pick the Right Command First

Check `command -v bloodpbi` first (install with `uv tool install bloodpbi`, run one-off with `uvx bloodpbi`, or use `./build/bloodpbi` inside a `bloodpbi` checkout after building with `just release`).

| Task | Fastest Path | Avoid |
|---|---|---|
| Triage one report for broken visuals, broken DAX refs, bad relationships, empty RLS, unused columns or measures, hidden-only columns, and wasted bytes | `bloodpbi audit <path>` (`--jsonl` for streaming, `--fail-on-error` in CI) | Reading full `inspect` JSON into context when you only need health counts and findings |
| Query tables, columns, measures, visuals, lineage, RLS, or storage across one or many reports | `bloodpbi export-catalog --out-dir <dir>/<slug> --format parquet <path>` once per artifact, then query `<dir>/*/*.parquet` in DuckDB or `polars.scan_parquet` | Loading multi-megabyte `inspect` JSON into the prompt or re-decoding the `.pbix` for each question |
| Read stored rows of **one** table | `bloodpbi export-table --table <t> --column <c1> --column <c2> --out <out.parquet> <path>` (or `--out -` for an Arrow IPC pipe) | Decoding all columns when a query only needs two or three (`--column` skips untouched `.dictionary` and `.idf` segments before decode) |
| Read stored rows of **two or more** tables from one `.pbix` or `.abf` | `bloodpbi export-tables --out-dir <dir> --format parquet <path>` (pass repeatable `--table <t>` for a subset) | Looping `bloodpbi export-table` per table, which re-opens ZIP/ABF/XPress9 and re-parses `metadata.sqlitedb` every time |
| Extract M, DAX, native SQL, and MDX (including `.rdl` dataset queries) for translation or lineage in `bloodglot` | `bloodpbi expressions <path> \| bloodglot batch --to <dialect>` (or `catalog/expressions.ipc` into `bloodglot batch --ipc`) | Scraping expressions from `inspect` JSON, `.rdl` XML, or `.tmdl` files with regex |
| Convert `.pbix`, `.pbit`, `database.json`, or `model.bim` to Git-tracked TMDL and verify parity | `bloodpbi convert-tmdl --out-dir <dir> <path>` then `bloodpbi diff <path> <dir>/definition` | Pointing `--out-dir` at a folder that already contains `definition/` (`convert-tmdl` exits `2` to prevent mixed files) |
| Compile `definition/*.tmdl`, Tabular Editor `database.json` folders, or `.pbix` into a single `model.bim` | `bloodpbi convert-bim --out <out.bim\|-> <path>` then `bloodpbi diff <path> <out.bim>` | Hand-merging split Tabular Editor JSON files or stripping lossless TOM fields (`calculationGroup`, `refreshPolicy`, `dataSources`, `perspectives`, `cultures`, `functions`) |
| Share row-free VertiPaq metrics and model schema for DAX Studio, Bravo, or Tabular Editor offline | `bloodpbi export-vpax --out <out.vpax\|-> <path>` | Sharing raw `.pbix` or `.abf` files containing confidential table rows when only column sizes, `VALUE` vs `HASH` encoding, and `.idfmeta` segment metrics are needed |
| Compare two report versions across formats (`.pbix` vs `.pbip`, `.pbit`, `model.bim`, or TMDL) | `bloodpbi diff <before> <after>` | Text-diffing raw `model.bim`, TMDL, or `inspect` JSON (which produces false diffs on `rowNumber` columns, `lineage_tag`, relationship GUIDs, and CRLF) |
| Rewrite PBIR report table, column, measure, or `datasetReference` bindings for a model refactor | `bloodpbi rewrite-report --map <map.json> (--out-dir <dir> \| --in-place) <path>` then `bloodpbi audit --fail-on-error <path>` | Search-and-replacing raw `visual.json` files with regex, which breaks escaped DAX strings, query state keys, or binary assets |

## 2. Catalog Audits and Lineage in Order

For any multi-question analysis or multi-report estate, export the 13-table Parquet catalog once per artifact:

```bash
bloodpbi export-catalog --out-dir /tmp/pbi-catalog/sales --format parquet Sales.pbix
```

`export-catalog` writes 13 non-null tables (`tables`, `columns`, `measures`, `relationships`, `partitions`, `roles`, `mashup_queries`, `pages`, `visuals`, `field_refs`, `storage_footprints`, `audit_findings`, `expressions`). Every table carries `artifact_name` at column 0, and unset strings encode as `""` rather than SQL `NULL`.

Keep five schema rules straight when writing SQL or Polars joins:

1. **`storage_footprints` dual grain**: Each table emits one summary row (`column_name = ''`, carrying `relationship_bytes` and `user_hierarchy_bytes`) plus one row per stored column (`column_name <> ''`, carrying `data_bytes`, `dictionary_bytes`, and `hierarchy_bytes`). `SUM(total_bytes)` across all rows equals total model bytes without double counting, while column rankings must filter `WHERE column_name <> ''`.
2. **Joining `audit_findings` to `storage_footprints`**: Column-level findings format `object_name` as `table_name || '[' || column_name || ']'`:

```sql
SELECT
    footprints.artifact_name,
    footprints.table_name,
    footprints.column_name,
    findings.rule_id,
    findings.wasted_bytes,
    footprints.distinct_count,
    footprints.dictionary_bytes,
    footprints.total_bytes
FROM read_parquet('/tmp/pbi-catalog/*/audit_findings.parquet') AS findings
INNER JOIN read_parquet('/tmp/pbi-catalog/*/storage_footprints.parquet') AS footprints
    ON findings.artifact_name = footprints.artifact_name
    AND findings.object_name = footprints.table_name || '[' || footprints.column_name || ']'
WHERE findings.object_type = 'column'
  AND footprints.column_name <> ''
ORDER BY findings.wasted_bytes DESC;
```

3. **Normalized page, visual, and field lineage**: `pages`, `visuals`, and `field_refs` are normalized without duplicated page attributes. Join `field_refs` to `visuals` on `(artifact_name, page_id, visual_id)`, join `visuals` (or `field_refs`) to `pages` on `(artifact_name, page_id)` for `page_name`, `page_type` (`tooltip`, `drillthrough`, or `''`), `is_hidden`, and `is_navigation_target`, and join `field_refs` to `measures` (when `field_refs.kind = 'measure'` and `measure_name = field_name`) or `columns` (when `field_refs.kind = 'column'` and `column_name = field_name`). `visuals.parquet` carries each visual's own composed canvas coordinates (`page_x`, `page_y`), `is_effectively_hidden`, `footprint_bytes`, and `exclusive_bytes`. Report-level filters have `page_id = ''` and `visual_id = ''`, while page-level filters have `visual_id = ''`.
4. **Page inventory and non-additive page bytes (`pages.parquet`)**: Query `pages.parquet` rather than `COUNT(DISTINCT page_id)` on `visuals.parquet` for accurate page counts and page metadata, because `pages.parquet` includes zero-visual pages and reports `is_navigation_target`. Page-level `footprint_bytes` and `exclusive_bytes` are non-additive across visuals on the same page. Columns shared by multiple visuals or by a visual and a page filter count once in `pages.footprint_bytes` and count toward `pages.exclusive_bytes`, even when every individual visual row in `visuals.parquet` reports `exclusive_bytes = 0`.
5. **Empty RLS roles**: A role with zero table permissions still emits one row in `roles.parquet` with `table_name = ''` and `filter_expression = ''`.

## 3. Stored VertiPaq Row Extraction in Order

1. **Inspect `columns.parquet` (or `tables.parquet`) first** so you know row counts, exact column names, and which tables are 0-column measure-only tables (`column_count` counting only `kind = 'rowNumber'` or `0`).
2. **Project columns on single-table reads**: Pass `--column <name>` for each needed column. When piping straight into Python without temporary disk files, pass `--out -` and read the Arrow IPC stream with `polars.read_ipc_stream` (never `polars.read_ipc`, which expects random-access IPC file framing):

```python
import subprocess
from pathlib import Path

import polars


def read_projected_table(pbix_path: Path, table_name: str, columns: list[str]) -> polars.DataFrame:
    """Streams projected VertiPaq columns from bloodpbi directly into Polars.

    Args:
        pbix_path: Path to the .pbix or .abf file.
        table_name: Table name in the semantic model.
        columns: Ordered column names to decode.
    """
    command = ["bloodpbi", "export-table", "--table", table_name, "--out", "-"]
    for column_name in columns:
        command.extend(["--column", column_name])
    command.append(str(pbix_path))

    completed = subprocess.run(command, capture_output=True, check=True)

    return polars.read_ipc_stream(completed.stdout)
```

3. **Batch multi-table reads in one forward pass**: Use `bloodpbi export-tables --out-dir <dir> --format parquet <path>`. It parses `metadata.sqlitedb` once, sorts tables by ascending ABF byte offset so single-threaded XPress9 streams advance once without rewinding, skips 0-column measure-only tables automatically, and keeps CLI resident memory around 22 MiB even on multi-gigabyte ZIP64 `.pbix` files.
4. **Check exit codes cleanly**:
   - `0`: completed (including early downstream pipe closure).
   - `1`: `bloodpbi audit --fail-on-error` found `counts.errors > 0`.
   - `2`: invalid flag, missing model/storage, unknown table/column, existing `<out-dir>/definition`, or 0-column table exported to Parquet (`--out -` writes `0` bytes on status `2`).

## 4. Handoff to `bloodglot`

- **JSONL stream (CLI to CLI)**:
  ```bash
  bloodpbi expressions Sales.pbix | bloodglot batch --to databricks > compiled.jsonl
  ```
- **Arrow IPC stream (columnar tables into Polars / DuckDB)**:
  ```bash
  bloodpbi export-catalog --out-dir /tmp/pbi-ipc --format ipc Sales.pbix
  bloodglot batch --ipc --to databricks --table outcomes < /tmp/pbi-ipc/expressions.ipc > /tmp/pbi-ipc/outcomes.ipc
  ```
