# DuckDB and Polars

`bloodpbi` writes standard Parquet files and Apache Arrow IPC streams so you can query Power BI tables, DAX measures, report visuals, row-level security rules, and VertiPaq column sizes directly in DuckDB and Polars without pandas conversions or Windows COM libraries.

## Choosing an Export Mode

| Command | Output | Best For |
|---|---|---|
| `bloodpbi export-table --out sales.parquet` | One Parquet file on disk | Querying a single large table repeatedly with DuckDB SQL or `polars.scan_parquet` |
| `bloodpbi export-table --out -` | Arrow IPC stream on `stdout` | Loading one table straight into Python (`polars.read_ipc_stream`) without writing temporary files |
| `bloodpbi export-tables --out-dir tables/` | One Parquet or `.ipc` file per table | Exporting every table in a `.pbix` file in one pass |
| `bloodpbi export-catalog --out-dir catalog/` | 13 Parquet or `.ipc` metadata tables | Querying columns, measures, pages, visuals, lineage, RLS, and storage sizes across one or many reports |

## Exporting Data Tables

### Single Table to Parquet or Arrow IPC

Export an entire table from a `.pbix` file to a Zstd-compressed Parquet file (internal engine `rowNumber` columns are excluded automatically):

```bash
bloodpbi export-table \
  --table Sales \
  --out sales.parquet \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

When a query needs only a few columns, pass `--column` one or more times so `bloodpbi` skips decoding unused columns. Output paths ending in `.ipc` or `.arrow` (and `--out -`) write Arrow IPC streams, while other paths write Parquet (override with `--format parquet` or `--format ipc`):

```bash
bloodpbi export-table \
  --table Sales \
  --column OrderDateKey \
  --column SalesTerritoryKey \
  --column "Order Quantity" \
  --column "Sales Amount" \
  --out sales_projected.ipc \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

### All Tables in One Pass

When exporting two or more tables from the same `.pbix` archive, run `export-tables` so `bloodpbi` opens the archive once instead of re-reading the model catalog per table:

```bash
bloodpbi export-tables \
  --out-dir tables/ \
  --format parquet \
  fixtures/mit-samples/Adventure_Works_DW_2020.pbix
```

Pass repeatable `--table <Name>` flags to export a specific subset of tables.

### Streaming Straight into Python (`--out -`)

Pass `--out -` to stream Arrow IPC bytes over standard output straight into `polars.read_ipc_stream` without touching disk:

```python
import subprocess
from pathlib import Path

import polars


def pipe_cli_table_to_polars(
    artifact_path: Path,
    table_name: str,
    columns: list[str] | None = None,
) -> polars.DataFrame:
    """Streams a table from bloodpbi export-table --out - directly into Polars.

    Args:
        artifact_path: Path to the .pbix or ABF DataModel file.
        table_name: Name of the table to read.
        columns: Optional subset of column names to decode.
    """
    command = ["bloodpbi", "export-table", "--table", table_name]
    for column_name in columns or []:
        command.extend(["--column", column_name])
    command.extend(["--out", "-", str(artifact_path)])

    completed = subprocess.run(command, capture_output=True, check=True)

    return polars.read_ipc_stream(completed.stdout)
```

### Querying Exported Tables in Polars

Use `polars.scan_parquet` for lazy column pruning and filter pushdown on Parquet files, and `polars.read_ipc_stream` (not `polars.read_ipc`, which expects random-access Arrow IPC files) on `.ipc` stream exports:

```python
from pathlib import Path

import polars


def summarize_sales_parquet(parquet_path: Path) -> polars.DataFrame:
    """Filters and aggregates exported Sales rows lazily from a Parquet file.

    Args:
        parquet_path: Parquet file produced by bloodpbi export-table.
    """
    lazy_sales = (
        polars.scan_parquet(parquet_path)
        .filter(polars.col("OrderDateKey") >= 20190101)
        .group_by("SalesTerritoryKey")
        .agg(
            polars.len().alias("order_line_count"),
            polars.col("Order Quantity").sum().alias("total_quantity"),
            polars.col("Sales Amount").sum().alias("total_sales_amount"),
        )
        .sort("total_sales_amount", descending=True)
    )

    return lazy_sales.collect()


def summarize_projected_ipc(ipc_path: Path) -> polars.DataFrame:
    """Loads a column-projected Arrow IPC stream export into Polars.

    Args:
        ipc_path: Arrow IPC stream file produced by bloodpbi export-table.
    """
    dataframe = polars.read_ipc_stream(ipc_path)

    return (
        dataframe.group_by("SalesTerritoryKey")
        .agg(
            polars.col("Order Quantity").sum().alias("total_quantity"),
            polars.col("Sales Amount").sum().alias("total_sales_amount"),
        )
        .sort("SalesTerritoryKey")
    )
```

### Querying Exported Tables in DuckDB

Query exported Parquet files directly from the `duckdb` CLI:

```bash
duckdb -c "
SELECT
    SalesTerritoryKey,
    COUNT(*) AS order_line_count,
    SUM(\"Order Quantity\") AS total_quantity,
    SUM(\"Sales Amount\") AS total_sales_amount
FROM read_parquet('sales.parquet')
WHERE OrderDateKey >= 20190101
GROUP BY SalesTerritoryKey
ORDER BY total_sales_amount DESC;
"
```

Or run DuckDB SQL from Python and return a Polars `DataFrame` via `.pl()`:

```python
from pathlib import Path

import duckdb
import polars


def query_sales_with_duckdb(parquet_path: Path) -> polars.DataFrame:
    """Aggregates exported Sales Parquet rows in DuckDB and returns a Polars DataFrame.

    Args:
        parquet_path: Parquet file produced by bloodpbi export-table.
    """
    query = """
        SELECT
            SalesTerritoryKey,
            COUNT(*) AS order_line_count,
            SUM("Order Quantity") AS total_quantity,
            SUM("Sales Amount") AS total_sales_amount
        FROM read_parquet(?)
        WHERE OrderDateKey >= 20190101
        GROUP BY SalesTerritoryKey
        ORDER BY total_sales_amount DESC
    """

    with duckdb.connect() as connection:
        return connection.sql(query, params=[str(parquet_path)]).pl()
```

## Querying the 13-Table Report Catalog

`export-catalog` writes thirteen flat metadata and audit tables (`tables`, `columns`, `measures`, `relationships`, `partitions`, `roles`, `mashup_queries`, `pages`, `visuals`, `field_refs`, `storage_footprints`, `audit_findings`, and `expressions`) into one folder. Unset text columns hold `""` instead of `NULL`, and every table starts with `artifact_name` so you can export dozens of reports into `catalog/<report_slug>/` and query `catalog/*/audit_findings.parquet` across all of them at once.

```bash
bloodpbi export-catalog \
  --out-dir catalog/ \
  --format parquet \
  fixtures/mit-samples/rls_sample_report.pbix
```

### 1. Rank Unused and High-Cardinality Columns by Wasted Bytes

In `storage_footprints.parquet`, table summary rows have `column_name = ''` while column rows populate both `table_name` and `column_name`. In `audit_findings.parquet`, column findings format `object_name` as `table_name[column_name]`.

DuckDB SQL:

```sql
SELECT
    footprints.artifact_name,
    footprints.table_name,
    footprints.column_name,
    findings.rule_id,
    findings.wasted_bytes,
    footprints.row_count,
    footprints.distinct_count,
    footprints.data_bytes,
    footprints.dictionary_bytes,
    footprints.total_bytes
FROM read_parquet('catalog/audit_findings.parquet') AS findings
INNER JOIN read_parquet('catalog/storage_footprints.parquet') AS footprints
    ON findings.artifact_name = footprints.artifact_name
    AND findings.object_name = footprints.table_name || '[' || footprints.column_name || ']'
WHERE findings.wasted_bytes > 0
  AND findings.object_type = 'column'
  AND footprints.column_name <> ''
ORDER BY findings.wasted_bytes DESC, footprints.table_name, footprints.column_name;
```

Polars:

```python
from pathlib import Path

import polars


def rank_reclaimable_columns(catalog_directory: Path) -> polars.DataFrame:
    """Joins audit_findings and storage_footprints to rank reclaimable column bytes.

    Args:
        catalog_directory: Directory holding the thirteen Parquet catalog files.
    """
    findings = (
        polars.scan_parquet(catalog_directory / "audit_findings.parquet")
        .filter((polars.col("wasted_bytes") > 0) & (polars.col("object_type") == "column"))
        .select("artifact_name", "rule_id", "object_name", "wasted_bytes")
    )

    footprints = (
        polars.scan_parquet(catalog_directory / "storage_footprints.parquet")
        .filter(polars.col("column_name") != "")
        .with_columns(
            (polars.col("table_name") + "[" + polars.col("column_name") + "]").alias("object_name")
        )
    )

    return (
        findings.join(footprints, on=["artifact_name", "object_name"], how="inner")
        .select(
            "artifact_name",
            "table_name",
            "column_name",
            "rule_id",
            "wasted_bytes",
            "row_count",
            "distinct_count",
            "data_bytes",
            "dictionary_bytes",
            "total_bytes",
        )
        .sort(["wasted_bytes", "table_name", "column_name"], descending=[True, False, False])
        .collect()
    )
```

### 2. Trace DAX Measures to Report Pages and Visuals

Join `measures.parquet`, `field_refs.parquet`, `visuals.parquet`, and `pages.parquet` to see every visual that displays or filters on each DAX measure.

DuckDB SQL:

```sql
SELECT
    measures.table_name,
    measures.measure_name,
    pages.page_name,
    visuals.visual_id,
    visuals.visual_type,
    field_references.origin,
    field_references.role,
    measures.expression
FROM read_parquet('catalog/measures.parquet') AS measures
INNER JOIN read_parquet('catalog/field_refs.parquet') AS field_references
    ON measures.artifact_name = field_references.artifact_name
    AND measures.table_name = field_references.table_name
    AND measures.measure_name = field_references.field_name
INNER JOIN read_parquet('catalog/visuals.parquet') AS visuals
    ON field_references.artifact_name = visuals.artifact_name
    AND field_references.page_id = visuals.page_id
    AND field_references.visual_id = visuals.visual_id
INNER JOIN read_parquet('catalog/pages.parquet') AS pages
    ON visuals.artifact_name = pages.artifact_name
    AND visuals.page_id = pages.page_id
WHERE field_references.kind = 'measure'
ORDER BY measures.table_name, measures.measure_name, pages.page_ordinal, visuals.visual_id;
```

Polars:

```python
from pathlib import Path

import polars


def trace_measure_visual_lineage(catalog_directory: Path) -> polars.DataFrame:
    """Traces which report pages and visuals depend on each DAX measure.

    Args:
        catalog_directory: Directory holding the thirteen Parquet catalog files.
    """
    measures = polars.scan_parquet(catalog_directory / "measures.parquet").select(
        "artifact_name",
        "table_name",
        "measure_name",
        "expression",
    )

    references = (
        polars.scan_parquet(catalog_directory / "field_refs.parquet")
        .filter(polars.col("kind") == "measure")
        .select(
            "artifact_name",
            "page_id",
            "visual_id",
            "origin",
            "role",
            "table_name",
            polars.col("field_name").alias("measure_name"),
        )
    )

    visuals = polars.scan_parquet(catalog_directory / "visuals.parquet").select(
        "artifact_name",
        "page_id",
        "visual_id",
        "visual_type",
    )

    pages = polars.scan_parquet(catalog_directory / "pages.parquet").select(
        "artifact_name",
        "page_id",
        "page_name",
        "page_ordinal",
    )

    return (
        measures.join(references, on=["artifact_name", "table_name", "measure_name"], how="inner")
        .join(visuals, on=["artifact_name", "page_id", "visual_id"], how="inner")
        .join(pages, on=["artifact_name", "page_id"], how="inner")
        .select(
            "table_name",
            "measure_name",
            "page_name",
            "visual_id",
            "visual_type",
            "origin",
            "role",
            "expression",
        )
        .sort(["table_name", "measure_name", "page_name", "visual_id"])
        .collect()
    )
```

### 3. Inspect Row-Level Security Filters

Join `roles.parquet` with `tables.parquet` to review every Row-Level Security DAX filter expression alongside target table metadata.

DuckDB SQL:

```sql
SELECT
    roles.role_name,
    roles.model_permission,
    roles.table_name,
    roles.filter_expression,
    roles.member_count,
    tables.is_hidden,
    tables.column_count
FROM read_parquet('catalog/roles.parquet') AS roles
LEFT JOIN read_parquet('catalog/tables.parquet') AS tables
    ON roles.artifact_name = tables.artifact_name
    AND roles.table_name = tables.table_name
ORDER BY roles.role_name, roles.table_name;
```

Polars:

```python
from pathlib import Path

import polars


def inspect_row_level_security(catalog_directory: Path) -> polars.DataFrame:
    """Joins roles and tables to inspect Row-Level Security filter expressions.

    Args:
        catalog_directory: Directory holding the thirteen Parquet catalog files.
    """
    roles = polars.scan_parquet(catalog_directory / "roles.parquet").select(
        "artifact_name",
        "role_name",
        "model_permission",
        "table_name",
        "filter_expression",
        "member_count",
    )

    tables = polars.scan_parquet(catalog_directory / "tables.parquet").select(
        "artifact_name",
        "table_name",
        "is_hidden",
        "column_count",
    )

    return (
        roles.join(tables, on=["artifact_name", "table_name"], how="left")
        .select(
            "role_name",
            "model_permission",
            "table_name",
            "filter_expression",
            "member_count",
            "is_hidden",
            "column_count",
        )
        .sort(["role_name", "table_name"])
        .collect()
    )
```

### 4. Inspect Physical VertiPaq Encoding (`VALUE` vs `HASH`) and Segment Compression

Query `storage_footprints.parquet` (`WHERE column_name <> ''`) to compare each column's metadata `encoding_hint` against its actual VertiPaq `physical_encoding` (`VALUE` or `HASH`) and inspect `.idfmeta` bit-packing and run-length encoding metrics (`segment_count`, `partition_count`, `max_bit_width`, `packed_row_count`, `rle_row_count`, and `has_nulls`) without opening Power BI Desktop.

DuckDB SQL:

```sql
SELECT
    table_name,
    column_name,
    encoding_hint,
    physical_encoding,
    row_count,
    distinct_count,
    segment_count,
    max_bit_width,
    packed_row_count,
    rle_row_count,
    has_nulls,
    data_bytes,
    dictionary_bytes,
    total_bytes
FROM read_parquet('catalog/storage_footprints.parquet')
WHERE column_name <> ''
ORDER BY total_bytes DESC, table_name, column_name;
```

Polars:

```python
from pathlib import Path

import polars


def inspect_vertipaq_encoding(catalog_directory: Path) -> polars.DataFrame:
    """Ranks stored columns by byte footprint with physical VALUE/HASH encoding and segment metrics.

    Args:
        catalog_directory: Directory holding the thirteen Parquet catalog files.
    """
    return (
        polars.scan_parquet(catalog_directory / "storage_footprints.parquet")
        .filter(polars.col("column_name") != "")
        .select(
            "table_name",
            "column_name",
            "encoding_hint",
            "physical_encoding",
            "row_count",
            "distinct_count",
            "segment_count",
            "max_bit_width",
            "packed_row_count",
            "rle_row_count",
            "has_nulls",
            "data_bytes",
            "dictionary_bytes",
            "total_bytes",
        )
        .sort(["total_bytes", "table_name", "column_name"], descending=[True, False, False])
        .collect()
    )
```

### 5. Rank Visuals by VertiPaq Byte Attribution and Visibility

Join `visuals.parquet` with `pages.parquet` on `(artifact_name, page_id)` to see each visual's composed page coordinates (`page_x`, `page_y`), page role (`page_type`), effective visibility (`is_effectively_hidden`), total reachable column bytes (`footprint_bytes`), and bytes pinned solely by that visual (`exclusive_bytes`).

DuckDB SQL:

```sql
SELECT
    pages.page_name,
    pages.page_type,
    visuals.visual_id,
    visuals.visual_type,
    visuals.page_x,
    visuals.page_y,
    visuals.is_effectively_hidden,
    visuals.footprint_bytes,
    visuals.exclusive_bytes
FROM read_parquet('catalog/visuals.parquet') AS visuals
INNER JOIN read_parquet('catalog/pages.parquet') AS pages
    ON visuals.artifact_name = pages.artifact_name
    AND visuals.page_id = pages.page_id
WHERE visuals.footprint_bytes > 0
ORDER BY visuals.exclusive_bytes DESC, visuals.footprint_bytes DESC, pages.page_ordinal, visuals.visual_id;
```

Polars:

```python
from pathlib import Path

import polars


def rank_visual_byte_attribution(catalog_directory: Path) -> polars.DataFrame:
    """Ranks visuals by exclusive and total reachable VertiPaq column bytes.

    Args:
        catalog_directory: Directory holding the thirteen Parquet catalog files.
    """
    visuals = polars.scan_parquet(catalog_directory / "visuals.parquet").filter(
        polars.col("footprint_bytes") > 0
    )
    pages = polars.scan_parquet(catalog_directory / "pages.parquet").select(
        "artifact_name",
        "page_id",
        "page_name",
        "page_type",
    )

    return (
        visuals.join(pages, on=["artifact_name", "page_id"], how="inner")
        .select(
            "page_name",
            "page_type",
            "visual_id",
            "visual_type",
            "page_x",
            "page_y",
            "is_effectively_hidden",
            "footprint_bytes",
            "exclusive_bytes",
        )
        .sort(
            ["exclusive_bytes", "footprint_bytes", "page_name", "visual_id"],
            descending=[True, True, False, False],
        )
        .collect()
    )
```

### 6. Review Broken DAX References, Unused Measures, and Hidden-Only Columns

Filter `audit_findings.parquet` to inspect broken DAX references (`broken-dax-ref`), measures unreachable from any visual or live model root (`unused-measure`), and columns used solely by hidden visuals or unreachable hidden pages (`hidden-only-column`).

DuckDB SQL:

```sql
SELECT
    artifact_name,
    rule_id,
    severity,
    object_type,
    object_name,
    wasted_bytes,
    message
FROM read_parquet('catalog/audit_findings.parquet')
WHERE rule_id IN ('broken-dax-ref', 'unused-measure', 'hidden-only-column')
ORDER BY
    CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END,
    wasted_bytes DESC,
    object_name;
```

Polars:

```python
from pathlib import Path

import polars


def inspect_dax_and_visibility_findings(catalog_directory: Path) -> polars.DataFrame:
    """Lists broken DAX references, unused measures, and hidden-only column findings.

    Args:
        catalog_directory: Directory holding the thirteen Parquet catalog files.
    """
    target_rules = ["broken-dax-ref", "unused-measure", "hidden-only-column"]

    return (
        polars.scan_parquet(catalog_directory / "audit_findings.parquet")
        .filter(polars.col("rule_id").is_in(target_rules))
        .select(
            "artifact_name",
            "rule_id",
            "severity",
            "object_type",
            "object_name",
            "wasted_bytes",
            "message",
        )
        .sort(["severity", "wasted_bytes", "object_name"], descending=[False, True, False])
        .collect()
    )
```

### 7. Inventory Report Pages, Unreachable Hidden Pages, and Page Byte Attribution

Query `pages.parquet` to inventory every report page (including zero-visual blank pages), identify unreachable hidden pages (`is_hidden` with `page_type = ''` and `NOT is_navigation_target`), and rank pages by exclusive and total reachable VertiPaq bytes (`exclusive_bytes` and `footprint_bytes`). Because columns shared across visuals on the same page count once at page grain, `pages.exclusive_bytes` captures page-only column weight even when every visual on that page reports `exclusive_bytes = 0`.

DuckDB SQL:

```sql
SELECT
    page_ordinal,
    page_id,
    page_name,
    page_type,
    visual_count,
    field_ref_count,
    is_hidden,
    is_navigation_target,
    (visual_count = 0) AS is_blank_page,
    (is_hidden AND page_type = '' AND NOT is_navigation_target) AS is_unreachable_hidden,
    footprint_bytes,
    exclusive_bytes
FROM read_parquet('catalog/pages.parquet')
ORDER BY exclusive_bytes DESC, footprint_bytes DESC, page_ordinal;
```

Polars:

```python
from pathlib import Path

import polars


def inspect_report_pages(catalog_directory: Path) -> polars.DataFrame:
    """Inventories blank and unreachable hidden pages and ranks pages by exclusive bytes.

    Args:
        catalog_directory: Directory holding the thirteen Parquet catalog files.
    """
    dataframe = (
        polars.scan_parquet(catalog_directory / "pages.parquet")
        .with_columns(
            (polars.col("visual_count") == 0).alias("is_blank_page"),
            (
                polars.col("is_hidden")
                & (polars.col("page_type") == "")
                & (~polars.col("is_navigation_target"))
            ).alias("is_unreachable_hidden"),
        )
        .select(
            "page_ordinal",
            "page_id",
            "page_name",
            "page_type",
            "visual_count",
            "field_ref_count",
            "is_hidden",
            "is_navigation_target",
            "is_blank_page",
            "is_unreachable_hidden",
            "footprint_bytes",
            "exclusive_bytes",
        )
        .sort(
            ["exclusive_bytes", "footprint_bytes", "page_ordinal"],
            descending=[True, True, False],
        )
        .collect()
    )

    return dataframe
```

## In-Process Embedding (Optional)

For applications that embed `libbloodpbi.so` directly via C11, Python `ctypes` (`mmap` and `ArrowArrayStream`), or `bloodpbi.wasm` in Node.js and browsers, see [C Library and WebAssembly](cabi-and-wasm.md).
