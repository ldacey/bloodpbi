"""Builds real Power BI files with the Python standard library only."""

from __future__ import annotations

import codecs
import ctypes
import io
import itertools
import json
import random
import sqlite3
import struct
import sys
import textwrap
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

JsonObject = dict[str, Any]

DATABASE_NAME = "Sales"
COMPATIBILITY_LEVEL = 1567
DATA_SOURCE_VERSION_CODES = {"powerBI_V1": 0, "powerBI_V2": 1, "powerBI_V3": 2}
DATE_TABLE_NAME = "LocalDateTable_0f4a5d3c-6a0e-4a55-9d0b-5c7c1c2f8a11"
ROW_NUMBER_COLUMN_NAME = "RowNumber-2662979B-1795-4F74-8F37-6A1BA8059B61"
BROKEN_MEASURE_NAME = "Deleted Measure"
HEALTHY_CARD_MEASURE_NAME = "Order Count"

ABF_SIGNATURE = "STREAM_STORAGE_SIGNATURE_)!@#$%^&*("
ABF_PAGE_BYTES = 4096
ABF_SERVER_ROOT = "C:\\Power BI\\Data"
HIERARCHY_TABLE_PREFIX = "H$"
XPRESS9_BANNER = "This backup was created using XPress9 compression.\0"
XPRESS9_MULTITHREADED_BANNER = "This backup was created using multithreaded XPrs9.\0"
XPRESS9_CHUNK_BYTES = 0x200000
FSCTL_SET_SPARSE = 0x900C4

DATA_TYPE_CODES = {"string": 2, "int64": 6, "double": 8, "dateTime": 9, "decimal": 10, "boolean": 11}
COLUMN_KIND_CODES = {"data": 1, "calculated": 2, "rowNumber": 3, "calculatedTableColumn": 4}
SUMMARIZE_BY_CODES = {"default": 1, "none": 2, "sum": 3}
PARTITION_KIND_CODES = {"calculated": 2, "m": 4}
MODEL_PERMISSION_CODES = {"none": 1, "read": 2}
HASH_ENCODING_HINT = 1

SALES_QUERY = (
    "let\n"
    '    Source = Csv.Document(File.Contents(SourceFolder & "\\sales.csv"), [Delimiter=",", Encoding=65001]),\n'
    '    #"Promoted Headers" = Table.PromoteHeaders(Source, [PromoteAllScalars=true])\n'
    "in\n"
    '    #"Promoted Headers"'
)
REGION_QUERY = (
    "let\n"
    '    Source = Sql.Database("sql.example.com", "Retail"),\n'
    '    Region = Source{[Schema="dbo", Item="Region"]}[Data]\n'
    "in\n"
    "    Region"
)
SOURCE_FOLDER_QUERY = '"C:\\Data" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]'
MARGIN_SHARE_EXPRESSION = (
    "VAR MarginAmount =\n"
    "    SUM ( Sales[Margin] )\n"
    "RETURN\n"
    "    DIVIDE ( MarginAmount, [Total Sales] )"
)
DATE_TABLE_EXPRESSION = (
    "Calendar(Date(Year(MIN('Sales'[Order Date])), 1, 1), Date(Year(MAX('Sales'[Order Date])), 12, 31))"
)
REGION_FILTER_EXPRESSION = '[Country] IN { "Germany", "France" }'


@dataclass(frozen=True)
class ColumnStorage:
    """The stored size of one column and the counts its metadata records.

    Args:
        table_name: The table that holds the column.
        column_name: The column.
        row_count: The rows of the table.
        distinct_count: The distinct values of the column.
        data_bytes: The size of the .idf file.
        dictionary_bytes: The size of the .dictionary file, or 0 for a column without one.
        hierarchy_bytes: The size of the attribute hierarchy.
        has_statistics: Whether the metadata records the counts, which are otherwise in .idfmeta only.
    """

    table_name: str
    column_name: str
    row_count: int
    distinct_count: int
    data_bytes: int
    dictionary_bytes: int
    hierarchy_bytes: int
    has_statistics: bool = True


UNUSED_COLUMN_STORAGE = ColumnStorage("Sales", "Order Comment", 250_000, 240_000, 1_000_000, 4_000_000, 242_880)
COLUMN_STORAGES = (
    ColumnStorage("Sales", "Order Key", 250_000, 250_000, 90_000, 0, 40_000),
    ColumnStorage("Sales", "Order Date", 250_000, 1_200, 24_000, 10_400, 2_400),
    ColumnStorage("Sales", "Region Key", 250_000, 12, 8_000, 1_100, 96),
    ColumnStorage("Sales", "Net Amount", 250_000, 42_000, 60_000, 340_000, 84_000),
    UNUSED_COLUMN_STORAGE,
    ColumnStorage("Sales", "Margin", 250_000, 42_000, 61_000, 341_000, 84_000),
    ColumnStorage("Region", "Region Key", 12, 12, 64, 1_100, 96, has_statistics=False),
    ColumnStorage("Region", "Region Name", 12, 12, 64, 1_500, 96, has_statistics=False),
    ColumnStorage("Region", "Country", 12, 5, 56, 1_300, 40, has_statistics=False),
    ColumnStorage(DATE_TABLE_NAME, "Date", 1_461, 1_461, 2_100, 12_000, 5_900),
    ColumnStorage(DATE_TABLE_NAME, "Year", 1_461, 4, 72, 1_000, 32),
)

METADATA_SCHEMA = """
CREATE TABLE [Model] (ID INTEGER PRIMARY KEY, Name TEXT, Description TEXT, StorageLocation TEXT,
    DefaultMode INTEGER, DefaultDataView INTEGER, Culture TEXT, Collation TEXT, ModifiedTime INTEGER, Version INTEGER,
    DefaultPowerBIDataSourceVersion INTEGER);
CREATE TABLE [Table] (ID INTEGER PRIMARY KEY, ModelID INTEGER, Name TEXT COLLATE NOCASE, DataCategory TEXT,
    Description TEXT, IsHidden INTEGER, TableStorageID INTEGER, ModifiedTime INTEGER, StructureModifiedTime INTEGER,
    SystemFlags INTEGER, ShowAsVariationsOnly INTEGER, IsPrivate INTEGER, LineageTag TEXT);
CREATE TABLE [Column] (ID INTEGER PRIMARY KEY, TableID INTEGER, ExplicitName TEXT, InferredName TEXT,
    ExplicitDataType INTEGER, InferredDataType INTEGER, DataCategory TEXT, Description TEXT, IsHidden INTEGER,
    State INTEGER, IsUnique INTEGER, IsKey INTEGER, IsNullable INTEGER, Alignment INTEGER, SummarizeBy INTEGER,
    ColumnStorageID INTEGER, Type INTEGER, SourceColumn TEXT, Expression TEXT, FormatString TEXT,
    SortByColumnID INTEGER, AttributeHierarchyID INTEGER, SystemFlags INTEGER, DisplayFolder TEXT,
    EncodingHint INTEGER, LineageTag TEXT);
CREATE TABLE [Measure] (ID INTEGER PRIMARY KEY, TableID INTEGER, Name TEXT, Description TEXT, DataType INTEGER,
    Expression TEXT, FormatString TEXT, IsHidden INTEGER, State INTEGER, DisplayFolder TEXT,
    FormatStringDefinitionID INTEGER, LineageTag TEXT);
CREATE TABLE [Partition] (ID INTEGER PRIMARY KEY, TableID INTEGER, Name TEXT, Description TEXT,
    DataSourceID INTEGER, QueryDefinition TEXT, State INTEGER, Type INTEGER, PartitionStorageID INTEGER,
    Mode INTEGER, DataView INTEGER);
CREATE TABLE [Relationship] (ID INTEGER PRIMARY KEY, ModelID INTEGER, Name TEXT, IsActive INTEGER, Type INTEGER,
    CrossFilteringBehavior INTEGER, JoinOnDateBehavior INTEGER, RelyOnReferentialIntegrity INTEGER,
    FromTableID INTEGER, FromColumnID INTEGER, FromCardinality INTEGER, ToTableID INTEGER, ToColumnID INTEGER,
    ToCardinality INTEGER, State INTEGER);
CREATE TABLE [Role] (ID INTEGER PRIMARY KEY, ModelID INTEGER, Name TEXT, Description TEXT, ModelPermission INTEGER);
CREATE TABLE [TablePermission] (ID INTEGER PRIMARY KEY, RoleID INTEGER, TableID INTEGER, FilterExpression TEXT,
    State INTEGER, ErrorMessage TEXT);
CREATE TABLE [Hierarchy] (ID INTEGER PRIMARY KEY, TableID INTEGER, Name TEXT, Description TEXT, IsHidden INTEGER,
    State INTEGER, HierarchyStorageID INTEGER, DisplayFolder TEXT, LineageTag TEXT);
CREATE TABLE [Level] (ID INTEGER PRIMARY KEY, HierarchyID INTEGER, Ordinal INTEGER, Name TEXT, Description TEXT,
    ColumnID INTEGER, LineageTag TEXT);
CREATE TABLE [Expression] (ID INTEGER PRIMARY KEY, ModelID INTEGER, Name TEXT, Description TEXT, Kind INTEGER,
    Expression TEXT, QueryGroupID INTEGER, LineageTag TEXT);
CREATE TABLE [ColumnStorage] (ID INTEGER PRIMARY KEY, ColumnID INTEGER, Name TEXT, StoragePosition INTEGER,
    DictionaryStorageID INTEGER, Settings INTEGER, Statistics_DistinctStates INTEGER, Statistics_RowCount INTEGER);
CREATE TABLE [ColumnPartitionStorage] (ID INTEGER PRIMARY KEY, ColumnStorageID INTEGER, PartitionStorageID INTEGER,
    DataVersion INTEGER, State INTEGER, StorageFileID INTEGER);
CREATE TABLE [DictionaryStorage] (ID INTEGER PRIMARY KEY, ColumnStorageID INTEGER, Type INTEGER, DataType INTEGER,
    StorageFileID INTEGER, Size INTEGER);
CREATE TABLE [AttributeHierarchy] (ID INTEGER PRIMARY KEY, ColumnID INTEGER, State INTEGER,
    AttributeHierarchyStorageID INTEGER);
CREATE TABLE [AttributeHierarchyStorage] (ID INTEGER PRIMARY KEY, AttributeHierarchyID INTEGER, SortOrder INTEGER,
    DistinctDataCount INTEGER, SystemTableID INTEGER, StorageFileID INTEGER);
CREATE TABLE [StorageFolder] (ID INTEGER PRIMARY KEY, OwnerID INTEGER, OwnerType INTEGER, Path TEXT);
CREATE TABLE [StorageFile] (ID INTEGER PRIMARY KEY, StorageFolderID INTEGER, FileName TEXT);
"""


ROWS_SCHEMA = """
CREATE TABLE [PartitionStorage] (ID INTEGER PRIMARY KEY, PartitionID INTEGER, StoragePosition INTEGER);
ALTER TABLE [DictionaryStorage] ADD COLUMN BaseId INTEGER;
ALTER TABLE [DictionaryStorage] ADD COLUMN Magnitude REAL;
"""
ROWS_TABLE_NAME = "Readings"
EMPTY_TABLE_NAME = "Pending"
MEASURE_TABLE_NAME = "Totals"
ROWS_PARTITION_COUNT = 2
NULL_DATA_IDENTIFIER = 2
MAXIMUM_DATA_IDENTIFIER = 0xFFFF_FFFF
HYBRID_RUN_CLASS = 0xABA5A
PACKED_CLASS_BASE = 0xABA36
PACKED_BIT_WIDTHS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 16, 21, 32)
SHORTEST_RUN = 3
CURRENCY_UNITS = 10_000
FIRST_COLUMN_DATE = datetime(1899, 12, 30)
ZERO_BLOCK = bytes(16 * 1024 * 1024)


@dataclass(frozen=True)
class RowColumn:
    """One column of the table with rows, stored through a dictionary or by value.

    Args:
        name: The column name.
        data_type: The TMSL data type.
        stored_values: The dictionary in data ID order, or the range of numbers of a column stored by value.
        positions: The position in the stored values for each row, or None for NULL.
    """

    name: str
    data_type: str
    stored_values: tuple[Any, ...] | range
    positions: tuple[int | None, ...]


def split_lines(text: str) -> str | list[str]:
    """Stores text of several lines as the list of lines that TMSL uses.

    Args:
        text: The text to store.
    """
    return text.split("\n") if "\n" in text else text


def join_lines(value: str | list[str]) -> str:
    """Joins TMSL text that may be a list of lines.

    Args:
        value: The stored text.
    """
    return value if isinstance(value, str) else "\n".join(value)


def encode_json(value: Any) -> str:
    """Encodes a value as compact JSON text.

    Args:
        value: The value to encode.
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def build_database_definition() -> JsonObject:
    """Builds the TMSL database that every fixture describes."""
    relationships = [
        {
            "name": "relationship-region",
            "fromTable": "Sales",
            "fromColumn": "Region Key",
            "toTable": "Region",
            "toColumn": "Region Key",
        },
        {
            "name": "relationship-date",
            "joinOnDateBehavior": "datePartOnly",
            "fromTable": "Sales",
            "fromColumn": "Order Date",
            "toTable": DATE_TABLE_NAME,
            "toColumn": "Date",
        },
    ]
    role = {
        "name": "Core Europe",
        "modelPermission": "read",
        "tablePermissions": [{"name": "Region", "filterExpression": REGION_FILTER_EXPRESSION}],
    }
    parameter = {
        "name": "SourceFolder",
        "kind": "m",
        "expression": SOURCE_FOLDER_QUERY,
        "lineageTag": "expression-source-folder",
    }
    return {
        "name": "7d0f2a52-3a0e-4a1b-8f1c-9d7f6d4f2b11",
        "compatibilityLevel": COMPATIBILITY_LEVEL,
        "model": {
            "culture": "en-US",
            "defaultPowerBIDataSourceVersion": "powerBI_V3",
            "tables": [build_sales_table(), build_region_table(), build_date_table()],
            "relationships": relationships,
            "roles": [role],
            "expressions": [parameter],
            "annotations": [{"name": "PBI_QueryOrder", "value": '["SourceFolder","Sales","Region"]'}],
        },
    }


def build_data_column(name: str, data_type: str, summarize_by: str, format_string: str) -> JsonObject:
    """Builds one TMSL column that a query loads.

    Args:
        name: The column name, which is also its source column.
        data_type: The TMSL data type.
        summarize_by: The default aggregation.
        format_string: The format string, or an empty string to leave it out.
    """
    column = {
        "name": name,
        "dataType": data_type,
        "sourceColumn": name,
        "summarizeBy": summarize_by,
        "lineageTag": build_column_tag(name),
    }
    return column | ({"formatString": format_string} if format_string else {})


def build_column_tag(name: str) -> str:
    """Builds the lineage tag of a column.

    Args:
        name: The column name.
    """
    return f"column-{name.lower().replace(' ', '-')}"


def build_partition(name: str, kind: str, expression: str) -> JsonObject:
    """Builds one TMSL import partition.

    Args:
        name: The partition name.
        kind: The source type, m or calculated.
        expression: The M or DAX text of the source.
    """
    return {"name": name, "mode": "import", "source": {"type": kind, "expression": split_lines(expression)}}


def build_sales_table() -> JsonObject:
    """Builds the TMSL fact table, whose comment column nothing uses."""
    margin_column = {
        "type": "calculated",
        "name": "Margin",
        "dataType": "decimal",
        "isDataTypeInferred": True,
        "expression": "[Net Amount] * 0.35",
        "summarizeBy": "sum",
        "lineageTag": "column-margin",
    }
    measures = [
        {
            "name": "Total Sales",
            "expression": "SUM ( Sales[Net Amount] )",
            "formatString": "#,0.00",
            "displayFolder": "Revenue",
            "lineageTag": "measure-total-sales",
        },
        {
            "name": "Margin %",
            "description": "Margin as a share of sales",
            "expression": split_lines(MARGIN_SHARE_EXPRESSION),
            "formatString": "0.0%",
            "lineageTag": "measure-margin-share",
        },
        {
            "name": "Order Count",
            "expression": "DISTINCTCOUNT ( Sales[Order Key] )",
            "formatString": "#,0",
            "lineageTag": "measure-order-count",
        },
    ]
    return {
        "name": "Sales",
        "lineageTag": "table-sales",
        "columns": [
            build_data_column("Order Key", "int64", "none", "0"),
            build_data_column("Order Date", "dateTime", "none", "General Date"),
            build_data_column("Region Key", "int64", "none", "0"),
            build_data_column("Net Amount", "decimal", "sum", "#,0.00"),
            build_data_column("Order Comment", "string", "none", ""),
            margin_column,
        ],
        "measures": measures,
        "partitions": [build_partition("Sales", "m", SALES_QUERY)],
    }


def build_region_table() -> JsonObject:
    """Builds the TMSL dimension table with a hierarchy."""
    hierarchy = {
        "name": "Geography",
        "lineageTag": "hierarchy-geography",
        "levels": [
            {"ordinal": 0, "name": "Country", "column": "Country"},
            {"ordinal": 1, "name": "Region", "column": "Region Name"},
        ],
    }
    return {
        "name": "Region",
        "description": "Sales regions",
        "lineageTag": "table-region",
        "columns": [
            build_data_column("Region Key", "int64", "none", "0") | {"isKey": True},
            build_data_column("Region Name", "string", "none", ""),
            build_data_column("Country", "string", "none", "") | {"dataCategory": "Country"},
        ],
        "hierarchies": [hierarchy],
        "partitions": [build_partition("Region", "m", REGION_QUERY)],
    }


def build_date_table() -> JsonObject:
    """Builds the hidden TMSL table that auto date/time adds."""
    date_column = {
        "type": "calculatedTableColumn",
        "name": "Date",
        "dataType": "dateTime",
        "isNameInferred": True,
        "isDataTypeInferred": True,
        "isHidden": True,
        "sourceColumn": "[Date]",
        "formatString": "General Date",
        "summarizeBy": "none",
        "lineageTag": "column-local-date",
    }
    year_column = {
        "type": "calculated",
        "name": "Year",
        "dataType": "int64",
        "isDataTypeInferred": True,
        "isHidden": True,
        "expression": "YEAR([Date])",
        "formatString": "0",
        "summarizeBy": "none",
        "lineageTag": "column-local-year",
    }
    hierarchy = {
        "name": "Date Hierarchy",
        "lineageTag": "hierarchy-local-date",
        "levels": [{"ordinal": 0, "name": "Year", "column": "Year"}],
    }
    return {
        "name": DATE_TABLE_NAME,
        "isHidden": True,
        "showAsVariationsOnly": True,
        "lineageTag": "table-local-date",
        "columns": [date_column, year_column],
        "hierarchies": [hierarchy],
        "partitions": [build_partition(DATE_TABLE_NAME, "calculated", DATE_TABLE_EXPRESSION)],
    }


def build_field(kind: str, source: JsonObject, name: str) -> JsonObject:
    """Builds one field expression of a report query.

    Args:
        kind: The field kind, Column or Measure.
        source: The source reference, by query alias or by table name.
        name: The field name.
    """
    return {kind: {"Expression": {"SourceRef": source}, "Property": name}}


def select_card_measure(has_broken_visual: bool) -> str:
    """Names the measure that the card reads.

    Args:
        has_broken_visual: Whether the card reads a measure that the model does not hold.
    """
    return BROKEN_MEASURE_NAME if has_broken_visual else HEALTHY_CARD_MEASURE_NAME


def build_title_objects(title: str) -> JsonObject:
    """Builds the formatting objects that set the title of a visual.

    Args:
        title: The title text.
    """
    return {"title": [{"properties": {"text": {"expr": {"Literal": {"Value": f"'{title}'"}}}}}]}


def build_layout(has_broken_visual: bool = True) -> JsonObject:
    """Builds the Report/Layout document with its config properties stored as JSON strings.

    Args:
        has_broken_visual: Whether the card reads a measure that the model does not hold.
    """
    region_entity = {"Name": "r", "Entity": "Region", "Type": 0}
    sales_entity = {"Name": "s", "Entity": "Sales", "Type": 0}
    region_name = build_field("Column", {"Source": "r"}, "Region Name")
    total_sales = build_field("Measure", {"Source": "s"}, "Total Sales")
    card_measure_name = select_card_measure(has_broken_visual)
    card_measure = build_field("Measure", {"Source": "s"}, card_measure_name)

    chart = {
        "name": "v1",
        "layouts": [{"id": 0, "position": {"x": 20, "y": 40, "z": 0, "width": 600, "height": 320.5}}],
        "singleVisual": {
            "visualType": "clusteredColumnChart",
            "projections": {
                "Category": [{"queryRef": "Region.Region Name", "active": True}],
                "Y": [{"queryRef": "Sales.Total Sales"}],
            },
            "prototypeQuery": {
                "Version": 2,
                "From": [region_entity, sales_entity],
                "Select": [
                    region_name | {"Name": "Region.Region Name", "NativeReferenceName": "Region Name"},
                    total_sales | {"Name": "Sales.Total Sales", "NativeReferenceName": "Total Sales"},
                ],
                "OrderBy": [{"Direction": 2, "Expression": total_sales}],
            },
            "vcObjects": build_title_objects("Sales by region"),
        },
    }
    card = {
        "name": "v2",
        "layouts": [{"id": 0, "position": {"x": 640, "y": 40, "z": 1, "width": 200, "height": 120}}],
        "singleVisual": {
            "visualType": "card",
            "projections": {"Values": [{"queryRef": f"Sales.{card_measure_name}"}]},
            "prototypeQuery": {
                "Version": 2,
                "From": [sales_entity],
                "Select": [card_measure | {"Name": f"Sales.{card_measure_name}"}],
            },
        },
    }
    page = {
        "id": 0,
        "name": "Page1",
        "displayName": "Overview",
        "ordinal": 0,
        "width": 1280,
        "height": 720,
        "config": "{}",
        "filters": "[]",
        "visualContainers": [
            visual["layouts"][0]["position"] | {"config": encode_json(visual), "filters": "[]"}
            for visual in (chart, card)
        ],
    }
    return {
        "id": 0,
        "reportId": 0,
        "config": encode_json({"version": "5.59", "activeSectionIndex": 0, "objects": {}}),
        "filters": "[]",
        "layoutOptimization": 0,
        "resourcePackages": [{"resourcePackage": {"name": "SharedResources", "type": 2, "items": []}}],
        "sections": [page],
    }


def build_archive(parts: dict[str, bytes], stored_names: tuple[str, ...] = ()) -> bytes:
    """Builds a ZIP archive with fixed timestamps.

    Args:
        parts: The content of each part by name.
        stored_names: The parts to store without compression.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in parts.items():
            entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_STORED if name in stored_names else zipfile.ZIP_DEFLATED
            archive.writestr(entry, content)
    return buffer.getvalue()


def build_content_types(extensions: dict[str, str]) -> bytes:
    """Builds the [Content_Types].xml part of a package.

    Args:
        extensions: The content type of each file extension.
    """
    defaults = "".join(
        f'<Default Extension="{extension}" ContentType="{content_type}" />'
        for extension, content_type in extensions.items()
    )
    document = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f"{defaults}</Types>"
    )
    return document.encode("utf-8-sig")


def encode_block(content: bytes) -> bytes:
    """Puts the little-endian 32-bit length in front of a block.

    Args:
        content: The block.
    """
    return struct.pack("<I", len(content)) + content


def build_section_document() -> str:
    """Builds the M section document with a parameter, a loaded query and a staging query."""
    queries = {
        "SourceFolder": SOURCE_FOLDER_QUERY,
        "Sales": SALES_QUERY,
        '#"Staging Orders"': "Table.SelectRows(Sales, each [Net Amount] > 0)",
    }
    members = "\n\n".join(f"shared {name} = {expression};" for name, expression in queries.items())
    return f"section Section1;\n\n{members}\n".replace("\n", "\r\n")


def build_metadata_item(item_type: str, item_path: str, entries: dict[str, str]) -> str:
    """Builds one item of the DataMashup metadata XML.

    Args:
        item_type: The item type, AllFormulas or Formula.
        item_path: The section and percent-encoded name of the query.
        entries: The value of each stable entry with its type prefix.
    """
    entry_elements = "".join(
        f'<Entry Type="{entry_type}" Value="{escape(value)}" />' for entry_type, value in entries.items()
    )
    return (
        f"<Item><ItemLocation><ItemType>{item_type}</ItemType><ItemPath>{item_path}</ItemPath></ItemLocation>"
        f"<StableEntries>{entry_elements}</StableEntries></Item>"
    )


def build_data_mashup() -> bytes:
    """Builds a binary DataMashup stream in the [MS-QDEFF] layout."""
    package = (
        '<?xml version="1.0" encoding="utf-8"?><Package xmlns="http://schemas.microsoft.com/DataMashup">'
        "<Version>2.126.0.0</Version><MinVersion>2.21.0.0</MinVersion><Culture>en-US</Culture></Package>"
    )
    package_parts = build_archive(
        {
            "Config/Package.xml": package.encode("utf-8-sig"),
            "[Content_Types].xml": build_content_types({"xml": "text/xml", "m": "application/x-ms-m"}),
            "Formulas/Section1.m": build_section_document().encode("utf-8"),
        }
    )
    permissions = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<PermissionList xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<CanEvaluateFuturePackages>false</CanEvaluateFuturePackages><FirewallEnabled>true</FirewallEnabled>"
        "</PermissionList>"
    )

    staging_entries = {"ResultType": "sTable", "Description": "sOrders & returns", "LoadToReportDisabled": "l1"}
    items = [
        build_metadata_item("AllFormulas", "", {}),
        build_metadata_item("Formula", "Section1/SourceFolder", {"ResultType": "sText"}),
        build_metadata_item("Formula", "Section1/Sales", {"ResultType": "sTable", "FillEnabled": "l1"}),
        build_metadata_item("Formula", "Section1/Sales/Source", {}),
        build_metadata_item("Formula", "Section1/Staging%20Orders", staging_entries),
    ]
    metadata = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<LocalPackageMetadataFile xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<Items>{''.join(items)}</Items></LocalPackageMetadataFile>"
    )
    metadata_content = build_archive({"[Content_Types].xml": build_content_types({"xml": "text/xml"})})
    metadata_blocks = encode_block(metadata.encode("utf-8-sig")) + encode_block(metadata_content)

    version = struct.pack("<I", 0)
    permission_bindings = bytes(range(32))
    return b"".join(
        (
            version,
            encode_block(package_parts),
            encode_block(permissions.encode("utf-8-sig")),
            encode_block(version + metadata_blocks),
            encode_block(permission_bindings),
        )
    )


def build_package_parts(has_broken_visual: bool) -> dict[str, bytes]:
    """Builds the parts that a .pbix file and a .pbit file share.

    Args:
        has_broken_visual: Whether the card reads a measure that the model does not hold.
    """
    return {
        "Version": "1.28".encode("utf-16-le"),
        "[Content_Types].xml": build_content_types({"json": "application/json"}),
        "DataMashup": build_data_mashup(),
        "Report/Layout": encode_json(build_layout(has_broken_visual)).encode("utf-16-le"),
        "Settings": encode_json({"Version": 4, "ReportSettings": {}, "QueriesSettings": {}}).encode("utf-16-le"),
        "Metadata": encode_json({"Version": 5, "AutoCreatedRelationships": []}).encode("utf-16-le"),
    }


def build_pbit(has_broken_visual: bool = True) -> bytes:
    """Builds a .pbit template.

    Args:
        has_broken_visual: Whether the card reads a measure that the model does not hold.
    """
    schema = json.dumps(build_database_definition(), ensure_ascii=False, indent=2)
    return build_archive(build_package_parts(has_broken_visual) | {"DataModelSchema": schema.encode("utf-16-le")})


def build_pbix(compression: str = "none", has_broken_visual: bool = True) -> bytes:
    """Builds a .pbix file with an embedded data model.

    Args:
        compression: How the data model is stored: none, xpress9 or xpress9-multithreaded.
        has_broken_visual: Whether the card reads a measure that the model does not hold.
    """
    data_model = build_abf(DataModelBuilder(build_database_definition()).build_files())
    if compression != "none":
        data_model = compress_abf(data_model, is_multithreaded=compression == "xpress9-multithreaded")
    parts = build_package_parts(has_broken_visual) | {"DataModel": data_model}
    return build_archive(parts, stored_names=("DataModel",))


def mark_file_sparse(descriptor: int) -> None:
    """Turns on sparse storage for an open file on Windows, where it is off by default.

    Args:
        descriptor: The descriptor of a file that is open for writing.
    """
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.DeviceIoControl.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    returned_bytes = ctypes.c_uint32()
    handle = msvcrt.get_osfhandle(descriptor)
    if not kernel.DeviceIoControl(
        handle, FSCTL_SET_SPARSE, None, 0, None, 0, ctypes.byref(returned_bytes), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())


class SparseFile(io.FileIO):
    """A file that leaves out blocks of zeros, so that they take no space on the disk."""

    def __init__(self, path: Path, mode: str) -> None:
        """Opens the file with sparse storage.

        Args:
            path: The file to open.
            mode: The mode of io.FileIO.
        """
        super().__init__(path, mode)
        if sys.platform == "win32":
            mark_file_sparse(self.fileno())

    def write(self, content: bytes) -> int:
        """Writes a block, or moves past it when it is ZERO_BLOCK.

        Args:
            content: The bytes to write.
        """
        if len(content) == len(ZERO_BLOCK) and content == ZERO_BLOCK:
            self.seek(len(content), io.SEEK_CUR)
            return len(content)
        return super().write(content)


def write_sparse_pbix(path: Path, files: dict[str, bytes], gap_blocks: int) -> None:
    """Writes a ZIP64 .pbix file whose stored DataModel holds a hole before its files.

    Args:
        path: The file to write.
        files: The files of the data model.
        gap_blocks: The size of the hole in units of ZERO_BLOCK.
    """
    header_page, content = build_spread_abf(files, gap_blocks * len(ZERO_BLOCK))
    with SparseFile(path, "w") as file, zipfile.ZipFile(file, "w") as archive:
        with archive.open(zipfile.ZipInfo("DataModel"), "w", force_zip64=True) as part:
            part.write(header_page)
            for _ in range(gap_blocks):
                part.write(ZERO_BLOCK)
            part.write(content)
        for name, part_content in build_package_parts(has_broken_visual=False).items():
            archive.writestr(name, part_content, zipfile.ZIP_DEFLATED)


class DataModelBuilder:
    """Writes metadata.sqlitedb and the VertiPaq files that it names."""

    def __init__(self, definition: JsonObject) -> None:
        """Opens an empty metadata database.

        Args:
            definition: The TMSL database to store.
        """
        self._definition = definition
        self._connection = sqlite3.connect(":memory:")
        self._connection.executescript(METADATA_SCHEMA)
        self._next_identifier = 1
        self._table_identifiers: dict[str, int] = {}
        self._partition_identifiers: dict[str, int] = {}
        self._column_identifiers: dict[tuple[str, str], int] = {}
        self._files: dict[str, bytes] = {}

    def build_files(self) -> dict[str, bytes]:
        """Builds every file of the data model by its path in the backup."""
        model = self._definition["model"]
        model_identifier = self._insert(
            "Model",
            Name="Model",
            DefaultMode=0,
            DefaultDataView=0,
            Culture=model["culture"],
            Version=1,
            DefaultPowerBIDataSourceVersion=DATA_SOURCE_VERSION_CODES[model["defaultPowerBIDataSourceVersion"]],
        )
        for table in model["tables"]:
            self._add_table(model_identifier, table)
        for relationship in model["relationships"]:
            self._add_relationship(model_identifier, relationship)
        for role in model["roles"]:
            self._add_role(model_identifier, role)
        for expression in model["expressions"]:
            self._insert(
                "Expression",
                ModelID=model_identifier,
                Name=expression["name"],
                Kind=0,
                Expression=join_lines(expression["expression"]),
                LineageTag=expression["lineageTag"],
            )
        for position, storage in enumerate(COLUMN_STORAGES):
            self._add_column_storage(storage, position)

        self._connection.commit()
        metadata = self._connection.serialize()
        self._connection.close()
        return {
            f"{DATABASE_NAME}.db.xml": build_database_xml(self._definition["compatibilityLevel"]),
            "metadata.sqlitedb": metadata,
            **self._files,
        }

    def _insert(self, table_name: str, **values: str | int | None) -> int:
        """Adds one row and gives its new object identifier.

        Args:
            table_name: The metadata table.
            values: The value of each column.
        """
        identifier = self._next_identifier
        self._next_identifier += 1
        column_names = ", ".join(f"[{name}]" for name in ("ID", *values))
        placeholders = ", ".join("?" for _ in range(len(values) + 1))
        self._connection.execute(
            f"INSERT INTO [{table_name}] ({column_names}) VALUES ({placeholders})",
            (identifier, *values.values()),
        )
        return identifier

    def _add_table(self, model_identifier: int, table: JsonObject) -> None:
        """Adds a table with its columns, measures, hierarchies and partitions.

        Args:
            model_identifier: The identifier of the model row.
            table: The TMSL table.
        """
        table_name = table["name"]
        table_identifier = self._insert(
            "Table",
            ModelID=model_identifier,
            Name=table_name,
            DataCategory=table.get("dataCategory"),
            Description=table.get("description"),
            IsHidden=int(table.get("isHidden", False)),
            SystemFlags=0,
            ShowAsVariationsOnly=int(table.get("showAsVariationsOnly", False)),
            IsPrivate=int(table.get("isPrivate", False)),
            LineageTag=table["lineageTag"],
        )
        self._table_identifiers[table_name] = table_identifier

        row_number = {"name": ROW_NUMBER_COLUMN_NAME, "type": "rowNumber", "dataType": "int64", "isHidden": True}
        for column in [row_number, *table["columns"]]:
            self._add_column(table_name, column)
        for measure in table.get("measures", []):
            self._insert(
                "Measure",
                TableID=table_identifier,
                Name=measure["name"],
                Description=measure.get("description"),
                DataType=DATA_TYPE_CODES["decimal"],
                Expression=join_lines(measure["expression"]),
                FormatString=measure.get("formatString"),
                IsHidden=0,
                State=1,
                DisplayFolder=measure.get("displayFolder"),
                LineageTag=measure["lineageTag"],
            )
        for hierarchy in table.get("hierarchies", []):
            self._add_hierarchy(table_name, hierarchy)
        for partition in table["partitions"]:
            self._partition_identifiers[table_name] = self._insert(
                "Partition",
                TableID=table_identifier,
                Name=partition["name"],
                QueryDefinition=join_lines(partition["source"]["expression"]),
                State=1,
                Type=PARTITION_KIND_CODES[partition["source"]["type"]],
                Mode=0,
                DataView=3,
            )

    def _add_column(self, table_name: str, column: JsonObject) -> None:
        """Adds a column and stores an inferred name or type as the engine does.

        Args:
            table_name: The table that holds the column.
            column: The TMSL column.
        """
        name = column["name"]
        data_type = DATA_TYPE_CODES[column["dataType"]]
        is_name_inferred = column.get("isNameInferred", False)
        is_type_inferred = column.get("isDataTypeInferred", False)
        self._column_identifiers[table_name, name] = self._insert(
            "Column",
            TableID=self._table_identifiers[table_name],
            ExplicitName=None if is_name_inferred else name,
            InferredName=name if is_name_inferred else None,
            ExplicitDataType=1 if is_type_inferred else data_type,
            InferredDataType=data_type if is_type_inferred else 19,
            DataCategory=column.get("dataCategory"),
            IsHidden=int(column.get("isHidden", False)),
            State=1,
            IsUnique=0,
            IsKey=int(column.get("isKey", False)),
            IsNullable=1,
            SummarizeBy=SUMMARIZE_BY_CODES[column.get("summarizeBy", "default")],
            Type=COLUMN_KIND_CODES[column.get("type", "data")],
            SourceColumn=column.get("sourceColumn"),
            Expression=column.get("expression"),
            FormatString=column.get("formatString"),
            SystemFlags=0,
            EncodingHint=HASH_ENCODING_HINT,
            LineageTag=column.get("lineageTag"),
        )

    def _add_hierarchy(self, table_name: str, hierarchy: JsonObject) -> None:
        """Adds a user hierarchy with its levels.

        Args:
            table_name: The table that holds the hierarchy.
            hierarchy: The TMSL hierarchy.
        """
        hierarchy_identifier = self._insert(
            "Hierarchy",
            TableID=self._table_identifiers[table_name],
            Name=hierarchy["name"],
            IsHidden=0,
            State=1,
            LineageTag=hierarchy["lineageTag"],
        )
        for level in hierarchy["levels"]:
            self._insert(
                "Level",
                HierarchyID=hierarchy_identifier,
                Ordinal=level["ordinal"],
                Name=level["name"],
                ColumnID=self._column_identifiers[table_name, level["column"]],
            )

    def _add_relationship(self, model_identifier: int, relationship: JsonObject) -> None:
        """Adds an active many-to-one relationship that filters one way.

        Args:
            model_identifier: The identifier of the model row.
            relationship: The TMSL relationship.
        """
        from_table = relationship["fromTable"]
        to_table = relationship["toTable"]
        self._insert(
            "Relationship",
            ModelID=model_identifier,
            Name=relationship["name"],
            IsActive=1,
            Type=1,
            CrossFilteringBehavior=1,
            JoinOnDateBehavior=2 if "joinOnDateBehavior" in relationship else 1,
            RelyOnReferentialIntegrity=0,
            FromTableID=self._table_identifiers[from_table],
            FromColumnID=self._column_identifiers[from_table, relationship["fromColumn"]],
            FromCardinality=2,
            ToTableID=self._table_identifiers[to_table],
            ToColumnID=self._column_identifiers[to_table, relationship["toColumn"]],
            ToCardinality=1,
            State=1,
        )

    def _add_role(self, model_identifier: int, role: JsonObject) -> None:
        """Adds a role with its row filters.

        Args:
            model_identifier: The identifier of the model row.
            role: The TMSL role.
        """
        role_identifier = self._insert(
            "Role",
            ModelID=model_identifier,
            Name=role["name"],
            ModelPermission=MODEL_PERMISSION_CODES[role["modelPermission"]],
        )
        for permission in role["tablePermissions"]:
            self._insert(
                "TablePermission",
                RoleID=role_identifier,
                TableID=self._table_identifiers[permission["name"]],
                FilterExpression=permission["filterExpression"],
                State=1,
            )

    def _add_column_storage(self, storage: ColumnStorage, position: int) -> None:
        """Adds the data, dictionary and hierarchy files of one column.

        Args:
            storage: The sizes and counts of the column.
            position: The position of the column in the storage list, which seeds its content.
        """
        table_identifier = self._table_identifiers[storage.table_name]
        column_identifier = self._column_identifiers[storage.table_name, storage.column_name]
        partition_identifier = self._partition_identifiers[storage.table_name]
        column_storage_identifier = self._insert(
            "ColumnStorage",
            ColumnID=column_identifier,
            Name=f"{storage.column_name} ({column_identifier})",
            StoragePosition=position,
            Statistics_DistinctStates=storage.distinct_count if storage.has_statistics else 0,
            Statistics_RowCount=storage.row_count if storage.has_statistics else 0,
        )

        table_folder = f"{storage.table_name} ({table_identifier}).tbl"
        partition_folder = f"{table_folder}/{partition_identifier}.prt"
        object_name = f"{storage.table_name} ({table_identifier}).{storage.column_name} ({column_identifier})"
        data_identifier = self._add_file(partition_folder, f"0.{object_name}.0.idf", storage.data_bytes, position)
        self._insert("ColumnPartitionStorage", ColumnStorageID=column_storage_identifier, StorageFileID=data_identifier)
        self._files[f"{partition_folder}/0.{object_name}.0.idfmeta"] = build_segment_metadata(
            storage.row_count, storage.distinct_count
        )

        if storage.dictionary_bytes:
            dictionary_identifier = self._add_file(
                table_folder, f"0.{object_name}.dictionary", storage.dictionary_bytes, position + 100
            )
            self._insert(
                "DictionaryStorage",
                ColumnStorageID=column_storage_identifier,
                Type=1,
                StorageFileID=dictionary_identifier,
                Size=storage.dictionary_bytes,
            )
        hierarchy_identifier = self._insert("AttributeHierarchy", ColumnID=column_identifier, State=1)
        if storage.dictionary_bytes:
            self._add_hierarchy_file(storage, hierarchy_identifier, table_folder, object_name, position + 200)
        else:
            self._add_hierarchy_table(storage, hierarchy_identifier, object_name, position + 200)

    def _add_hierarchy_file(
        self,
        storage: ColumnStorage,
        hierarchy_identifier: int,
        table_folder: str,
        object_name: str,
        seed: int,
    ) -> None:
        """Stores an attribute hierarchy in an .hidx file.

        Args:
            storage: The sizes and counts of the column.
            hierarchy_identifier: The identifier of the hierarchy row.
            table_folder: The storage folder of the table.
            object_name: The table and column names with their identifiers.
            seed: The seed of the file content.
        """
        file_identifier = self._add_file(table_folder, f"0.{object_name}.hidx", storage.hierarchy_bytes, seed)
        self._insert(
            "AttributeHierarchyStorage",
            AttributeHierarchyID=hierarchy_identifier,
            DistinctDataCount=storage.distinct_count,
            StorageFileID=file_identifier,
        )

    def _add_hierarchy_table(
        self, storage: ColumnStorage, hierarchy_identifier: int, object_name: str, seed: int
    ) -> None:
        """Stores an attribute hierarchy in an internal table, as the engine does for value encoding.

        Args:
            storage: The sizes and counts of the column.
            hierarchy_identifier: The identifier of the hierarchy row.
            object_name: The table and column names with their identifiers.
            seed: The seed of the file content.
        """
        table_name = f"{HIERARCHY_TABLE_PREFIX}{object_name}"
        table_identifier = self._insert("Table", Name=table_name, IsHidden=1, SystemFlags=1)
        column_identifier = self._insert(
            "Column", TableID=table_identifier, ExplicitName="POS_TO_ID", ExplicitDataType=6, Type=1
        )
        storage_identifier = self._insert("ColumnStorage", ColumnID=column_identifier, Name="POS_TO_ID")
        file_identifier = self._add_file(
            f"{table_name} ({table_identifier}).tbl", "0.POS_TO_ID.0.idf", storage.hierarchy_bytes, seed
        )
        self._insert("ColumnPartitionStorage", ColumnStorageID=storage_identifier, StorageFileID=file_identifier)
        self._insert(
            "AttributeHierarchyStorage",
            AttributeHierarchyID=hierarchy_identifier,
            DistinctDataCount=storage.distinct_count,
            SystemTableID=table_identifier,
        )

    def _add_file(self, folder: str, file_name: str, size: int, seed: int) -> int:
        """Adds a file with its storage rows and gives the file identifier.

        Args:
            folder: The folder below the database folder, with forward slashes.
            file_name: The name of the file.
            size: The size of the file in bytes.
            seed: The seed of the file content.
        """
        folder_identifier = self._insert("StorageFolder", Path=folder.replace("/", "\\"))
        self._files[f"{folder}/{file_name}"] = build_payload(size, seed)
        return self._insert("StorageFile", StorageFolderID=folder_identifier, FileName=file_name)


def build_row_columns(row_count: int) -> list[RowColumn]:
    """Builds the columns of the table with rows, which cover every type, long runs and NULLs.

    Args:
        row_count: The rows of the table.
    """
    rows = range(row_count)
    labels = ("Road-150 Red, 62", "", "Caf\N{LATIN SMALL LETTER E WITH ACUTE}", "\N{BICYCLE} bike", "x" * 40)
    return [
        RowColumn("Key", "int64", range(-5, row_count - 5), tuple(rows)),
        RowColumn("Big", "int64", (-(2**62), 0, 2**62), tuple(row // 50 % 3 for row in rows)),
        RowColumn(
            "Amount",
            "decimal",
            (Decimal("-12345.6789"), Decimal("0.0000"), Decimal("0.0001"), Decimal("922337203685477.5807")),
            tuple(None if row % 7 == 3 else row % 4 for row in rows),
        ),
        RowColumn(
            "Sold On",
            "dateTime",
            (datetime(1970, 1, 1), datetime(2024, 2, 29, 18), datetime(1969, 12, 31, 6)),
            tuple(None if row % 5 == 4 else row % 3 for row in rows),
        ),
        RowColumn(
            "Founded",
            "dateTime",
            (datetime(1601, 1, 1), datetime(2020, 5, 17), datetime(9999, 12, 31)),
            tuple(None if row % 11 == 0 else row % 3 for row in rows),
        ),
        RowColumn("Is Open", "boolean", (False, True), tuple(None if row % 6 == 5 else row // 2 % 2 for row in rows)),
        RowColumn("Score", "double", (0.1, -2.5, 1e300), tuple(None if row // 20 % 2 else row % 3 for row in rows)),
        RowColumn("Label", "string", labels, tuple(None if row % 9 == 8 else row * 3 % 5 for row in rows)),
        RowColumn("Blank", "string", (), tuple(None for _ in rows)),
    ]


def build_row_values(row_count: int) -> dict[str, list[Any]]:
    """Lists the values that a reader has to find in each column of the table with rows.

    Args:
        row_count: The rows of the table.
    """
    return {
        column.name: [None if position is None else column.stored_values[position] for position in column.positions]
        for column in build_row_columns(row_count)
    }


def build_rows_model(
    row_count: int,
    segment_rows: int = 5,
    page_bytes: int = 4096,
    inline_idfx: bool = False,
) -> dict[str, bytes]:
    """Builds the files of a data model with a table of rows, a table without rows and a table without columns.

    Args:
        row_count: The rows of the first table.
        segment_rows: The most rows of a segment.
        page_bytes: The page size of the metadata database.
        inline_idfx: Whether partition files embed .idfmeta inline as .idfx containers.
    """
    connection = sqlite3.connect(":memory:")
    connection.execute(f"PRAGMA page_size = {page_bytes}")
    connection.executescript(METADATA_SCHEMA + ROWS_SCHEMA)
    connection.execute("INSERT INTO [Model] (ID, Name, Culture) VALUES (1, 'Model', 'en-US')")
    files: dict[str, bytes] = {}

    for table_identifier, table_name, table_rows in ((2, ROWS_TABLE_NAME, row_count), (3, EMPTY_TABLE_NAME, 0)):
        connection.execute(
            "INSERT INTO [Table] (ID, ModelID, Name, SystemFlags) VALUES (?, 1, ?, 0)", (table_identifier, table_name)
        )
        for partition in range(ROWS_PARTITION_COUNT):
            identifier = table_identifier * 10 + partition
            connection.execute(
                "INSERT INTO [Partition] (ID, TableID, Name, Type, PartitionStorageID) VALUES (?, ?, ?, 4, ?)",
                (identifier, table_identifier, f"Part {partition}", identifier),
            )
            connection.execute(
                "INSERT INTO [PartitionStorage] VALUES (?, ?, ?)",
                (identifier, identifier, ROWS_PARTITION_COUNT - partition),
            )
        for position, column in enumerate(build_row_columns(table_rows)):
            add_row_column(connection, files, table_identifier, position, column, segment_rows, inline_idfx)

    connection.execute(
        "INSERT INTO [Table] (ID, ModelID, Name, SystemFlags) VALUES (4, 1, ?, 0)", (MEASURE_TABLE_NAME,)
    )
    connection.commit()
    metadata = connection.serialize()
    connection.close()
    return {f"{DATABASE_NAME}.db.xml": build_database_xml(COMPATIBILITY_LEVEL), "metadata.sqlitedb": metadata, **files}


def build_interleaved_multitable_files(table_count: int = 6, row_count: int = 32) -> dict[str, bytes]:
    """Builds >40 MiB of ABF files with interleaved early, mid, and late table column offsets.

    Args:
        table_count: Number of data-bearing tables to include.
        row_count: Number of rows per table.
    """
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA page_size = 4096")
    connection.executescript(METADATA_SCHEMA + ROWS_SCHEMA)
    connection.execute("INSERT INTO [Model] (ID, Name, Culture) VALUES (1, 'Model', 'en-US')")

    raw_files: dict[str, bytes] = {}
    early_paths: list[str] = []
    mid_paths: list[str] = []
    late_paths: list[str] = []

    for table_index in range(table_count):
        table_identifier = 10 + table_index
        connection.execute(
            "INSERT INTO [Table] (ID, ModelID, Name, SystemFlags) VALUES (?, 1, ?, 0)",
            (table_identifier, f"Table{table_index}"),
        )
        partition_identifier = table_identifier * 10
        connection.execute(
            "INSERT INTO [Partition] (ID, TableID, Name, Type, PartitionStorageID) VALUES (?, ?, 'P0', 4, ?)",
            (partition_identifier, table_identifier, partition_identifier),
        )
        connection.execute("INSERT INTO [PartitionStorage] VALUES (?, ?, 0)", (partition_identifier, partition_identifier))

        columns = (
            RowColumn(
                "EarlyId",
                "int64",
                range(1000 * table_index, 1000 * table_index + row_count),
                tuple(range(row_count)),
            ),
            RowColumn(
                "MidLabel",
                "string",
                tuple(f"t{table_index}_m{index}" for index in range(8)),
                tuple(index % 8 for index in range(row_count)),
            ),
            RowColumn(
                "LateAmount",
                "double",
                tuple(float(table_index * 100 + index) + 0.25 for index in range(8)),
                tuple(index % 8 for index in range(row_count)),
            ),
        )
        folder = f"T{table_identifier}.tbl"
        for column_index, column in enumerate(columns):
            column_identifier = table_identifier * 1000 + column_index * 10
            connection.execute(
                "INSERT INTO [Column] (ID, TableID, ExplicitName, ExplicitDataType, IsNullable, Type, ColumnStorageID)"
                " VALUES (?, ?, ?, ?, 1, 1, ?)",
                (
                    column_identifier,
                    table_identifier,
                    column.name,
                    DATA_TYPE_CODES[column.data_type],
                    column_identifier,
                ),
            )
            is_value_encoded = isinstance(column.stored_values, range)
            connection.execute(
                "INSERT INTO [ColumnStorage] (ID, ColumnID, StoragePosition, DictionaryStorageID) VALUES (?, ?, ?, ?)",
                (column_identifier, column_identifier, column_index, column_identifier),
            )
            connection.execute("INSERT INTO [StorageFolder] (ID, Path) VALUES (?, ?)", (column_identifier, folder))

            dictionary_path: str | None = None
            if is_value_encoded:
                base_identifier = column.stored_values[0] - NULL_DATA_IDENTIFIER - 1
                connection.execute(
                    "INSERT INTO [DictionaryStorage] (ID, ColumnStorageID, StorageFileID, BaseId, Magnitude)"
                    " VALUES (?, ?, 0, ?, 1.0)",
                    (column_identifier, column_identifier, base_identifier),
                )
            else:
                dictionary_name = f"C{column_index}.dictionary"
                connection.execute(
                    "INSERT INTO [DictionaryStorage] (ID, ColumnStorageID, StorageFileID, BaseId, Magnitude)"
                    " VALUES (?, ?, ?, 0, 0.0)",
                    (column_identifier, column_identifier, column_identifier),
                )
                connection.execute(
                    "INSERT INTO [StorageFile] VALUES (?, ?, ?)",
                    (column_identifier, column_identifier, dictionary_name),
                )
                dictionary_path = f"{folder}/{dictionary_name}"
                raw_files[dictionary_path] = build_dictionary(column)

            data_identifiers = [position + NULL_DATA_IDENTIFIER + 1 for position in column.positions]
            segment_data, segment_metadata = build_row_segment(data_identifiers)
            metadata_bytes = b"<1:CP\0" + struct.pack("<Q", 1) + segment_metadata + b"CP:1>\0"
            data_name = f"C{column_index}.P0.idf"
            data_path = f"{folder}/{data_name}"
            metadata_path = f"{folder}/{data_name}meta"
            raw_files[data_path] = segment_data
            raw_files[metadata_path] = metadata_bytes

            file_identifier = column_identifier + 1
            connection.execute(
                "INSERT INTO [StorageFile] VALUES (?, ?, ?)",
                (file_identifier, column_identifier, data_name),
            )
            connection.execute(
                "INSERT INTO [ColumnPartitionStorage] (ID, ColumnStorageID, PartitionStorageID, StorageFileID)"
                " VALUES (?, ?, ?, ?)",
                (file_identifier, column_identifier, partition_identifier, file_identifier),
            )

            group = early_paths if column_index == 0 else (mid_paths if column_index == 1 else late_paths)
            group.append(data_path)
            group.append(metadata_path)
            if dictionary_path is not None:
                group.append(dictionary_path)

    connection.commit()
    metadata = connection.serialize()
    connection.close()

    mebibyte_pad = bytes((index * 29) & 0xFF for index in range(64)) * (1024 * 1024 // 64)
    ordered: dict[str, bytes] = {
        f"{DATABASE_NAME}.db.xml": build_database_xml(COMPATIBILITY_LEVEL),
        "pad_before_meta.hidx": mebibyte_pad,
        "metadata.sqlitedb": metadata,
    }
    slot = 0
    for path in early_paths:
        ordered[path] = raw_files[path]
        if path.endswith(".idfmeta"):
            ordered[f"pad_early_{slot}.hidx"] = mebibyte_pad
            slot += 1

    ordered["pad_between_early_mid.hidx"] = mebibyte_pad * 2
    for path in mid_paths:
        ordered[path] = raw_files[path]
        if path.endswith(".dictionary"):
            ordered[f"pad_mid_{slot}.hidx"] = mebibyte_pad
            slot += 1

    ordered["pad_middle_gap.hidx"] = mebibyte_pad * 23
    for path in late_paths:
        ordered[path] = raw_files[path]
        if path.endswith(".dictionary"):
            ordered[f"pad_late_{slot}.hidx"] = mebibyte_pad
            slot += 1

    return ordered


def add_row_column(
    connection: sqlite3.Connection,
    files: dict[str, bytes],
    table_identifier: int,
    position: int,
    column: RowColumn,
    segment_rows: int,
    inline_idfx: bool = False,
) -> None:
    """Adds the metadata rows and the storage files of one column.

    Args:
        connection: The metadata database.
        files: The files of the data model, which gain those of the column.
        table_identifier: The identifier of the table row.
        position: The position of the column in its table.
        column: The column to store.
        segment_rows: The most rows of a segment.
        inline_idfx: Whether partition files embed .idfmeta inline as .idfx containers.
    """
    identifier = table_identifier * 1000 + position * 10
    connection.execute(
        "INSERT INTO [Column] (ID, TableID, ExplicitName, ExplicitDataType, IsNullable, Type, ColumnStorageID)"
        " VALUES (?, ?, ?, ?, 1, 1, ?)",
        (identifier, table_identifier, column.name, DATA_TYPE_CODES[column.data_type], identifier),
    )
    row_count = len(column.positions)
    is_stored_by_value = isinstance(column.stored_values, range)
    has_dictionary_row = row_count > 0 and len(column.stored_values) > 0
    connection.execute(
        "INSERT INTO [ColumnStorage] (ID, ColumnID, StoragePosition, DictionaryStorageID) VALUES (?, ?, ?, ?)",
        (identifier, identifier, position, identifier if has_dictionary_row else 0),
    )
    if row_count == 0:
        return

    folder = f"T{table_identifier}.tbl"
    connection.execute("INSERT INTO [StorageFolder] (ID, Path) VALUES (?, ?)", (identifier, folder))
    if has_dictionary_row:
        dictionary_name = f"C{position}.dictionary"
        base_identifier = column.stored_values[0] - NULL_DATA_IDENTIFIER - 1 if is_stored_by_value else 0
        connection.execute(
            "INSERT INTO [DictionaryStorage] (ID, ColumnStorageID, StorageFileID, BaseId, Magnitude)"
            " VALUES (?, ?, ?, ?, ?)",
            (identifier, identifier, 0 if is_stored_by_value else identifier, base_identifier, 1.0),
        )
        if not is_stored_by_value:
            connection.execute("INSERT INTO [StorageFile] VALUES (?, ?, ?)", (identifier, identifier, dictionary_name))
            files[f"{folder}/{dictionary_name}"] = build_dictionary(column)

    data_identifiers = [
        NULL_DATA_IDENTIFIER if stored is None else stored + NULL_DATA_IDENTIFIER + 1 for stored in column.positions
    ]
    partition_rows = -(-row_count // ROWS_PARTITION_COUNT)
    for partition in range(ROWS_PARTITION_COUNT):
        rows = data_identifiers[partition * partition_rows : (partition + 1) * partition_rows]
        segments = [rows[start : start + segment_rows] for start in range(0, len(rows), segment_rows)]
        data_bytes = b"".join(build_row_segment(segment)[0] for segment in segments)
        meta_bytes = b"".join(
            (
                b"<1:CP\0",
                struct.pack("<Q", len(segments)),
                *(build_row_segment(segment)[1] for segment in segments),
                b"CP:1>\0",
            )
        )
        if inline_idfx:
            data_name = f"C{position}.P{partition}.idfx"
            files[f"{folder}/{data_name}"] = data_bytes + meta_bytes + struct.pack("<Q", len(meta_bytes))
        else:
            data_name = f"C{position}.P{partition}.idf"
            files[f"{folder}/{data_name}"] = data_bytes
            files[f"{folder}/{data_name}meta"] = meta_bytes

        file_identifier = identifier + partition + 1
        connection.execute("INSERT INTO [StorageFile] VALUES (?, ?, ?)", (file_identifier, identifier, data_name))
        connection.execute(
            "INSERT INTO [ColumnPartitionStorage] (ID, ColumnStorageID, PartitionStorageID, StorageFileID)"
            " VALUES (?, ?, ?, ?)",
            (
                file_identifier,
                identifier,
                table_identifier * 10 + ROWS_PARTITION_COUNT - 1 - partition,
                file_identifier,
            ),
        )


def build_dictionary(column: RowColumn) -> bytes:
    """Builds the .dictionary file of a column.

    Args:
        column: The column, which is not stored by value.
    """
    count = len(column.stored_values)
    if column.data_type == "string":
        text = "".join(f"{value}\0" for value in column.stored_values).encode("utf-16-le")
        page = struct.pack("<9xQQBIQQQ", 0, count, 0, 0xAABB_CCDD, 0, len(text) // 2, len(text)) + text
        head = struct.pack("<I24xQ9xQ", 2, count, 1)
        return head + page + struct.pack("<IQI", 0xABCD_ABCD, count, 8) + bytes(count * 8)
    if column.data_type == "dateTime":
        days = [(value - FIRST_COLUMN_DATE) / timedelta(days=1) for value in column.stored_values]
        return struct.pack(f"<I24xQI{count}d", 1, count, 8, *days)
    if column.data_type == "double":
        return struct.pack(f"<I24xQI{count}d", 1, count, 8, *column.stored_values)

    scale = CURRENCY_UNITS if column.data_type == "decimal" else 1
    return struct.pack(f"<I24xQI{count}q", 0, count, 8, *(int(value * scale) for value in column.stored_values))


def build_row_segment(data_identifiers: list[int]) -> tuple[bytes, bytes]:
    """Encodes one segment with runs of equal data IDs and packed bits, and describes it.

    Args:
        data_identifiers: The data ID of each row.
    """
    value_identifiers = [value for value in data_identifiers if value != NULL_DATA_IDENTIFIER] or [NULL_DATA_IDENTIFIER]
    has_nulls = NULL_DATA_IDENTIFIER in data_identifiers
    base_identifier = NULL_DATA_IDENTIFIER if has_nulls else min(value_identifiers)
    bit_count = max((max(value_identifiers) - base_identifier).bit_length(), 1)
    bit_width = next(width for width in PACKED_BIT_WIDTHS if width >= bit_count)

    runs: list[tuple[int, int]] = []
    packed: list[int] = []
    for value, equal_values in itertools.groupby(data_identifiers):
        count = len(list(equal_values))
        if count >= SHORTEST_RUN:
            runs.append((value, count))
            continue
        is_open_run = bool(runs) and runs[-1][0] + len(packed) - runs[-1][1] == MAXIMUM_DATA_IDENTIFIER
        if is_open_run:
            runs[-1] = (runs[-1][0], runs[-1][1] + count)
        else:
            runs.append((MAXIMUM_DATA_IDENTIFIER - len(packed), count))
        packed.extend([value - base_identifier] * count)

    values_per_word = 64 // bit_width
    words = [
        sum(value << (slot * bit_width) for slot, value in enumerate(packed[start : start + values_per_word]))
        for start in range(0, len(packed), values_per_word)
    ] or [0]
    data = struct.pack("<Q", len(runs)) + b"".join(struct.pack("<II", *run) for run in runs)
    data += struct.pack(f"<Q{len(words)}Q", len(words), *words)

    description = b"".join(
        (
            b"<1:CS\0",
            struct.pack("<QQII29x", len(data_identifiers), 1, HYBRID_RUN_CLASS, PACKED_CLASS_BASE + bit_width),
            b"<1:SS\0",
            struct.pack("<QII20xB16x", 1, min(value_identifiers), max(value_identifiers), has_nulls),
            b"SS:1>\0\1<1:CS\0",
            struct.pack("<Q9x", len(packed)),
            b"CS:1>\0CS:1>\0",
        )
    )
    return data, description


def build_payload(size: int, seed: int) -> bytes:
    """Builds repeating random bytes that XPress9 can compress.

    Args:
        size: The number of bytes.
        seed: The seed of the random block.
    """
    block = random.Random(seed).randbytes(4096)
    return (block * (size // len(block) + 1))[:size]


def build_segment_metadata(row_count: int, distinct_count: int) -> bytes:
    """Builds an .idfmeta file with one segment.

    Args:
        row_count: The rows of the segment.
        distinct_count: The distinct values of the segment.
    """
    first_data_identifier = 3
    last_data_identifier = first_data_identifier + distinct_count - 1
    identifiers = struct.pack("<QII", distinct_count, first_data_identifier, last_data_identifier)
    run_lengths = struct.pack("<IqQBQQ", first_data_identifier, -1, row_count, 0, 1, 0)
    return b"".join(
        (
            b"<1:CP\0",
            struct.pack("<Q", 1),
            b"<1:CS\0",
            struct.pack("<QQIII", row_count, 1, 0xABA36, 10, 0),
            b"<1:SS\0",
            identifiers,
            run_lengths,
            b"SS:1>\0",
            b"\0",
            b"CS:1>\0",
            b"CP:1>\0",
        )
    )


def build_metadata_database(tables: dict[str, list[JsonObject]]) -> bytes:
    """Builds a metadata.sqlitedb with one table for each entry.

    Args:
        tables: The rows of each metadata table, where every row of a table has the same columns.
    """
    connection = sqlite3.connect(":memory:")
    for table_name, rows in tables.items():
        column_names = ", ".join(f"[{name}]" for name in rows[0])
        placeholders = ", ".join("?" for _ in rows[0])
        connection.execute(f"CREATE TABLE [{table_name}] ({column_names})")
        connection.executemany(
            f"INSERT INTO [{table_name}] VALUES ({placeholders})", [tuple(row.values()) for row in rows]
        )
    connection.commit()
    content = connection.serialize()
    connection.close()
    return content


def build_database_xml(compatibility_level: int) -> bytes:
    """Builds the database definition file of a backup.

    Args:
        compatibility_level: The compatibility level of the model.
    """
    document = (
        '<Load xmlns="http://schemas.microsoft.com/analysisservices/2003/engine" '
        'xmlns:ddl200="http://schemas.microsoft.com/analysisservices/2010/engine/200">'
        f"<ObjectDefinition><Database><ID>{DATABASE_NAME}</ID><Name>{DATABASE_NAME}</Name>"
        f"<ddl200:CompatibilityLevel>{compatibility_level}</ddl200:CompatibilityLevel>"
        "</Database></ObjectDefinition></Load>"
    )
    return document.encode("utf-8")


def build_abf(files: dict[str, bytes]) -> bytes:
    """Builds an uncompressed Analysis Services backup.

    Args:
        files: The content of each file by its path below the database folder.
    """
    return b"".join(build_spread_abf(files, 0))


def build_spread_abf(files: dict[str, bytes], gap_bytes: int) -> tuple[bytes, bytes]:
    """Builds the header page and the rest of a backup with unused space between them.

    Args:
        files: The content of each file by its path below the database folder.
        gap_bytes: The size of the unused space, which the caller adds.
    """
    database_folder = f"{ABF_SERVER_ROOT}\\{DATABASE_NAME}.0.db"
    image = bytearray(ABF_PAGE_BYTES)
    directory_entries = []
    log_entries = []
    for position, (path, content) in enumerate(files.items()):
        storage_path = f"{position:08X}"
        directory_entries.append(build_directory_entry(storage_path, len(image) + gap_bytes, len(content)))
        backup_path = f"{database_folder}/{path}".replace("/", "\\")
        log_entries.append(
            f"<BackupFile><Path>{escape(backup_path)}</Path><StoragePath>{storage_path}</StoragePath>"
            f"<LastWriteTime>134000000000000000</LastWriteTime><Size>{len(content)}</Size></BackupFile>"
        )
        image += content

    log_document = (
        f"<BackupLog><BackupRestoreSyncVersion>140</BackupRestoreSyncVersion><ServerRoot>{ABF_SERVER_ROOT}</ServerRoot>"
        f"<ObjectName>{DATABASE_NAME}</ObjectName><ObjectId>{DATABASE_NAME}</ObjectId><Write>ReadWrite</Write>"
        f"<FileGroups><FileGroup><Class>100002</Class><ID>{DATABASE_NAME}</ID><Name>{DATABASE_NAME}</Name>"
        f"<ObjectVersion>1</ObjectVersion><PersistLocation>0</PersistLocation>"
        f"<PersistLocationPath>{database_folder}</PersistLocationPath><StorageLocationPath></StorageLocationPath>"
        f"<FileList>{''.join(log_entries)}</FileList></FileGroup></FileGroups></BackupLog>"
    )
    log_bytes = codecs.BOM_UTF16_LE + log_document.encode("utf-16-le")
    directory_entries.append(build_directory_entry("LOG", len(image) + gap_bytes, len(log_bytes)))
    image += log_bytes

    directory = f"<VirtualDirectory>{''.join(directory_entries)}</VirtualDirectory>".encode("utf-16-le")
    header = (
        "<BackupLog><BackupRestoreSyncVersion>140</BackupRestoreSyncVersion><Fault>false</Fault>"
        "<faultcode>0</faultcode><ErrorCode>false</ErrorCode><EncryptionFlag>false</EncryptionFlag>"
        "<EncryptionKey>0</EncryptionKey><ApplyCompression>false</ApplyCompression>"
        f"<m_cbOffsetHeader>{len(image) + gap_bytes}</m_cbOffsetHeader><DataSize>{len(directory)}</DataSize>"
        f"<Files>{len(directory_entries)}</Files><ObjectID>{DATABASE_NAME}</ObjectID>"
        f"<m_cbOffsetData>{ABF_PAGE_BYTES}</m_cbOffsetData></BackupLog>"
    )
    header_page = codecs.BOM_UTF16_LE + f"{ABF_SIGNATURE}{header}".encode("utf-16-le")
    image[: len(header_page)] = header_page
    return bytes(image[:ABF_PAGE_BYTES]), bytes(image[ABF_PAGE_BYTES:]) + directory


def build_directory_entry(storage_path: str, offset: int, size: int) -> str:
    """Builds one entry of the virtual directory of a backup.

    Args:
        storage_path: The name the backup log uses for the stored range.
        offset: The first byte of the range.
        size: The size of the range.
    """
    return (
        f"<BackupFile><Path>{storage_path}</Path><Size>{size}</Size><m_cbOffsetHeader>{offset}</m_cbOffsetHeader>"
        "<Delete>false</Delete><CreatedTimestamp>134000000000000000</CreatedTimestamp>"
        "<Access>134000000000000000</Access><LastWriteTime>134000000000000000</LastWriteTime></BackupFile>"
    )


def compress_abf(image: bytes, is_multithreaded: bool = False) -> bytes:
    """Compresses a backup with the Microsoft encoder of the xpress9 package.

    Args:
        image: The uncompressed backup.
        is_multithreaded: Whether every chunk belongs to a thread of its own.
    """
    from xpress9 import Xpress9

    chunks = [image[start : start + XPRESS9_CHUNK_BYTES] for start in range(0, len(image), XPRESS9_CHUNK_BYTES)]
    if is_multithreaded:
        thread_layout = struct.pack("<5Q", 1, 1, 1, len(chunks) - 1, XPRESS9_CHUNK_BYTES)
        encoded_chunks = [encode_chunk(Xpress9().compress, chunk) for chunk in chunks]
        return b"".join((XPRESS9_MULTITHREADED_BANNER.encode("utf-16-le"), thread_layout, *encoded_chunks))

    encoder = Xpress9()
    encoded_chunks = [encode_chunk(encoder.compress, chunk) for chunk in chunks]
    return b"".join((XPRESS9_BANNER.encode("utf-16-le"), *encoded_chunks))


def encode_chunk(compress: Callable[[bytes, int], bytes], chunk: bytes) -> bytes:
    """Compresses one chunk and puts its original and encoded sizes in front.

    Args:
        compress: The encoder call, which takes the data and the largest output size.
        chunk: The bytes to compress.
    """
    encoded = compress(chunk, len(chunk) * 2 + 4096)
    return struct.pack("<II", len(chunk), len(encoded)) + encoded


def build_pbip_files(has_broken_visual: bool = True) -> dict[str, bytes]:
    """Builds the files of a Power BI project by relative path.

    Args:
        has_broken_visual: Whether the card reads a measure that the model does not hold.
    """
    documents = {
        "Sales.pbip": {"version": "1.0", "artifacts": [{"report": {"path": "Sales.Report"}}], "settings": {}},
        "Sales.SemanticModel/.platform": build_platform("SemanticModel"),
        "Sales.SemanticModel/definition.pbism": {"version": "4.2", "settings": {}},
        "Sales.Report/.platform": build_platform("Report"),
        "Sales.Report/definition.pbir": {
            "version": "4.0",
            "datasetReference": {"byPath": {"path": "../Sales.SemanticModel"}},
        },
        "Sales.Report/definition/version.json": {"version": "2.0.0"},
        "Sales.Report/definition/report.json": {
            "themeCollection": {"baseTheme": {"name": "CY24SU10", "type": "SharedResources"}},
            "settings": {"useStylableVisualContainerHeader": True},
        },
        "Sales.Report/definition/pages/pages.json": {"pageOrder": ["Page1"], "activePageName": "Page1"},
        "Sales.Report/definition/pages/Page1/page.json": {
            "name": "Page1",
            "displayName": "Overview",
            "displayOption": "FitToPage",
            "height": 720,
            "width": 1280,
        },
        "Sales.Report/definition/pages/Page1/visuals/v1/visual.json": build_chart_visual(),
        "Sales.Report/definition/pages/Page1/visuals/v2/visual.json": build_card_visual(has_broken_visual),
    }
    files = {
        path: json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8") for path, document in documents.items()
    }
    for path, text in build_tmdl_texts().items():
        files[f"Sales.SemanticModel/{path}"] = text.replace("\n", "\r\n").encode("utf-8")
    return files


def write_files(directory: Path, files: dict[str, bytes]) -> None:
    """Writes files below a folder.

    Args:
        directory: The folder to write to.
        files: The content of each file by relative path.
    """
    for relative_path, content in files.items():
        file_path = directory / relative_path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(content)


def build_platform(item_type: str) -> JsonObject:
    """Builds the .platform document of a project folder.

    Args:
        item_type: The Fabric item type, Report, SemanticModel or Dataflow.
    """
    return {
        "metadata": {"type": item_type, "displayName": "Sales"},
        "config": {"version": "2.0", "logicalId": "00000000-0000-0000-0000-000000000000"},
    }


def build_dataflow_section(has_staging_header: bool = False) -> str:
    """Builds the Power Query M section document of a Power BI or Fabric Dataflow.

    Args:
        has_staging_header: Whether to prepend the Fabric Dataflow Gen2 StagingDefinition header.
    """
    header = '[StagingDefinition = [Kind = "FastCopy"]]\n' if has_staging_header else ""
    return (
        f"{header}section Section1;\n"
        f"shared SourceFolder = {SOURCE_FOLDER_QUERY};\n"
        '[Description = "Staging orders before aggregation"]\n'
        'shared #"Staging Orders" = let\n'
        "    Source = #table({\"Order Key\", \"Net Amount\"}, {{1, 42.5}})\n"
        "in\n"
        "    Source;\n"
        f"shared Sales = {SALES_QUERY};\n"
    )


def build_dataflow_model_json() -> bytes:
    """Builds a UTF-8 Gen1 Power BI Dataflow model.json document with LocalEntity and ReferenceEntity tables."""
    definition = {
        "name": DATABASE_NAME,
        "description": "Curated retail dataflow",
        "version": "1.0",
        "culture": "en-US",
        "pbi:mashup": {
            "fastCombine": False,
            "allowNativeQueries": True,
            "queriesMetadata": {
                "SourceFolder": {
                    "queryId": "10000000-0000-0000-0000-000000000001",
                    "queryName": "SourceFolder",
                    "loadEnabled": False,
                },
                "Staging Orders": {
                    "queryId": "10000000-0000-0000-0000-000000000002",
                    "queryName": "Staging Orders",
                    "loadEnabled": False,
                    "queryGroupId": "00000000-1111-2222-3333-444444444444",
                },
                "Sales": {
                    "queryId": "10000000-0000-0000-0000-000000000003",
                    "queryName": "Sales",
                    "loadEnabled": True,
                    "queryGroupId": "11111111-2222-3333-4444-555555555555",
                    "resultTypeName": "Table",
                },
            },
            "queryGroups": [
                {
                    "id": "00000000-1111-2222-3333-444444444444",
                    "name": "Transform",
                    "parentId": None,
                },
                {
                    "id": "11111111-2222-3333-4444-555555555555",
                    "name": "Facts",
                    "parentId": "00000000-1111-2222-3333-444444444444",
                },
            ],
            "document": build_dataflow_section(),
        },
        "entities": [
            {
                "$type": "LocalEntity",
                "name": "Sales",
                "description": "Completed orders",
                "attributes": [
                    {"name": "Order Key", "dataType": "int64", "description": "Surrogate key"},
                    {"name": "Order Date", "dataType": "dateTimeOffset"},
                    {"name": "Region Key", "dataType": "int64"},
                    {"name": "Net Amount", "dataType": "decimal"},
                    {"name": "Order Comment", "dataType": "string"},
                ],
                "partitions": [
                    {
                        "name": "Part001",
                        "location": "https://storage.example.com/powerbi/Sales/Part001.csv",
                    }
                ],
            },
            {
                "$type": "ReferenceEntity",
                "name": "Region",
                "description": "Linked region dimension",
                "source": "Region",
                "modelId": "99999999-aaaa-bbbb-cccc-dddddddddddd",
                "attributes": [
                    {"name": "Region Key", "dataType": "int64"},
                    {"name": "Region Name", "dataType": "string"},
                    {"name": "Country", "dataType": "string"},
                ],
            },
        ],
        "relationships": [
            {
                "$type": "SingleKeyRelationship",
                "name": "Sales_Region",
                "fromAttribute": {"entityName": "Sales", "attributeName": "Region Key"},
                "toAttribute": {"entityName": "Region", "attributeName": "Region Key"},
            }
        ],
    }
    return encode_json(definition).encode("utf-8")


def build_dataflow_gen2_files() -> dict[str, bytes]:
    """Builds the Git folder files of a Fabric Dataflow Gen2 item."""
    query_metadata = {
        "formatVersion": "202502",
        "name": DATABASE_NAME,
        "fastCombine": True,
        "allowNativeQueries": False,
        "queriesMetadata": {
            "SourceFolder": {"queryName": "SourceFolder", "loadEnabled": False},
            "Staging Orders": {"queryName": "Staging Orders", "loadEnabled": False, "queryGroupId": "group-curated"},
            "Sales": {"queryName": "Sales", "loadEnabled": True, "queryGroupId": "group-curated"},
        },
        "queryGroups": [{"id": "group-curated", "name": "Curated"}],
    }
    return {
        ".platform": encode_json(build_platform("Dataflow")).encode("utf-8"),
        "mashup.pq": build_dataflow_section(has_staging_header=True).encode("utf-8"),
        "queryMetadata.json": encode_json(query_metadata).encode("utf-8"),
    }


def build_chart_visual() -> JsonObject:
    """Builds the PBIR document of the column chart."""
    region_name = build_field("Column", {"Entity": "Region"}, "Region Name")
    total_sales = build_field("Measure", {"Entity": "Sales"}, "Total Sales")
    category = {"projections": [{"field": region_name, "queryRef": "Region.Region Name", "active": True}]}
    values = {"projections": [{"field": total_sales, "queryRef": "Sales.Total Sales"}]}
    return {
        "name": "v1",
        "position": {"x": 20, "y": 40, "z": 0, "width": 600, "height": 320.5, "tabOrder": 0},
        "visual": {
            "visualType": "clusteredColumnChart",
            "query": {
                "queryState": {"Category": category, "Y": values},
                "sortDefinition": {"sort": [{"field": total_sales, "direction": "Descending"}]},
            },
            "visualContainerObjects": build_title_objects("Sales by region"),
        },
    }


def build_card_visual(has_broken_visual: bool) -> JsonObject:
    """Builds the PBIR document of the card.

    Args:
        has_broken_visual: Whether the card reads a measure that the model does not hold.
    """
    measure_name = select_card_measure(has_broken_visual)
    field = build_field("Measure", {"Entity": "Sales"}, measure_name)
    values = {"projections": [{"field": field, "queryRef": f"Sales.{measure_name}"}]}
    return {
        "name": "v2",
        "position": {"x": 640, "y": 40, "z": 1, "width": 200, "height": 120, "tabOrder": 1},
        "visual": {"visualType": "card", "query": {"queryState": {"Values": values}}},
    }


def build_tmdl_texts() -> dict[str, str]:
    """Writes the shared model as TMDL text in the layout of Power BI Desktop."""
    return {
        "definition/database.tmdl": f"database\n\tcompatibilityLevel: {COMPATIBILITY_LEVEL}\n\n",
        "definition/model.tmdl": (
            "model Model\n"
            "\tculture: en-US\n"
            "\tdefaultPowerBIDataSourceVersion: powerBI_V3\n"
            "\tsourceQueryCulture: en-US\n"
            "\tdataAccessOptions\n"
            "\t\tlegacyRedirects\n"
            "\t\treturnErrorValuesAsNull\n"
            "\n"
            'annotation PBI_QueryOrder = ["SourceFolder","Sales","Region"]\n'
            "\n"
            "ref table Sales\n"
            "ref table Region\n"
            f"ref table {DATE_TABLE_NAME}\n"
            "\n"
            "ref cultureInfo en-US\n"
            "\n"
        ),
        "definition/cultures/en-US.tmdl": "cultureInfo en-US\n\n",
        "definition/expressions.tmdl": (
            f"expression SourceFolder = {SOURCE_FOLDER_QUERY}\n"
            "\tlineageTag: expression-source-folder\n"
            "\n"
            "\tannotation PBI_ResultType = Text\n"
            "\n"
        ),
        "definition/relationships.tmdl": (
            "relationship relationship-region\n"
            "\tfromColumn: Sales.'Region Key'\n"
            "\ttoColumn: Region.'Region Key'\n"
            "\n"
            "relationship relationship-date\n"
            "\tjoinOnDateBehavior: datePartOnly\n"
            "\tfromColumn: Sales.'Order Date'\n"
            f"\ttoColumn: {DATE_TABLE_NAME}.Date\n"
            "\n"
        ),
        "definition/roles/Core Europe.tmdl": (
            f"role 'Core Europe'\n\tmodelPermission: read\n\n\ttablePermission Region = {REGION_FILTER_EXPRESSION}\n\n"
        ),
        "definition/tables/Sales.tmdl": build_sales_tmdl(),
        "definition/tables/Region.tmdl": build_region_tmdl(),
        f"definition/tables/{DATE_TABLE_NAME}.tmdl": build_date_table_tmdl(),
    }


def build_column_tmdl(name: str, data_type: str, summarize_by: str, format_string: str, extra: str = "") -> str:
    """Writes one column that a query loads as TMDL text.

    Args:
        name: The column name, which is also its source column.
        data_type: The TMDL data type.
        summarize_by: The default aggregation.
        format_string: The format string, or an empty string to leave it out.
        extra: Further property lines.
    """
    quoted_name = f"'{name}'" if " " in name else name
    format_line = f"\t\tformatString: {format_string}\n" if format_string else ""
    return (
        f"\tcolumn {quoted_name}\n"
        f"\t\tdataType: {data_type}\n"
        f"{extra}{format_line}"
        f"\t\tlineageTag: {build_column_tag(name)}\n"
        f"\t\tsummarizeBy: {summarize_by}\n"
        f"\t\tsourceColumn: {name}\n"
        "\n"
        "\t\tannotation SummarizationSetBy = Automatic\n"
        "\n"
    )


def build_sales_tmdl() -> str:
    """Writes the Sales table as TMDL text."""
    margin_share_lines = textwrap.indent(MARGIN_SHARE_EXPRESSION, "\t\t\t")
    query_lines = textwrap.indent(SALES_QUERY, "\t\t\t\t")
    columns = "".join(
        (
            build_column_tmdl("Order Key", "int64", "none", "0"),
            build_column_tmdl("Order Date", "dateTime", "none", "General Date"),
            build_column_tmdl("Region Key", "int64", "none", "0"),
            build_column_tmdl("Net Amount", "decimal", "sum", "#,0.00"),
            build_column_tmdl("Order Comment", "string", "none", ""),
        )
    )
    return (
        "table Sales\n"
        "\tlineageTag: table-sales\n"
        "\n"
        "\tmeasure 'Total Sales' = SUM ( Sales[Net Amount] )\n"
        "\t\tformatString: #,0.00\n"
        "\t\tdisplayFolder: Revenue\n"
        "\t\tlineageTag: measure-total-sales\n"
        "\n"
        "\t/// Margin as a share of sales\n"
        "\tmeasure 'Margin %' =\n"
        f"{margin_share_lines}\n"
        "\t\tformatString: 0.0%\n"
        "\t\tlineageTag: measure-margin-share\n"
        "\n"
        "\tmeasure 'Order Count' = DISTINCTCOUNT ( Sales[Order Key] )\n"
        "\t\tformatString: #,0\n"
        "\t\tlineageTag: measure-order-count\n"
        "\n"
        f"{columns}"
        "\tcolumn Margin = [Net Amount] * 0.35\n"
        "\t\tdataType: decimal\n"
        "\t\tlineageTag: column-margin\n"
        "\t\tsummarizeBy: sum\n"
        "\t\tisDataTypeInferred\n"
        "\n"
        "\tpartition Sales = m\n"
        "\t\tmode: import\n"
        "\t\tsource =\n"
        f"{query_lines}\n"
        "\n"
        "\tannotation PBI_NavigationStepName = Navigation\n"
        "\n"
    )


def build_region_tmdl() -> str:
    """Writes the Region table as TMDL text."""
    query_lines = textwrap.indent(REGION_QUERY, "\t\t\t\t")
    columns = "".join(
        (
            build_column_tmdl("Region Key", "int64", "none", "0", extra="\t\tisKey\n"),
            build_column_tmdl("Region Name", "string", "none", ""),
            build_column_tmdl("Country", "string", "none", "", extra="\t\tdataCategory: Country\n"),
        )
    )
    return (
        "/// Sales regions\n"
        "table Region\n"
        "\tlineageTag: table-region\n"
        "\n"
        f"{columns}"
        "\thierarchy Geography\n"
        "\t\tlineageTag: hierarchy-geography\n"
        "\n"
        "\t\tlevel Country\n"
        "\t\t\tcolumn: Country\n"
        "\n"
        "\t\tlevel Region\n"
        "\t\t\tcolumn: 'Region Name'\n"
        "\n"
        "\tpartition Region = m\n"
        "\t\tmode: import\n"
        "\t\tsource =\n"
        f"{query_lines}\n"
        "\n"
    )


def build_date_table_tmdl() -> str:
    """Writes the hidden date table as TMDL text."""
    return (
        f"table {DATE_TABLE_NAME}\n"
        "\tisHidden\n"
        "\tshowAsVariationsOnly\n"
        "\tlineageTag: table-local-date\n"
        "\n"
        "\tcolumn Date\n"
        "\t\tdataType: dateTime\n"
        "\t\tisHidden\n"
        "\t\tformatString: General Date\n"
        "\t\tlineageTag: column-local-date\n"
        "\t\tsummarizeBy: none\n"
        "\t\tisNameInferred\n"
        "\t\tsourceColumn: [Date]\n"
        "\n"
        "\tcolumn Year = YEAR([Date])\n"
        "\t\tdataType: int64\n"
        "\t\tisHidden\n"
        "\t\tformatString: 0\n"
        "\t\tlineageTag: column-local-year\n"
        "\t\tsummarizeBy: none\n"
        "\n"
        "\thierarchy 'Date Hierarchy'\n"
        "\t\tlineageTag: hierarchy-local-date\n"
        "\n"
        "\t\tlevel Year\n"
        "\t\t\tcolumn: Year\n"
        "\n"
        f"\tpartition {DATE_TABLE_NAME} = calculated\n"
        "\t\tmode: import\n"
        f"\t\tsource = {DATE_TABLE_EXPRESSION}\n"
        "\n"
        "\tannotation __PBI_LocalDateTable = true\n"
        "\n"
    )
