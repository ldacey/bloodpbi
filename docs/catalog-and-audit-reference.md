# Reference

Schemas, type mappings, Parquet V2 layout, audit rules, expression identifiers, and diff rules implemented in `bloodpbi`.

## Catalog Tables

`bloodpbi export-catalog` and the C ABI catalog entry points (`bloodpbi_export_parquet_into`, `bloodpbi_export_ipc_into`, `bloodpbi_export_all_catalog_into`, and `bloodpbi_catalog_arrow_stream_open`) emit thirteen flat tables in fixed `CATALOG_TABLE_NAMES` order:

1. `tables`
2. `columns`
3. `measures`
4. `relationships`
5. `partitions`
6. `roles`
7. `mashup_queries`
8. `pages`
9. `visuals`
10. `field_refs`
11. `storage_footprints`
12. `audit_findings`
13. `expressions`

`bloodpbi_export_all_catalog_into` decodes the input once and returns all thirteen tables concatenated in the order above, with each table preceded by its byte length as a little-endian `u64`.

### Types

Every column across all thirteen catalog tables is non-nullable (`nullable = false` in Arrow IPC and Arrow C Stream, and `REQUIRED` repetition in Parquet V2).

| Catalog Type | Arrow IPC / C Stream Type | Parquet V2 Physical and Logical Type | Encoding Details |
|---|---|---|---|
| `Utf8` | `Utf8` | `BYTE_ARRAY` (`ConvertedType::UTF8`, `LogicalType::String`) | Absent strings encode as `""`, using Zstd `DATA_PAGE_V2` with `RLE_DICTIONARY` or `PLAIN` fallback |
| `Int64` | `Int64` | `INT64` | Unsigned 64-bit counts and byte sizes clamp at `Int64::MAX` (`9,223,372,036,854,775,807`), using Zstd `DATA_PAGE_V2` with `RLE_DICTIONARY` or `PLAIN` fallback |
| `Float64` | `Float64` | `DOUBLE` | IEEE 754 64-bit floating-point using Zstd `DATA_PAGE_V2` with `RLE_DICTIONARY` or `PLAIN` fallback |
| `Boolean` | `Boolean` | `BOOLEAN` | Bit-packed booleans using Zstd `DATA_PAGE_V2` with `PLAIN` encoding |

Catalog file formatting:

- **Parquet V2**: `FileMetaData.version = 2` with `TypeDefinedOrder` `column_orders` and Zstd (`CODEC_ZSTD = 6`) compression.
- **Data pages**: `DATA_PAGE_V2` pages capped at `20,480` rows or `1 MiB` (`1,048,576` bytes), in a single row group when `row_count > 0` (`0` row groups with full schema preserved when `row_count == 0`).
- **Indexes and statistics**: Column and page `Statistics` (64-byte valid UTF-8 string truncation), plus `ColumnIndex` and `OffsetIndex` page indexes.
- **Arrow IPC**: One schema message, one `RecordBatch` (preserving all columns even when `row_count == 0`), and the end-of-stream marker.

### 1. `tables`

Row grain: one row per table in `semantic_model.tables` (`0` rows when the artifact has no semantic model).

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `table_name` | `Utf8` | Table name |
| 2 | `description` | `Utf8` | Table description (`""` if unset) |
| 3 | `data_category` | `Utf8` | Table data category such as `Time` (`""` if unset) |
| 4 | `lineage_tag` | `Utf8` | Lineage GUID tag (`""` if unset) |
| 5 | `is_hidden` | `Boolean` | Whether the table is hidden |
| 6 | `is_private` | `Boolean` | Whether the table is marked private |
| 7 | `is_auto_date_table` | `Boolean` | `true` when `table_name` starts with `LocalDateTable_` or `DateTableTemplate_` (ASCII case-insensitive) |
| 8 | `column_count` | `Int64` | Number of columns in the table |
| 9 | `measure_count` | `Int64` | Number of measures in the table |
| 10 | `partition_count` | `Int64` | Number of partitions in the table |
| 11 | `hierarchy_count` | `Int64` | Number of user hierarchies in the table |
| 12 | `calculation_item_count` | `Int64` | Number of calculation items in the table |

### 2. `columns`

Row grain: one row per column in `semantic_model.tables[].columns`, including engine-internal `rowNumber` columns when present in the decoded metadata.

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `table_name` | `Utf8` | Owning table name |
| 2 | `column_name` | `Utf8` | Column name |
| 3 | `column_ordinal` | `Int64` | Zero-based column index within the owning table |
| 4 | `kind` | `Utf8` | `data`, `calculated`, `rowNumber`, or `calculatedTableColumn` |
| 5 | `data_type` | `Utf8` | `automatic`, `string`, `int64`, `double`, `dateTime`, `decimal`, `boolean`, `binary`, `unknown`, or `variant` |
| 6 | `source_column` | `Utf8` | Source column binding (`""` if unset) |
| 7 | `expression` | `Utf8` | DAX expression for calculated columns (`""` if unset) |
| 8 | `description` | `Utf8` | Column description (`""` if unset) |
| 9 | `format_string` | `Utf8` | Display format string (`""` if unset) |
| 10 | `display_folder` | `Utf8` | Display folder path (`""` if unset) |
| 11 | `data_category` | `Utf8` | Column data category (`""` if unset) |
| 12 | `summarize_by` | `Utf8` | Default summarization behavior (`""` if unset) |
| 13 | `sort_by_column` | `Utf8` | Companion sort column name within the same table (`""` if unset) |
| 14 | `lineage_tag` | `Utf8` | Lineage GUID tag (`""` if unset) |
| 15 | `is_hidden` | `Boolean` | Whether the column is hidden |
| 16 | `is_key` | `Boolean` | Whether the column is marked as a table key |
| 17 | `is_nullable` | `Boolean` | Model metadata nullability flag |

### 3. `measures`

Row grain: one row per measure in `semantic_model.tables[].measures`, followed by any report-level extension measures in `report.extension_measures` whose `(table_name, measure_name)` pair is not already present in `semantic_model` (ASCII case-insensitive).

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `table_name` | `Utf8` | Owning table name |
| 2 | `measure_name` | `Utf8` | Measure name |
| 3 | `expression` | `Utf8` | DAX expression |
| 4 | `description` | `Utf8` | Measure description (`""` if unset) |
| 5 | `format_string` | `Utf8` | Static format string (`""` if unset) |
| 6 | `format_string_expression` | `Utf8` | Dynamic format string DAX expression (`""` if unset) |
| 7 | `display_folder` | `Utf8` | Display folder path (`""` if unset) |
| 8 | `data_type` | `Utf8` | TMSL/TMDL data type spelling (`unknown` when omitted by source format) |
| 9 | `lineage_tag` | `Utf8` | Lineage GUID tag (`""` if unset) |
| 10 | `is_hidden` | `Boolean` | Whether the measure is hidden |

### 4. `relationships`

Row grain: one row per relationship in `semantic_model.relationships`.

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `relationship_name` | `Utf8` | Relationship name or GUID |
| 2 | `from_table` | `Utf8` | Source ("from") table name |
| 3 | `from_column` | `Utf8` | Source ("from") column name |
| 4 | `to_table` | `Utf8` | Target ("to") table name |
| 5 | `to_column` | `Utf8` | Target ("to") column name |
| 6 | `from_cardinality` | `Utf8` | `none`, `one`, or `many` |
| 7 | `to_cardinality` | `Utf8` | `none`, `one`, or `many` |
| 8 | `cross_filter` | `Utf8` | `oneDirection`, `bothDirections`, or `automatic` |
| 9 | `is_active` | `Boolean` | Whether the relationship is active by default |
| 10 | `relies_on_referential_integrity` | `Boolean` | Whether the relationship assumes referential integrity |

### 5. `partitions`

Row grain: one row per partition in `semantic_model.tables[].partitions`.

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `table_name` | `Utf8` | Owning table name |
| 2 | `partition_name` | `Utf8` | Partition name |
| 3 | `kind` | `Utf8` | `query`, `calculated`, `none`, `m`, `entity`, `policyRange`, `calculationGroup`, or `inferred` |
| 4 | `mode` | `Utf8` | `import`, `directQuery`, `default`, `push`, `dual`, or `directLake` |
| 5 | `expression` | `Utf8` | Partition M, DAX, or SQL expression (`""` if unset) |
| 6 | `data_source` | `Utf8` | Legacy data source name (`""` if unset) |
| 7 | `entity_name` | `Utf8` | Entity partition source name (`""` if unset) |
| 8 | `schema_name` | `Utf8` | Entity partition schema name (`""` if unset) |
| 9 | `expression_source` | `Utf8` | Named expression reference (`""` if unset) |

### 6. `roles`

Row grain: one row per `(role, table_permission)` pair in `semantic_model.roles`. A role that defines zero table permissions still emits exactly one row with `table_name == ""` and `filter_expression == ""` so empty RLS roles remain visible in SQL queries without losing the role metadata.

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `role_name` | `Utf8` | Security role name |
| 2 | `description` | `Utf8` | Role description (`""` if unset) |
| 3 | `model_permission` | `Utf8` | Model-level permission such as `read` (`""` if unset) |
| 4 | `table_name` | `Utf8` | Filtered table name (`""` when the role has zero table permissions) |
| 5 | `filter_expression` | `Utf8` | DAX row filter expression (`""` when unset or when the role has zero table permissions) |
| 6 | `member_count` | `Int64` | Number of role members defined in the model |

### 7. `mashup_queries`

Row grain: one row per Power Query item in `mashup.queries` from `DataMashup` (`Formulas/Section1.m`), Power BI Dataflow `model.json` (`pbi:mashup.document`), Fabric Dataflow Gen2 (`mashup.pq` and `queryMetadata.json`), or standalone `.pq` section files (`0` rows when no mashup package is present).

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `query_name` | `Utf8` | Query identifier from the M section document |
| 2 | `expression` | `Utf8` | Power Query M expression |
| 3 | `description` | `Utf8` | Query description (`""` if unset) |
| 4 | `query_group` | `Utf8` | Query group path (`""` if unset) |
| 5 | `result_type` | `Utf8` | Result type metadata (`""` if unset) |
| 6 | `is_load_enabled` | `Boolean` | Whether the query loads into the semantic model |

### 8. `pages`

Row grain: one row per page in `report.pages` (`0` rows when no report is present, including zero-visual pages).

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `page_id` | `Utf8` | Report page identifier |
| 2 | `page_name` | `Utf8` | Report page display name (`""` if unset) |
| 3 | `page_ordinal` | `Int64` | Zero-based page order index |
| 4 | `page_type` | `Utf8` | Page role (`"tooltip"`, `"drillthrough"`, or `""` for standard pages) |
| 5 | `width` | `Float64` | Page canvas width (`0.0` if unset) |
| 6 | `height` | `Float64` | Page canvas height (`0.0` if unset) |
| 7 | `is_hidden` | `Boolean` | Whether the page is marked hidden |
| 8 | `is_navigation_target` | `Boolean` | `true` when targeted by an active `PageNavigation` link, `pageNavigator` visual, or bookmark `activeSection` |
| 9 | `background_color` | `Utf8` | Page background color (`""` if unset) |
| 10 | `background_image` | `Utf8` | Archive- or project-relative static resource background image path (`""` if none or inline data URI) |
| 11 | `visual_count` | `Int64` | Number of visuals on this page |
| 12 | `field_ref_count` | `Int64` | Number of page-level field references (page filters, `pageBinding`, and page formatting) |
| 13 | `footprint_bytes` | `Int64` | Stored VertiPaq column bytes transitively reached by this page's filters and visuals (`0` without storage) |
| 14 | `exclusive_bytes` | `Int64` | Stored VertiPaq column bytes reached solely by this page and pinned by no other page, report filter, or model root (`0` without storage) |

Per-page `footprint_bytes` and `exclusive_bytes` are non-additive across visuals. Columns shared by multiple visuals on the same page, or shared between a visual and a page filter, count once in `pages.footprint_bytes` and count toward `pages.exclusive_bytes` even when every individual visual row on that page reports `exclusive_bytes = 0`.

### 9. `visuals`

Row grain: one row per visual in `report.pages[].visuals` (`0` rows when no report is present). Join to `pages` on `(artifact_name, page_id)` for owning page metadata (`page_name`, `page_ordinal`, `page_type`, `width`, `height`, `is_hidden`, `is_navigation_target`).

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `page_id` | `Utf8` | Owning report page identifier (`pages.page_id`) |
| 2 | `visual_id` | `Utf8` | Visual identifier |
| 3 | `visual_type` | `Utf8` | Visual type name such as `clusteredColumnChart` |
| 4 | `title` | `Utf8` | Visual title text (`""` if unset) |
| 5 | `parent_group` | `Utf8` | Parent visual group identifier (`""` if ungrouped) |
| 6 | `x` | `Float64` | Local horizontal coordinate (relative to `parent_group` when grouped) |
| 7 | `y` | `Float64` | Local vertical coordinate (relative to `parent_group` when grouped) |
| 8 | `page_x` | `Float64` | Composed horizontal page canvas coordinate after walking `parent_group` ancestors |
| 9 | `page_y` | `Float64` | Composed vertical page canvas coordinate after walking `parent_group` ancestors |
| 10 | `width` | `Float64` | Visual width |
| 11 | `height` | `Float64` | Visual height |
| 12 | `z` | `Float64` | Visual layer order coordinate |
| 13 | `is_hidden` | `Boolean` | Whether the visual itself is marked hidden |
| 14 | `is_effectively_hidden` | `Boolean` | `true` when `is_hidden` is set on the visual or any ancestor `parent_group` |
| 15 | `image_path` | `Utf8` | Archive- or project-relative static resource image path (`""` if none or inline data URI) |
| 16 | `text_preview` | `Utf8` | Plain-text preview extracted from textbox paragraphs or button labels (`""` if unset) |
| 17 | `field_ref_count` | `Int64` | Number of field references attached to this visual |
| 18 | `footprint_bytes` | `Int64` | Stored VertiPaq column bytes transitively reached by this visual (`0` without storage) |
| 19 | `exclusive_bytes` | `Int64` | Stored VertiPaq column bytes reached solely by this visual and pinned by no other visual, filter, or model root (`0` without storage) |

### 10. `field_refs`

Row grain: one row per located field reference across report-level filters (`page_id == ""`, `visual_id == ""`), page-level filters (`visual_id == ""`), and visual projections, sorts, filters, formatting, and bookmarks.

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `path` | `Utf8` | `report`, `report/pages/<page_id>`, or `report/pages/<page_id>/visuals/<visual_id>` |
| 2 | `page_id` | `Utf8` | Page identifier (`""` for report-level references) |
| 3 | `visual_id` | `Utf8` | Visual identifier (`""` for report-level and page-level references) |
| 4 | `origin` | `Utf8` | `projection`, `sort`, `visualFilter`, `pageFilter`, `reportFilter`, `formatting`, or `bookmark` |
| 5 | `role` | `Utf8` | Visual data role such as `Category` or `Y` (`""` if unset) |
| 6 | `kind` | `Utf8` | `column`, `measure`, `hierarchyLevel`, `aggregation`, or `unknown` |
| 7 | `table_name` | `Utf8` | Referenced table name |
| 8 | `hierarchy_name` | `Utf8` | Referenced hierarchy name (`""` if not a hierarchy reference) |
| 9 | `field_name` | `Utf8` | Referenced column, measure, or hierarchy level name |

### 11. `storage_footprints`

Row grain: for each table in `storage.tables`, one table-summary row with `column_name == ""` followed by one row per stored column (`0` rows when the artifact has no VertiPaq storage).

- **Table-summary rows (`column_name == ""`)** carry `relationship_bytes` and `user_hierarchy_bytes` (with `data_bytes`, `dictionary_bytes`, and `hierarchy_bytes` set to `0`).
- **Column rows (`column_name != ""`)** carry `data_bytes`, `dictionary_bytes`, and `hierarchy_bytes` (with `relationship_bytes` and `user_hierarchy_bytes` set to `0`).
- Because table-level and column-level byte components occupy disjoint rows, `SUM(total_bytes)` across all rows of an artifact equals `storage.total_bytes` without double counting. To inspect only column footprints, filter with `WHERE column_name <> ''`.

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `table_name` | `Utf8` | Table name |
| 2 | `column_name` | `Utf8` | Column name, or `""` for the table-summary row |
| 3 | `encoding_hint` | `Utf8` | VertiPaq encoding hint (`""` on table-summary rows or when unset) |
| 4 | `row_count` | `Int64` | Total rows in the table |
| 5 | `distinct_count` | `Int64` | Distinct values in the column (`0` on table-summary rows) |
| 6 | `data_bytes` | `Int64` | Column segment (`.idf`) bytes (`0` on table-summary rows) |
| 7 | `dictionary_bytes` | `Int64` | Column dictionary (`.dictionary`) bytes (`0` on table-summary rows) |
| 8 | `hierarchy_bytes` | `Int64` | Column attribute hierarchy (`.hidx` / `.idf` hierarchy) bytes (`0` on table-summary rows) |
| 9 | `relationship_bytes` | `Int64` | Table relationship index bytes (`0` on column rows) |
| 10 | `user_hierarchy_bytes` | `Int64` | Table user hierarchy bytes (`0` on column rows) |
| 11 | `total_bytes` | `Int64` | Saturating sum of `data_bytes + dictionary_bytes + hierarchy_bytes + relationship_bytes + user_hierarchy_bytes` |
| 12 | `physical_encoding` | `Utf8` | Actual VertiPaq physical encoding (`VALUE` or `HASH`, or `""` on table-summary rows or unstored columns) |
| 13 | `segment_count` | `Int64` | Total `.idfmeta` column segments across partitions (`0` on table-summary rows) |
| 14 | `partition_count` | `Int64` | Table partition count on table-summary rows, or `.idfmeta` partition count on column rows |
| 15 | `max_bit_width` | `Int64` | Maximum packed data-ID bit width across segments (`0` on table-summary rows) |
| 16 | `packed_row_count` | `Int64` | Total bit-packed rows across segments (`0` on table-summary rows) |
| 17 | `rle_row_count` | `Int64` | Total run-length-encoded rows across segments (`0` on table-summary rows) |
| 18 | `has_nulls` | `Boolean` | Whether any segment records NULL values (`false` on table-summary rows) |

### 12. `audit_findings`

Row grain: one row per finding in `audit.Report.findings`, in `Rule.ALL` declaration order (and descending `wasted_bytes` within each storage rule).

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `rule_id` | `Utf8` | Kebab-case rule identifier (see [Audit Rules](#audit-rules)) |
| 2 | `severity` | `Utf8` | `error`, `warning`, or `info` |
| 3 | `category` | `Utf8` | `reference`, `relationship`, `security`, or `storage` |
| 4 | `object_type` | `Utf8` | Audited object type (for example `column`, `measure`, `relationship`, `role`, `tablePermission`, or `table`) |
| 5 | `object_name` | `Utf8` | Human-readable object label (such as `Sales[Order Comment]` or `Sales[ProductID] -> Product[ProductID]`) |
| 6 | `path` | `Utf8` | Canonical artifact path pointing to the finding location |
| 7 | `wasted_bytes` | `Int64` | Estimated wasted bytes for storage rules (`0` for non-storage rules) |
| 8 | `message` | `Utf8` | Diagnostic message |

### 13. `expressions`

Row grain: one row per non-blank extracted expression from `audit.extract_expressions(artifact)`.

| Ordinal | Column | Type | Description |
|---:|---|---|---|
| 0 | `artifact_name` | `Utf8` | Basename of the decoded input artifact |
| 1 | `id` | `Utf8` | Deterministic BLAKE3 identifier (`<kind>-<32-hex>`, suffixed `-2`, `-3` on collisions) |
| 2 | `source_lang` | `Utf8` | `m_query`, `dax`, `tsql`, or `mdx` |
| 3 | `mode` | `Utf8` | `stmt` (native T-SQL, DAX, or MDX dataset queries and relational M queries or partitions) or `expr` (DAX formulas and scalar M expressions), see [M Result Types](#m-result-types) |
| 4 | `kind` | `Utf8` | One of the 13 expression kinds (see [Extracted Expressions](#extracted-expressions)) |
| 5 | `table_name` | `Utf8` | Owning table name (`""` for shared expressions, DAX functions, mashup queries, and visual calculations) |
| 6 | `name` | `Utf8` | Object name (partition, column, measure, calculation item, calculation group selection property, refresh policy property, DAX function, role, shared expression, mashup query, or visual calculation) |
| 7 | `path` | `Utf8` | Canonical artifact path to the expression owner |
| 8 | `expression` | `Utf8` | Raw expression text |
| 9 | `is_mode_decided` | `Boolean` | `false` when an M query has the mode `stmt` only because its result type is not known, otherwise `true` |

## Table Rows

Unlike the non-null catalog tables, VertiPaq table-row exports (`bloodpbi export-table`, `bloodpbi export-tables`, `bloodpbi.export.TableStream`, `bloodpbi_table_stream_*`, `bloodpbi_model_*`, and `bloodpbi_*_arrow_stream_open`) preserve SQL `NULL` values decoded from VertiPaq `NULL_DATA_ID` entries. Every emitted field has `nullable = true` in Arrow IPC and Arrow C Stream (`ARROW_FLAG_NULLABLE = 2`) and `OPTIONAL` repetition in Parquet V2.

### Type Mapping

| VertiPaq / Model `DataType` | Arrow IPC Type | Arrow C Format | Parquet V2 Physical Type | Parquet V2 Logical / Converted Annotation | Notes |
|---|---|---|---|---|---|
| `int64` | `Int64` | `l` | `INT64` | None | 64-bit signed integer supporting dictionary and value (`base_id`, `magnitude`) encoding |
| `double` | `Float64` | `g` | `DOUBLE` | None | 64-bit IEEE 754 floating-point |
| `boolean` | `Boolean` | `b` | `BOOLEAN` | None | Non-null booleans packed 8 per byte in Parquet after `NULL`s are omitted |
| `decimal` | `Decimal128(38, 4)` | `d:38,4` | `FIXED_LEN_BYTE_ARRAY(16)` | `ConvertedType::DECIMAL` (`scale=4`, `precision=38`) and `LogicalType::Decimal(scale=4, precision=38)` | VertiPaq currency values store ten-thousandths as signed 64-bit integers, sign-extended to 128-bit big-endian two's complement in Parquet and little-endian in Arrow |
| `dateTime` (in nanosecond range) | `Timestamp(ns)` (timezone `None`) | `tsn:` | `INT64` | `LogicalType::Timestamp(isAdjustedToUTC=false, unit=NANOS)` | Converted from OLE Automation days since `1899-12-30` (with negative-day fractional handling) when all values satisfy `\|day - 1970-01-01\| < 106,751` days |
| `dateTime` (outside nanosecond range) | `Timestamp(us)` (timezone `None`) | `tsu:` | `INT64` | `LogicalType::Timestamp(isAdjustedToUTC=false, unit=MICROS)` | Selected automatically whenever any date in the column exceeds the nanosecond window, up to `100,000,000` days from `1970-01-01` |
| `string` | `LargeUtf8` | `U` | `BYTE_ARRAY` | `ConvertedType::UTF8` and `LogicalType::String` | Decoded from UTF-16LE or XM Huffman (`0xABA91`/`0xABA92`) `.dictionary` pages into UTF-8 |
| `automatic`, `binary`, `unknown`, `variant` | Inferred from storage | Matches inferred Arrow type | Matches inferred Arrow type | Matches inferred Arrow type | Dictionary `Long` maps to `Int64`, `Real` to `Float64`, and `Text` to `LargeUtf8`, while an empty dictionary maps to `Float64` if value-encoded and `LargeUtf8` otherwise |

### Parquet V2 Layout

- Every Parquet V2 file sets `FileMetaData.version = 2` and `TypeDefinedOrder` `column_orders`, using `REPETITION_OPTIONAL` on VertiPaq table-row columns and `REPETITION_REQUIRED` on catalog columns.
- Data pages use `DATA_PAGE_V2` (`PAGE_MAX_ROWS = 20,480`, `PAGE_TARGET_BYTES = 1,048_576`). Optional columns write hybrid `RLE` / 8-bit bit-packed definition levels directly without a 4-byte length prefix (`definition_levels_byte_length` in `DataPageHeaderV2`) and keep definition levels uncompressed, compressing only the value bytes with checksum-free `std.compress.zstd` frames (`CODEC_ZSTD = 6`, `checksum = false`, setting `is_compressed = false` on empty or all-`NULL` value payloads).
- Non-boolean column chunks build a candidate dictionary up to `32,768` distinct entries and `2,097,152` uncompressed bytes (`2 MiB`). When the raw dictionary plus estimated bit-packed indices are smaller than `PLAIN` encoding, the chunk emits one Zstd-compressed `DICTIONARY_PAGE` followed by `RLE_DICTIONARY` (`Encoding = 8`) `DATA_PAGE_V2` pages, and otherwise falls back automatically to `PLAIN`.
- Every column chunk and data page records `Statistics` (`min_value`, `max_value`, `null_count`, and `distinct_count` when dictionary-encoded), normalizing `-0.0` to `+0.0`, omitting floating-point bounds when `NaN` appears, and truncating `BYTE_ARRAY` bounds above `64` bytes on valid UTF-8 scalar boundaries (`truncated_min <= actual_min` and `truncated_max >= actual_max`).
- Before the `FileMetaData` footer, the writer emits `ColumnIndex` (`null_pages`, `min_values`, `max_values`, `boundary_order`, `null_counts`) and `OffsetIndex` (`offset`, `compressed_page_size` including the Thrift page header, `first_row_index`) structures for every column chunk so DuckDB, Polars, and PyArrow skip non-matching `20,480`-row pages inside a row group.
- Each non-empty decoded batch (up to `--batch-rows`, default `65536`) writes one Parquet row group in `parquet` mode, or one Arrow `RecordBatch` message in `ipc` mode.

### Column Selection and Edge Cases

- **Default `rowNumber` omission**: when `--column` (CLI) or `columns_json` (C ABI) is omitted, `TableStream` exports every column of the table except engine-internal `ColumnKind.RowNumber` columns. Table and column names match ASCII case-insensitively, and engine system tables (`SystemFlags` bit set) are hidden.
- **Explicit projection**: repeated `--column` flags (or a non-empty JSON array of names in `columns_json`) export only the requested columns in the exact order given.
- **0-row tables**: tables with one or more columns and `0` rows succeed in both formats and preserve the full column schema (`0` row groups in Parquet, or a schema message followed immediately by the end-of-stream marker in Arrow IPC).
- **0-column measure-only tables**: Parquet cannot represent a 0-column file, so `parquet` and `parquet_batches` return `EmptySchema` before opening or committing any output file (the CLI exits with status `2` and suggests `--format ipc`). Arrow IPC (`ipc`) succeeds and emits a 0-column, 0-row Arrow IPC stream.
- **Streaming formats**: the CLI exposes `parquet` (one multi-row-group Parquet file) and `ipc` (one Arrow IPC stream). `TableStream` and `bloodpbi_table_stream_open` also accept `parquet_batches` (one complete Parquet file per batch) and `ipc_batches` (one complete Arrow IPC stream per batch).

## Audit Rules

`bloodpbi audit` runs fourteen rules against the decoded artifact. Rules that depend on an absent section (for example visual reference, unused-measure, and hidden-only-column checks when no report is present, or dictionary checks when no VertiPaq storage is present) are skipped.

### Rules

| # | `rule_id` | Default Severity | Category | Trigger Condition | `wasted_bytes` |
|---:|---|---|---|---|---|
| 1 | `broken-visual-ref` | `error` | `reference` | A report, page, or visual field reference targets a missing table, missing column, missing measure, missing hierarchy level, or column/measure kind mismatch (deduplicated per `(path, kind, field_label)`) | `0` |
| 2 | `relocated-measure-ref` | `warning` | `reference` | A report, page, or visual `measure` (or `unknown`) field reference targets a measure name that does not exist on the referenced table but does exist on another table in the model | `0` |
| 3 | `broken-dax-ref` | `error` | `reference` | A DAX formula in a measure, report extension measure, calculated column, calculated partition, calculation item, calculation group selection expression, RLS table filter, or visual calculation references a missing table, missing column, or missing measure (visual calculations check table and table-qualified field references against the semantic model, while their unqualified bracket identifiers bind visual-matrix columns) | `0` |
| 4 | `broken-relationship-ref` | `error` | `reference` | Either the `from` or `to` endpoint of a relationship references a table or column that does not exist in the semantic model | `0` |
| 5 | `bidirectional-relationship` | `warning` | `relationship` | A relationship has `cross_filter == bothDirections` | `0` |
| 6 | `many-to-many-relationship` | `warning` | `relationship` | A relationship has both `from_cardinality == many` and `to_cardinality == many` | `0` |
| 7 | `inactive-relationship` | `info` | `relationship` | A relationship has `is_active == false` | `0` |
| 8 | `rls-empty-role` | `warning` | `security` | A security role has zero table permissions or every table permission filter expression is blank, `TRUE`, or `TRUE()` (ignoring spaces and ASCII case), and no table or column permission sets `metadataPermission` to `none` | `0` |
| 9 | `rls-unfiltered-table` | `warning` | `security` | A role names a table permission whose `filter_expression` is blank, `TRUE`, or `TRUE()` (ignoring spaces and ASCII case) and whose `metadata_permission` is not `none` | `0` |
| 10 | `unused-column` | `warning` (`info` without a report) | `storage` | A column is unreachable from report field references, measures, calculation items, calculation group selection expressions, table `refreshPolicy` expressions, calculated table expressions, DAX user-defined functions, hierarchies, date table key columns (`data_category == "Time"` and `is_key == true`), relationships, RLS filters, and transitive dependencies of used columns (calculated expressions, `sort_by_column`, and Field Parameter `group_by_columns`). Excludes `rowNumber` columns, auto-date tables, and calculation group tables. Downgraded to `info` when no report is audited alongside the model | Stored column `total_bytes` (`data_bytes + dictionary_bytes + hierarchy_bytes`, or `0` without storage) |
| 11 | `unused-measure` | `warning` | `storage` | When a report is present, a model or report-extension measure (excluding auto-date tables) is unreachable from report, page, and visual field references, visual calculations, calculation items, calculation group selection expressions, calculated columns, calculated partitions, refresh policy expressions, RLS filters, and DAX user-defined functions | Stored bytes of prunable columns transitively read by this measure and unreachable from all live report and model roots (`0` without storage) |
| 12 | `hidden-only-column` | `warning` | `storage` | When a report is present, a used prunable column is unreachable from report-level filters, non-visual model roots, visible pages, `tooltip` or `drillthrough` pages, pages reachable via `PageNavigation` links, `pageNavigator` visuals, or bookmark `activeSection` targets, and visuals that are visible by default or un-hidden by any bookmark | Stored column `total_bytes` (`0` without storage) |
| 13 | `high-cardinality-column` | `warning` | `storage` | A stored column meets BOTH `distinct_count >= 100,000` AND `dictionary_bytes >= 1,048,576` (`1 MiB`). Excludes auto-date tables and columns whose name starts with `RowNumber-` (ASCII case-insensitive). Both thresholds are configurable via `bloodpbi.audit.Options` | Column `dictionary_bytes` |
| 14 | `auto-date-table-bloat` | `warning` | `storage` | Any table in the semantic model or VertiPaq storage whose name starts with `LocalDateTable_` or `DateTableTemplate_` (ASCII case-insensitive) | Whole table `total_bytes` from VertiPaq storage (`0` without storage) |

### Ordering and `reclaimable_bytes`

- Findings appear in `Rule.ALL` declaration order (1 through 14). Within each storage rule (`unused-column`, `unused-measure`, `hidden-only-column`, `high-cardinality-column`, `auto-date-table-bloat`), findings sort by `wasted_bytes` descending, preserving model order on ties.
- `reclaimable_bytes` equals the saturating sum of `wasted_bytes` across `unused-column` and `auto-date-table-bloat` findings only. Because `unused-column` excludes auto-date tables, these two sets never overlap.
- `unused-measure`, `hidden-only-column`, and `high-cardinality-column` report `wasted_bytes` to rank indirect or conditional storage bloat without adding to `reclaimable_bytes`, avoiding double counting when multiple unused measures share a column or when bookmarks toggle hidden visuals.

### JSON Output

Default `audit` JSON contains:

- `artifact_name`: artifact basename
- `counts`: object with keys `tables`, `columns`, `measures`, `relationships`, `roles`, `pages`, `visuals`, `field_refs`, `unused_columns`, `unused_measures`, `errors`, `warnings`, `infos`
- `total_bytes`: total VertiPaq bytes across all tables (`0` without storage)
- `reclaimable_bytes`: non-overlapping reclaimable byte total
- `findings`: array of objects with keys `rule_id`, `severity`, `category`, `object_type`, `object_name`, `path`, `wasted_bytes`, `message`

With `--jsonl`, each line is one finding JSON object containing `artifact_name` followed by the eight finding keys above.

## Extracted Expressions

`bloodpbi expressions` and the `expressions` catalog table extract every non-blank M, DAX, native T-SQL, and MDX expression in deterministic order: table partitions, calculated columns, measures, calculation items, calculation group selection expressions, table refresh policy expressions, shared model expressions, DAX user-defined functions, RLS table filter expressions, `DataMashup` queries, report extension measures, and visual calculations. Whitespace-only expressions are skipped.

### Expression Kinds

| `kind` | `source_lang` | `mode` | Source in Canonical Model | `path` Pattern |
|---|---|---|---|---|
| `partition` | `m_query` | `stmt` | Table partitions with `kind` of `m` or `policyRange` | `tables/<table>/partitions/<partition>` |
| `nativeQuery` | `tsql`, `dax`, or `mdx` | `stmt` | Table partitions with `kind` of `query` (excluding `.rdl` `StoredProcedure` and `TableDirect` datasets) | `tables/<table>/partitions/<partition>` |
| `sharedExpression` | `m_query` | `expr` or `stmt` | `semantic_model.expressions[]` (see [M Result Types](#m-result-types)) | `expressions/<name>` |
| `mashupQuery` | `m_query` | `stmt` or `expr` | `mashup.queries[]` (see [M Result Types](#m-result-types)) | `mashup/queries/<name>` |
| `measure` | `dax` | `expr` | `semantic_model.tables[].measures[]` and non-duplicate `report.extension_measures[]` | `tables/<table>/measures/<measure>` or `report/extensions/tables/<table>/measures/<measure>` |
| `calculatedColumn` | `dax` | `expr` | `semantic_model.tables[].columns[]` with non-blank `expression` | `tables/<table>/columns/<column>` |
| `calculatedTable` | `dax` | `expr` | Table partitions with `kind` of `calculated` | `tables/<table>/partitions/<partition>` |
| `calculationItem` | `dax` | `expr` | `semantic_model.tables[].calculation_items[]` | `tables/<table>/calculationItems/<item>` |
| `calculationGroupSelection` | `dax` | `expr` | `semantic_model.tables[].calculation_group` (`multipleOrEmptySelectionExpression` and `noSelectionExpression`) | `tables/<table>/calculationGroup/<property>` |
| `refreshPolicy` | `m_query` | `stmt` or `expr` | `semantic_model.tables[].refresh_policy` (`stmt` for `sourceExpression`, `expr` for `pollingExpression`) | `tables/<table>/refreshPolicy/<property>` |
| `function` | `dax` | `expr` | `semantic_model.functions[]` (DAX user-defined functions) | `functions/<name>` |
| `rlsFilter` | `dax` | `expr` | `semantic_model.roles[].table_permissions[]` with non-blank `filter_expression` | `roles/<role>/tables/<table>` |
| `visualCalculation` | `dax` | `expr` | `report.pages[].visuals[].calculations[]` (`NativeVisualCalculation`) | `report/pages/<page_id>/visuals/<visual_id>/calculations/<name>` |

Partitions with `kind` of `none`, `entity`, `calculationGroup`, or `inferred` are not extracted. For Power BI Paginated Reports (`.rdl`), dataset queries emit `kind = "nativeQuery"` with `mode = "stmt"` and `source_lang` classified as `tsql`, `dax` (for `EVALUATE` or `DEFINE` queries), or `mdx`. Paginated Report datasets using `CommandType` of `StoredProcedure` or `TableDirect` populate `partitions` and are omitted from `expressions`, and SSRS VB.NET `=Fields!...` UI bindings populate `field_refs` rather than `expressions`.

### M Result Types

The mode of a shared expression or a mashup query follows its result type. A table gives `stmt`, and every other type gives `expr`. `pkg/mquery` decides the type in this order:

1. **Stored type**: the `PBI_ResultType` annotation or the mashup `result_type`. `Exception` records a failed evaluation and `Any` names no type, so both are ignored.
2. **Inferred type**: the query is parsed and its result is followed through names, calls, selections and operators, without running it.
3. **Fallback**: a query that stays undecided gets `stmt` and `is_mode_decided = false`. The rule is the same for shared expressions and mashup queries.

The inference applies these rules:

- **Names** resolve by the scope rules of the M specification: `let` members and record fields see each other in any order, and a member hides itself unless `@` precedes it. After that a name resolves to a query of the same section, a table that the model loads from M, a query of the other section, and last a library symbol.
- **Library calls** take the return type that Microsoft publishes for the function (`fixtures/m-library/symbols.json`). A function declared `any` is undecided unless the `refinements` list of that file quotes documentation that settles it. A name that the library does not list, such as a custom connector, is undecided.
- **Calls to M functions** take the declared return type or the type of the body. A function that returns its parameter returns the argument.
- **Selections** read record, list and `#table` literals. A row of a table is a record and a column is a list. Any other field is undecided, so a navigation step such as `Source{[Schema="dbo", Item="Orders"]}[Data]` is undecided when it is the last step.
- **Two possible results** (`if`, `try`, `??` and `&`): a `null`, an `error` or an undecided side does not count against the other side. A table on one side and another type on the other side is undecided.

A query is also undecided when it does not parse, has more than 262,144 tokens, nests expressions or references deeper than 96 levels, or comes after the first 4,194,304 tokens of the artifact. Each query is parsed once and each part of it is decided once, so the time grows with the size of the text.

`tests/test_result_types.py` removes the stored result types from the MIT-licensed samples and compares the inferred modes with them. `stmt` is the fallback because the only undecided queries among those samples are navigation steps that Power BI stored as `Table`, and because `bloodglot batch` also assumes `stmt` without a mode.

### JSONL vs Catalog Fields

Each line emitted by `bloodpbi expressions` (and `bloodpbi_expressions_jsonl_into`) contains ten fields:

- `id`, `source_lang`, `mode`, `is_mode_decided`, `kind`, `table`, `name`, `path`, `expression`, and `text`

The `text` key repeats `expression` so the output pipes directly into `bloodglot batch` without transformation. In the `expressions` catalog table (`export-catalog`), `artifact_name` is added at ordinal 0, `table` is named `table_name`, and the duplicate `text` column is omitted.

### BLAKE3 Identifiers

Each expression receives a stable identifier derived solely from its `(kind, table, name)` triple, so edits to expression bodies or unrelated objects do not churn identifiers:

1. Lowercase `table` and `name` using ASCII case folding (`kind` is already canonical).
2. Concatenate three length-prefixed parts into a byte buffer: `[kind, ascii_lower(table), ascii_lower(name)]`, writing each part as a little-endian `u64` byte length followed by its UTF-8 bytes.
3. Compute the BLAKE3 hash of the buffer, take the first 16 bytes (128 bits), and lowercase hex-encode them into 32 characters.
4. Format the base identifier as `<kind>-<32-char-hex>`.
5. If multiple extracted expressions produce the same base identifier, keep the first unchanged and append `-2`, `-3`, and so on in traversal order.

## Model Diff

`bloodpbi diff <BEFORE_PATH> <AFTER_PATH>` and `bloodpbi_diff_bytes_into` compare two Power BI artifacts across any combination of supported formats (for example `.pbix` against `.pbit`, `.pbix` against `.pbip`, or `model.bim` against `definition/*.tmdl`).

### Output Fields

| Key | Type | Description |
|---|---|---|
| `before_name` | `string` | Basename of the older artifact |
| `after_name` | `string` | Basename of the newer artifact |
| `summary` | `object` | Per-object counts keyed by `table`, `column`, `measure`, `relationship`, `role`, `page`, and `visual`, each holding `{ "added", "removed", "modified" }` |
| `changes` | `array` | Ordered list of `ModelChange` objects: `{ "kind", "object_type", "object_name", "path", "changed_properties" }` |
| `storage` | `object` | Byte-footprint comparison: `{ "before_bytes", "after_bytes", "delta_bytes", "deltas" }` |

Each change `kind` is one of `added`, `removed`, or `modified`. Only `modified` entries populate `changed_properties`, while `added` and `removed` entries emit an empty array `[]`.

### Compared Objects

Objects are listed in fixed `DiffObject.ALL` order (`table`, `column`, `measure`, `relationship`, `role`, `page`, `visual`). Pairing keys match ASCII case-insensitively, and when duplicate keys appear on a side, occurrence `N` pairs with occurrence `N` on the other side.

| `object_type` | Pairing Key | `object_name` Format | Compared Properties (`changed_properties`) |
|---|---|---|---|
| `table` | `table.name` | `<table_name>` | `name`, `description`, `data_category`, `is_hidden`, `is_private`, `partitions`, `hierarchies`, `calculation_items`, `calculation_group`, `refresh_policy` |
| `column` | `<table.name>\n<column.name>` | `<table>[<column>]` | `name`, `kind`, `data_type`, `source_column`, `expression`, `description`, `format_string`, `display_folder`, `data_category`, `summarize_by`, `sort_by_column`, `is_hidden`, `is_key`, `is_nullable`, `group_by_columns`, `extended_properties` |
| `measure` | `measure.name` (matched across tables, including non-duplicate `report.extension_measures`) | `<table>[<measure>]` | `name`, `table`, `expression`, `description`, `format_string`, `format_string_expression`, `display_folder`, `data_type`, `is_hidden` |
| `relationship` | `from_table[from_column] -> to_table[to_column]` | `from_table[from_column] -> to_table[to_column]` | `from_cardinality`, `to_cardinality`, `cross_filter`, `is_active`, `relies_on_referential_integrity` |
| `role` | `role.name` | `<role_name>` | `name`, `description`, `model_permission`, `table_permissions`, `column_permissions`, `members` |
| `page` | `page.id` | `<page_id>` | `display_name`, `page_type`, `background_image`, `background_color`, `size`, `is_hidden`, `is_navigation_target`, `field_refs` |
| `visual` | `<page.id>\n<visual.id>` | `<visual_id>` | `visual_type`, `title`, `parent_group`, `image_path`, `text_preview`, `position`, `size`, `z`, `is_hidden`, `is_unhidden_by_bookmark`, `field_refs`, `show_all_roles`, `calculations` |

Because measures pair by `measure.name` across tables, moving a measure to a different display table reports one `modified` measure with `changed_properties: ["table"]` rather than a deletion and addition.

### Normalization

To avoid false positives when comparing `.pbix`, `.pbit`, `.pbip`, `model.bim`, `model.json`, and `definition/*.tmdl` exports of the same model, `diff_artifacts` applies seven normalization rules:

- **Order independence**: top-level tables, columns, measures, relationships, roles, pages, visuals, and nested table partitions, hierarchies, calculation items, role table permissions, and role members are matched by key rather than declaration order.
- **Page tab order ignored**: page tab order (`ordinal`) is excluded from page property comparisons so inserting, removing, or reordering tabs does not mark unchanged pages as modified.
- **`lineage_tag` ignored**: `lineage_tag` fields on tables, columns, measures, and hierarchies are excluded from property comparisons.
- **Auto-generated relationship names ignored**: relationships pair by their `from` and `to` table/column endpoints, so regenerated GUID names never trigger spurious diffs.
- **Internal `rowNumber` columns excluded**: columns with `kind == rowNumber` (written only by the VertiPaq engine inside `.pbix` / ABF models) are skipped.
- **Unknown measure data types ignored**: `Measure.data_type` compares equal when either side is `unknown`, because some formats omit inferred measure types.
- **Code normalization**: DAX, M, and SQL expressions (on partitions, calculated columns, measures, format string expressions, calculation items, visual calculations, and RLS filters) ignore `\r\n` versus `\n` line endings and leading or trailing whitespace.

### Storage Deltas

The `storage` object compares `StorageSummary` totals and emits `storage.deltas` (represented by `ModelDiff.byte_deltas` in Blood) containing entries with `{ "table", "column", "before_bytes", "after_bytes", "delta_bytes" }`:

- Each table with a changed total emits a table-level entry with `column == ""` followed by one entry per column whose `total_bytes` changed.
- Tables and columns where `before_bytes == after_bytes` are omitted from `storage.deltas`.
- `delta_bytes` is the signed difference `after_bytes - before_bytes`, clamped to the signed 64-bit integer range.
- Comparing an artifact with VertiPaq storage (such as `.pbix`) against a metadata-only format (such as `.pbit` or `definition/*.tmdl`) treats the missing storage side as `0` bytes.
