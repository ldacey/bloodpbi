"""Checks that the fixtures are well formed before they judge anything."""

from __future__ import annotations

import io
import json
import sqlite3
import struct
import zipfile
from xml.etree import ElementTree

import fixture_builders
import pytest

REQUIRED_METADATA_TABLES = {
    "Model",
    "Table",
    "Column",
    "Measure",
    "Partition",
    "Relationship",
    "Role",
    "TablePermission",
    "Hierarchy",
    "Level",
    "ColumnStorage",
    "DictionaryStorage",
    "AttributeHierarchy",
    "AttributeHierarchyStorage",
    "StorageFolder",
    "StorageFile",
}


def read_parts(archive_bytes: bytes) -> dict[str, bytes]:
    """Reads every part of a ZIP archive and checks its checksums.

    Args:
        archive_bytes: The archive.
    """
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def read_blocks(stream: bytes) -> list[bytes]:
    """Splits blocks that each follow their own 32-bit length.

    Args:
        stream: The blocks, which have to fill the stream.
    """
    blocks = []
    position = 0
    while position < len(stream):
        size = struct.unpack_from("<I", stream, position)[0]
        position += 4
        assert position + size <= len(stream)
        blocks.append(stream[position : position + size])
        position += size
    return blocks


def build_data_model_files() -> dict[str, bytes]:
    """Builds the files of the shared data model."""
    return fixture_builders.DataModelBuilder(fixture_builders.build_database_definition()).build_files()


def test_template_holds_utf16_documents() -> None:
    """The template stores its schema and its double-encoded layout as UTF-16LE."""
    parts = read_parts(fixture_builders.build_pbit())
    layout = json.loads(parts["Report/Layout"].decode("utf-16-le"))
    visual = json.loads(layout["sections"][0]["visualContainers"][1]["config"])

    assert json.loads(parts["DataModelSchema"].decode("utf-16-le")) == fixture_builders.build_database_definition()
    assert isinstance(layout["config"], str)
    assert visual["singleVisual"]["projections"]["Values"] == [{"queryRef": "Sales.Deleted Measure"}]


def test_healthy_template_reads_a_real_measure() -> None:
    """The template without a broken visual names only measures that the model holds."""
    layout = fixture_builders.build_layout(has_broken_visual=False)
    measures = {measure["name"] for measure in fixture_builders.build_sales_table()["measures"]}

    assert fixture_builders.BROKEN_MEASURE_NAME not in json.dumps(layout)
    assert fixture_builders.HEALTHY_CARD_MEASURE_NAME in measures


def test_dataflow_fixtures_hold_cdm_entities_and_gen2_metadata() -> None:
    """The dataflow fixtures carry CDM LocalEntity and ReferenceEntity schemas and Gen2 Git files."""
    model_json = json.loads(fixture_builders.build_dataflow_model_json().decode("utf-8"))
    gen2_files = fixture_builders.build_dataflow_gen2_files()
    gen2_metadata = json.loads(gen2_files["queryMetadata.json"].decode("utf-8"))

    assert [entity["$type"] for entity in model_json["entities"]] == ["LocalEntity", "ReferenceEntity"]
    assert model_json["relationships"][0]["$type"] == "SingleKeyRelationship"
    assert "section Section1;" in model_json["pbi:mashup"]["document"]
    assert gen2_files["mashup.pq"].startswith(b'[StagingDefinition = [Kind = "FastCopy"]]')
    assert gen2_metadata["formatVersion"] == "202502"


def test_mashup_blocks_fill_the_stream() -> None:
    """The DataMashup stream holds an inner archive and two XML documents."""
    stream = fixture_builders.build_data_mashup()
    package_parts, permissions, metadata, permission_bindings = read_blocks(stream[4:])
    metadata_xml, metadata_content = read_blocks(metadata[4:])
    section = read_parts(package_parts)["Formulas/Section1.m"].decode("utf-8")
    item_paths = [element.text for element in ElementTree.fromstring(metadata_xml).iter("ItemPath")]

    assert struct.unpack_from("<I", stream)[0] == 0
    assert section.startswith("section Section1;\r\n")
    assert section.count("shared ") == 3
    assert ElementTree.fromstring(permissions).findtext("FirewallEnabled") == "true"
    assert "Section1/Staging%20Orders" in item_paths
    assert "[Content_Types].xml" in read_parts(metadata_content)
    assert len(permission_bindings) == 32


def test_metadata_database_is_sound() -> None:
    """The metadata file is a SQLite database with rows in every required table."""
    metadata = build_data_model_files()["metadata.sqlitedb"]
    connection = sqlite3.connect(":memory:")
    connection.deserialize(metadata)
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    table_names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    row_counts = {
        table_name: connection.execute(f"SELECT count(*) FROM [{table_name}]").fetchone()[0]
        for table_name in REQUIRED_METADATA_TABLES
    }
    connection.close()

    assert metadata.startswith(b"SQLite format 3\0")
    assert integrity == "ok"
    assert table_names >= REQUIRED_METADATA_TABLES
    assert min(row_counts.values()) > 0


def test_storage_files_have_their_planned_sizes() -> None:
    """The data model holds each planned byte once, and the unused column takes 5 MB."""
    files = build_data_model_files()
    storage_suffixes = (".idf", ".dictionary", ".hidx")
    unused_column = fixture_builders.UNUSED_COLUMN_STORAGE
    planned_bytes = sum(
        entry.data_bytes + entry.dictionary_bytes + entry.hierarchy_bytes for entry in fixture_builders.COLUMN_STORAGES
    )

    assert sum(len(content) for path, content in files.items() if path.endswith(storage_suffixes)) == planned_bytes
    assert unused_column.data_bytes + unused_column.dictionary_bytes + unused_column.hierarchy_bytes == 5 * 1024 * 1024
    assert sum(path.endswith(".idfmeta") for path in files) == len(fixture_builders.COLUMN_STORAGES)


def test_backup_directory_points_at_every_file() -> None:
    """The backup log and the virtual directory locate the bytes of each file."""
    files = build_data_model_files()
    image = fixture_builders.build_abf(files)
    header_text = image[72 : fixture_builders.ABF_PAGE_BYTES].decode("utf-16-le").rstrip("\0")
    header = ElementTree.fromstring(header_text)
    directory_offset = int(header.findtext("m_cbOffsetHeader"))
    directory = ElementTree.fromstring(image[directory_offset:].decode("utf-16-le"))
    ranges = {
        entry.findtext("Path"): (int(entry.findtext("m_cbOffsetHeader")), int(entry.findtext("Size")))
        for entry in directory
    }
    log_offset, log_size = ranges["LOG"]
    log = ElementTree.fromstring(image[log_offset : log_offset + log_size].decode("utf-16"))

    stored_files = {}
    for entry in log.iter("BackupFile"):
        offset, size = ranges[entry.findtext("StoragePath")]
        path = entry.findtext("Path").split(".0.db\\", 1)[1].replace("\\", "/")
        stored_files[path] = image[offset : offset + size]

    assert int(header.findtext("DataSize")) == len(image) - directory_offset
    assert int(header.findtext("Files")) == len(ranges)
    assert stored_files == files


def test_compressed_backup_restores() -> None:
    """The XPress9 chunks decompress to the original backup."""
    xpress9 = pytest.importorskip("xpress9")
    image = fixture_builders.build_abf(build_data_model_files())
    stream = fixture_builders.compress_abf(image)
    decoder = xpress9.Xpress9()

    restored = bytearray()
    position = len(fixture_builders.XPRESS9_BANNER) * 2
    while position < len(stream):
        original_size, encoded_size = struct.unpack_from("<II", stream, position)
        position += 8
        restored += decoder.decompress(stream[position : position + encoded_size], original_size)
        position += encoded_size

    assert len(stream) < len(image)
    assert restored == image


def test_project_follows_the_pbip_layout() -> None:
    """The project holds TMDL and PBIR parts with valid JSON and tab-indented text."""
    files = fixture_builders.build_pbip_files()
    table_text = files["Sales.SemanticModel/definition/tables/Sales.tmdl"].decode("utf-8")

    assert {
        "Sales.pbip",
        "Sales.SemanticModel/definition/model.tmdl",
        "Sales.Report/definition/report.json",
        "Sales.Report/definition/pages/Page1/visuals/v1/visual.json",
    } <= set(files)
    assert all(json.loads(content) for path, content in files.items() if path.endswith((".json", ".pbip", ".pbir")))
    assert "\r\n\tmeasure 'Total Sales' = " in table_text
    assert table_text.count("\n") == table_text.count("\r\n")
