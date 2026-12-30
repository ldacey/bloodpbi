"""Judges storage footprints and .vpax archives with readers that do not use bloodpbi."""

from __future__ import annotations

import io
import json
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import fixture_builders
import pytest
import vpax_oracle
from cabi_harness import BloodPbiLibrary, convert_to_tmdl, export_vpax, inspect_artifact
from pbixray import PBIXRay
from test_mit_corpus import FILE_NAMES_WITH_MODEL, SAMPLES_DIRECTORY

DICTIONARY_TYPE_ENCODINGS = {1: "HASH", 2: "VALUE"}
CONTENT_TYPE_NAMESPACE = "{http://schemas.openxmlformats.org/package/2006/content-types}"
POWERBI_COMPATIBILITY_KINDS = {"pbix", "pbit", "pbip"}


def read_archive(archive_bytes: bytes) -> dict[str, bytes]:
    """Reads every member of an archive after a checksum test.

    Args:
        archive_bytes: The bytes of the archive.
    """
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
        assert len(names) == len(set(names))
        return {name: archive.read(name) for name in names}


def walk_objects(node: Any) -> Iterator[dict[str, Any]]:
    """Yields every JSON object at or below a node.

    Args:
        node: The parsed JSON value.
    """
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk_objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk_objects(value)


def total_used_size(items: list[dict[str, Any]]) -> int:
    """Adds up the UsedSize values of DaxModel.json entries.

    Args:
        items: The entries.
    """
    return sum(item["UsedSize"] for item in items)


@pytest.mark.parametrize("sample_name", FILE_NAMES_WITH_MODEL)
def test_physical_encoding_matches_the_dictionary_storage_rows(sample_name: str, library: BloodPbiLibrary) -> None:
    """Every column has the encoding that its DictionaryStorage row names.

    Args:
        sample_name: The file name of the sample.
        library: The open library.
    """
    sample_path = SAMPLES_DIRECTORY / sample_name
    connection = PBIXRay(str(sample_path))._metadata._meta._db.conn
    rows = connection.execute(
        """
        SELECT t.Name, COALESCE(c.ExplicitName, c.InferredName), ds.Type, ds.StorageFileID
        FROM [Column] c
        JOIN [Table] t ON t.ID = c.TableID
        JOIN ColumnStorage cs ON cs.ColumnID = c.ID
        JOIN DictionaryStorage ds ON ds.ID = cs.DictionaryStorageID
        WHERE ds.Type IN (1, 2)
        """
    ).fetchall()
    assert all(storage_file_id == 0 for _, _, type_code, storage_file_id in rows if type_code == 2)

    storage = inspect_artifact(library, sample_path)["storage"]
    encodings = {
        (table["table"], column["column"]): column["physical_encoding"]
        for table in storage["tables"]
        for column in table["columns"]
    }
    expected = {
        (table_name, column_name): DICTIONARY_TYPE_ENCODINGS[type_code]
        for table_name, column_name, type_code, _ in rows
        if (table_name, column_name) in encodings
    }
    assert expected
    assert {key: encodings[key] for key in expected} == expected


@pytest.mark.parametrize("sample_name", FILE_NAMES_WITH_MODEL)
def test_vpax_members_and_references_are_whole(sample_name: str, library: BloodPbiLibrary) -> None:
    """The archive has typed members, unique object IDs and references that point at the right objects.

    Args:
        sample_name: The file name of the sample.
        library: The open library.
    """
    members = read_archive(export_vpax(library, SAMPLES_DIRECTORY / sample_name))
    assert {"DaxModel.json", "DaxVpaView.json", "Model.bim", "[Content_Types].xml"} <= set(members)

    content_types = ElementTree.fromstring(members["[Content_Types].xml"])
    extensions = {entry.attrib["Extension"] for entry in content_types.iter(f"{CONTENT_TYPE_NAMESPACE}Default")}
    assert {name.rpartition(".")[2] for name in members} - {"xml"} <= extensions

    dax_model = json.loads(members["DaxModel.json"])
    objects = list(walk_objects(dax_model))
    identifiers = [entry["$id"] for entry in objects if "$id" in entry]
    assert len(identifiers) == len(set(identifiers))
    assert {entry["$ref"] for entry in objects if "$ref" in entry} <= set(identifiers)
    assert all(set(entry) == {"$ref"} for entry in objects if "$ref" in entry)

    column_ids = {column["$id"] for table in dax_model["Tables"] for column in table["Columns"]}
    for table in dax_model["Tables"]:
        assert table["Model"]["$ref"] == dax_model["$id"]
        partition_ids = {partition["$id"] for partition in table["Partitions"]}
        for column in table["Columns"]:
            assert column["Table"]["$ref"] == table["$id"]
            for entry in column["ColumnSegments"]:
                assert entry["Column"]["$ref"] == column["$id"]
                assert entry["Partition"]["$ref"] in partition_ids
    for relationship in dax_model["Relationships"]:
        assert {relationship["FromColumn"]["$ref"], relationship["ToColumn"]["$ref"]} <= column_ids


@pytest.mark.parametrize("sample_name", FILE_NAMES_WITH_MODEL)
def test_vpax_totals_match_the_artifact(sample_name: str, library: BloodPbiLibrary) -> None:
    """The sizes in the archive add up to the storage footprints of the source artifact.

    Args:
        sample_name: The file name of the sample.
        library: The open library.
    """
    sample_path = SAMPLES_DIRECTORY / sample_name
    storage = inspect_artifact(library, sample_path)["storage"]
    members = read_archive(export_vpax(library, sample_path))
    dax_model = json.loads(members["DaxModel.json"])
    view = json.loads(members["DaxVpaView.json"])
    exported_tables = {table["TableName"]: table for table in dax_model["Tables"]}
    assert dax_model["TotalSize"] == storage["total_bytes"]
    assert sum(table["TableSize"] for table in view["Tables"]) == storage["total_bytes"]

    for table in storage["tables"]:
        exported = exported_tables[table["table"]]
        assert exported["TotalSize"] == table["total_bytes"]
        assert exported["RowsCount"] == table["row_count"]
        assert exported["RelationshipsSize"] == table["relationship_bytes"]
        assert total_used_size(exported["UserHierarchies"]) == table["user_hierarchy_bytes"]

        exported_columns = {column["ColumnName"]: column for column in exported["Columns"]}
        for column in table["columns"]:
            entry = exported_columns[column["column"]]
            assert entry["DictionarySize"] == column["dictionary_bytes"]
            assert total_used_size(entry["ColumnSegments"]) == entry["DataSize"] == column["data_bytes"]
            assert total_used_size(entry["ColumnHierarchies"]) == column["hierarchy_bytes"]
            assert sum(part["SegmentsCount"] for part in entry["ColumnSegments"]) == column["segment_count"]

    relationship_bytes = sum(entry["UsedSizeFrom"] + entry["UsedSizeTo"] for entry in dax_model["Relationships"])
    assert relationship_bytes == sum(table["relationship_bytes"] for table in storage["tables"])


@pytest.mark.parametrize("sample_name", FILE_NAMES_WITH_MODEL)
def test_vpax_segments_match_the_partition_files(sample_name: str, library: BloodPbiLibrary) -> None:
    """Each column and partition has the bytes of its data file and the rows of its segment map.

    Args:
        sample_name: The file name of the sample.
        library: The open library.
    """
    sample_path = SAMPLES_DIRECTORY / sample_name
    reader = PBIXRay(str(sample_path))
    file_sizes = {entry["Path"]: entry["SizeFromLog"] for entry in reader._data_model.file_log}
    rows = reader._metadata._meta._db.conn.execute(
        """
        SELECT t.Name, COALESCE(c.ExplicitName, c.InferredName), p.Name,
               folder.Path || '\\' || file.FileName, map.RecordCount, map.SegmentCount
        FROM ColumnPartitionStorage cps
        JOIN ColumnStorage cs ON cs.ID = cps.ColumnStorageID
        JOIN [Column] c ON c.ID = cs.ColumnID
        JOIN [Table] t ON t.ID = c.TableID
        JOIN PartitionStorage ps ON ps.ID = cps.PartitionStorageID
        JOIN [Partition] p ON p.ID = ps.PartitionID
        JOIN SegmentMapStorage map ON map.ID = ps.SegmentMapStorageID
        JOIN StorageFile file ON file.ID = cps.StorageFileID
        JOIN StorageFolder folder ON folder.ID = file.StorageFolderID
        """
    ).fetchall()

    dax_model = json.loads(read_archive(export_vpax(library, sample_path))["DaxModel.json"])
    partition_names = {part["$id"]: part["PartitionName"] for table in dax_model["Tables"] for part in table["Partitions"]}
    exported = {
        (table["TableName"], column["ColumnName"], partition_names[entry["Partition"]["$ref"]]): (
            entry["UsedSize"],
            entry["SegmentRows"],
            entry["SegmentsCount"],
        )
        for table in dax_model["Tables"]
        for column in table["Columns"]
        for entry in column["ColumnSegments"]
    }
    exported_table_names = {table["TableName"] for table in dax_model["Tables"]}
    expected = {
        (table_name, column_name, partition_name): (file_sizes[path], row_count, segment_count)
        for table_name, column_name, partition_name, path, row_count, segment_count in rows
        if table_name in exported_table_names
    }
    assert exported == expected


def require_vpax_oracle() -> None:
    """Ensures the cached .NET Dax.Vpax oracle is ready, skipping or failing when unavailable."""
    required = os.environ.get("VPAX_ORACLE_REQUIRED", "").lower() in {"1", "true", "yes"} or bool(os.environ.get("CI"))
    dotnet_path = vpax_oracle.find_dotnet()
    if dotnet_path is None or not vpax_oracle.is_oracle_current():
        message = (
            f"dotnet runtime and cached Dax.Vpax {vpax_oracle.DAX_VPAX_VERSION} oracle are required; "
            "run just vpax-oracle"
        )
        if required:
            pytest.fail(message)
        pytest.skip(message)


def expected_column_encoding(column_footprint: dict[str, Any]) -> str | None:
    """Resolves the expected Dax.Metadata Encoding string for a storage column footprint.

    Args:
        column_footprint: Column entry from bloodpbi inspect storage.
    """
    physical = column_footprint["physical_encoding"]
    if physical:
        return physical

    hint = column_footprint["encoding_hint"].lower()
    if hint in {"value", "hash"}:
        return hint.upper()
    return None


def build_rich_authoring_bim() -> dict[str, Any]:
    """Builds a TMSL model.bim covering RLS/OLS, calculation groups, calculated tables, hierarchies, and partitions."""
    return {
        "name": "AuthoringOracleModel",
        "compatibilityLevel": 1606,
        "model": {
            "culture": "en-US",
            "defaultMode": "import",
            "tables": [
                {
                    "name": "Date",
                    "columns": [
                        {"name": "DateKey", "dataType": "int64", "isKey": True, "sourceColumn": "DateKey"},
                        {"name": "Year", "dataType": "int64", "sourceColumn": "Year"},
                        {"name": "Month", "dataType": "string", "sourceColumn": "Month", "sortByColumn": "MonthNum"},
                        {"name": "MonthNum", "dataType": "int64", "isHidden": True, "sourceColumn": "MonthNum"},
                    ],
                    "hierarchies": [
                        {
                            "name": "Calendar",
                            "levels": [
                                {"name": "Year", "ordinal": 0, "column": "Year"},
                                {"name": "Month", "ordinal": 1, "column": "Month"},
                            ],
                        }
                    ],
                    "partitions": [
                        {"name": "Date-2024", "mode": "import", "source": {"type": "m", "expression": "let x = 1 in x"}},
                        {"name": "Date-2025", "mode": "import", "source": {"type": "m", "expression": "let x = 2 in x"}},
                    ],
                },
                {
                    "name": "Sales",
                    "columns": [
                        {"name": "DateKey", "dataType": "int64", "sourceColumn": "DateKey"},
                        {"name": "Amount", "dataType": "decimal", "sourceColumn": "Amount"},
                        {"name": "Secret", "dataType": "decimal", "sourceColumn": "Secret"},
                        {"name": "Doubled", "type": "calculated", "dataType": "decimal", "expression": "[Amount] * 2"},
                    ],
                    "measures": [
                        {"name": "Total Sales", "expression": "SUM(Sales[Amount])", "formatString": "#,0.00"},
                        {
                            "name": "Dynamic Sales",
                            "expression": "SUM(Sales[Amount])",
                            "formatStringDefinition": {"expression": '"$#,0"'},
                        },
                    ],
                    "partitions": [
                        {"name": "Sales-P1", "mode": "import", "source": {"type": "m", "expression": "let s = 1 in s"}},
                    ],
                },
                {
                    "name": "Summary",
                    "columns": [
                        {"name": "Bucket", "dataType": "string", "sourceColumn": "Bucket"},
                    ],
                    "partitions": [
                        {
                            "name": "Summary",
                            "mode": "import",
                            "source": {
                                "type": "calculated",
                                "expression": 'DATATABLE("Bucket", STRING, {{"High"}})',
                            },
                        }
                    ],
                },
                {
                    "name": "Time Intelligence",
                    "calculationGroup": {
                        "precedence": 10,
                        "description": "Time calculations",
                        "noSelectionExpression": {"expression": "SELECTEDMEASURE()"},
                        "calculationItems": [
                            {"name": "Current", "expression": "SELECTEDMEASURE()", "ordinal": 0},
                            {
                                "name": "YTD",
                                "expression": "CALCULATE(SELECTEDMEASURE(), DATESYTD(Date[DateKey]))",
                                "ordinal": 1,
                                "formatStringDefinition": {"expression": '"#,0"'},
                            },
                        ],
                    },
                    "columns": [
                        {"name": "Time Calc", "dataType": "string", "sourceColumn": "Name", "sortByColumn": "Ordinal"},
                        {"name": "Ordinal", "dataType": "int64", "isHidden": True, "sourceColumn": "Ordinal"},
                    ],
                    "partitions": [
                        {"name": "Time Intelligence", "mode": "import", "source": {"type": "calculationGroup"}},
                    ],
                },
            ],
            "relationships": [
                {
                    "name": "Sales_Date",
                    "fromTable": "Sales",
                    "fromColumn": "DateKey",
                    "toTable": "Date",
                    "toColumn": "DateKey",
                    "crossFilteringBehavior": "oneDirection",
                    "isActive": True,
                }
            ],
            "roles": [
                {
                    "name": "Analysts",
                    "modelPermission": "read",
                    "tablePermissions": [
                        {
                            "name": "Sales",
                            "filterExpression": "Sales[Amount] > 0",
                            "metadataPermission": "read",
                            "columnPermissions": [
                                {"name": "Secret", "metadataPermission": "none"},
                            ],
                        }
                    ],
                    "members": [{"memberName": "analyst@example.com"}],
                }
            ],
        },
    }


def assert_vpax_matches_inspect(oracle_result: dict[str, Any], artifact: dict[str, Any]) -> None:
    """Asserts that upstream Dax.Vpax, Dax.ViewVpaExport, and TOM match bloodpbi inspect.

    Args:
        oracle_result: Parsed JSON summary produced by VpaxOracle.dll.
        artifact: Decoded JSON artifact produced by bloodpbi inspect.
    """
    assert oracle_result["error"] is None, oracle_result["error"]
    assert oracle_result["tom_error"] is None, oracle_result["tom_error"]
    assert oracle_result["has_dax_model"] is True
    assert oracle_result["has_tom_database"] is True
    assert oracle_result["has_view_vpa"] is True
    assert oracle_result["stream_matches"] is True

    semantic_model = artifact["semantic_model"]
    storage = artifact["storage"]
    dax_model = oracle_result["dax_model"]
    view_vpa = oracle_result["view_vpa"]
    tom_database = oracle_result["tom_database"]

    expected_mode = "PowerBI" if artifact["kind"] in POWERBI_COMPATIBILITY_KINDS else None
    assert dax_model["compatibility_mode"] == expected_mode
    if semantic_model["compatibility_level"] > 0:
        assert dax_model["compatibility_level"] == semantic_model["compatibility_level"]
        assert tom_database["compatibility_level"] == semantic_model["compatibility_level"]

    expected_tables = [table["name"] for table in semantic_model["tables"]]
    assert [table["name"] for table in dax_model["tables"]] == expected_tables
    assert [table["table_name"] for table in view_vpa["tables"]] == expected_tables
    assert [table["name"] for table in tom_database["tables"]] == expected_tables

    storage_tables = {table["table"]: table for table in storage["tables"]} if storage is not None else {}
    view_tables = {table["table_name"]: table for table in view_vpa["tables"]}
    view_columns = {(column["table_name"], column["column_name"]): column for column in view_vpa["columns"]}
    tom_tables = {table["name"]: table for table in tom_database["tables"]}

    expected_calc_groups = 0
    expected_calc_items = 0
    for model_table, dax_table in zip(semantic_model["tables"], dax_model["tables"], strict=True):
        table_name = model_table["name"]
        tom_table = tom_tables[table_name]
        view_table = view_tables[table_name]

        expected_columns = [column["name"] for column in model_table["columns"]]
        assert [column["name"] for column in dax_table["columns"]] == expected_columns
        expected_tom_columns = [column["name"] for column in model_table["columns"] if column["kind"] != "rowNumber"]
        assert [column["name"] for column in tom_table["columns"]] == expected_tom_columns

        for model_column, dax_column in zip(model_table["columns"], dax_table["columns"], strict=True):
            assert dax_column["is_row_number"] == (model_column["kind"] == "rowNumber")
            view_column = view_columns[(table_name, model_column["name"])]
            assert view_column["is_row_number"] == (model_column["kind"] == "rowNumber")

        expected_partitions = [partition["name"] for partition in model_table["partitions"]]
        assert [partition["name"] for partition in tom_table["partitions"]] == expected_partitions
        assert len(dax_table["partitions"]) >= len(expected_partitions)
        assert [partition["name"] for partition in dax_table["partitions"][: len(expected_partitions)]] == expected_partitions

        expected_measures = [(measure["name"], measure["expression"]) for measure in model_table["measures"]]
        assert [(measure["name"], measure["expression"] or "") for measure in dax_table["measures"]] == expected_measures
        assert [(measure["name"], measure["expression"] or "") for measure in tom_table["measures"]] == expected_measures

        expected_hierarchies = [
            (hierarchy["name"], [level["column"] for level in hierarchy["levels"]])
            for hierarchy in model_table["hierarchies"]
        ]
        assert [(h["name"], h["levels"]) for h in dax_table["user_hierarchies"]] == expected_hierarchies
        assert [(h["name"], h["levels"]) for h in tom_table["hierarchies"]] == expected_hierarchies

        if model_table["calculation_group"] is not None or model_table["calculation_items"]:
            expected_calc_groups += 1
            expected_calc_items += len(model_table["calculation_items"])
            assert dax_table["calculation_group"] is not None
            expected_precedence = model_table["calculation_group"]["precedence"] if model_table["calculation_group"] else 0
            assert dax_table["calculation_group"]["precedence"] == expected_precedence
            assert dax_table["calculation_group"]["item_count"] == len(model_table["calculation_items"])
            assert tom_table["calculation_group_items"] == [item["name"] for item in model_table["calculation_items"]]

        if table_name in storage_tables:
            table_footprint = storage_tables[table_name]
            assert dax_table["rows_count"] == view_table["rows_count"] == table_footprint["row_count"]
            assert dax_table["relationships_size"] == view_table["relationships_size"] == table_footprint["relationship_bytes"]
            assert (
                dax_table["user_hierarchies_size"]
                == view_table["user_hierarchies_size"]
                == table_footprint["user_hierarchy_bytes"]
            )
            assert dax_table["table_size"] == view_table["table_size"] == table_footprint["total_bytes"]

            dax_columns_by_name = {column["name"]: column for column in dax_table["columns"]}
            for column_footprint in table_footprint["columns"]:
                column_name = column_footprint["column"]
                expected_total = (
                    column_footprint["data_bytes"]
                    + column_footprint["dictionary_bytes"]
                    + column_footprint["hierarchy_bytes"]
                )
                dax_column = dax_columns_by_name[column_name]
                view_column = view_columns[(table_name, column_name)]
                assert dax_column["data_size"] == view_column["data_size"] == column_footprint["data_bytes"]
                assert (
                    dax_column["dictionary_size"]
                    == view_column["dictionary_size"]
                    == column_footprint["dictionary_bytes"]
                )
                assert (
                    dax_column["hierarchies_size"]
                    == view_column["hierarchies_size"]
                    == column_footprint["hierarchy_bytes"]
                )
                assert dax_column["total_size"] == view_column["total_size"] == expected_total
                assert dax_column["cardinality"] == view_column["cardinality"] == column_footprint["distinct_count"]
                assert dax_column["encoding"] == view_column["encoding"] == expected_column_encoding(column_footprint)
                assert dax_column["segment_entries"] == column_footprint["partition_count"]
                assert dax_column["segment_used_size_sum"] == column_footprint["data_bytes"]
                assert all(partition_name is not None for partition_name in dax_column["segment_partition_names"])

    expected_relationships = [
        (rel["from_table"], rel["from_column"], rel["to_table"], rel["to_column"], rel["is_active"])
        for rel in semantic_model["relationships"]
    ]
    assert [
        (rel["from_table"], rel["from_column"], rel["to_table"], rel["to_column"], rel["is_active"])
        for rel in dax_model["relationships"]
    ] == expected_relationships
    assert [
        (rel["from_table"], rel["from_column"], rel["to_table"], rel["to_column"], rel["is_active"])
        for rel in tom_database["relationships"]
    ] == expected_relationships
    assert len(view_vpa["relationships"]) == len(expected_relationships)
    if storage is not None:
        expected_rel_bytes = sum(table["relationship_bytes"] for table in storage["tables"])
        assert sum(rel["used_size"] for rel in dax_model["relationships"]) == expected_rel_bytes
        assert sum(rel["used_size"] for rel in view_vpa["relationships"]) == expected_rel_bytes

    expected_roles = [role["name"] for role in semantic_model["roles"]]
    assert [role["name"] for role in dax_model["roles"]] == expected_roles
    assert [role["name"] for role in tom_database["roles"]] == expected_roles
    for model_role, dax_role, tom_role in zip(
        semantic_model["roles"], dax_model["roles"], tom_database["roles"], strict=True
    ):
        expected_dax_perms = [
            (perm["table"], perm["filter_expression"])
            for perm in model_role["table_permissions"]
            if perm["table"] in expected_tables
        ]
        assert [(perm["table"], perm["filter_expression"] or "") for perm in dax_role["table_permissions"]] == expected_dax_perms
        tom_perms_by_table = {perm["table"]: perm for perm in tom_role["table_permissions"]}
        for perm in model_role["table_permissions"]:
            tom_perm = tom_perms_by_table[perm["table"]]
            assert (tom_perm["filter_expression"] or "") == perm["filter_expression"]
            if perm["metadata_permission"]:
                assert tom_perm["metadata_permission"].lower() == perm["metadata_permission"].lower()
        for col_perm in model_role["column_permissions"]:
            tom_perm = tom_perms_by_table[col_perm["table"]]
            tom_col_perms = {entry["column"]: entry["metadata_permission"].lower() for entry in tom_perm["column_permissions"]}
            assert tom_col_perms[col_perm["column"]] == col_perm["metadata_permission"].lower()

    assert view_vpa["calculation_groups_count"] == expected_calc_groups
    assert view_vpa["calculation_items_count"] == expected_calc_items
    assert view_vpa["functions_count"] == len(semantic_model["functions"])


@pytest.fixture(scope="session")
def mit_vpax_oracle_results(
    library: BloodPbiLibrary, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    """Exports all MIT model-bearing .pbix samples to .vpax and reads them through upstream Dax.Vpax.

    Args:
        library: The open library.
        tmp_path_factory: The pytest temporary directory factory.
    """
    require_vpax_oracle()
    output_dir = tmp_path_factory.mktemp("mit_vpax_oracle")
    vpax_paths: list[Path] = []
    for sample_name in FILE_NAMES_WITH_MODEL:
        vpax_path = output_dir / f"{sample_name}.vpax"
        vpax_path.write_bytes(export_vpax(library, SAMPLES_DIRECTORY / sample_name))
        vpax_paths.append(vpax_path)

    results = vpax_oracle.inspect_vpax_files(vpax_paths)
    return dict(zip(FILE_NAMES_WITH_MODEL, results, strict=True))


@pytest.mark.parametrize("sample_name", FILE_NAMES_WITH_MODEL)
def test_dax_vpax_imports_mit_sample(
    sample_name: str, library: BloodPbiLibrary, mit_vpax_oracle_results: dict[str, dict[str, Any]]
) -> None:
    """Upstream Dax.Vpax imports each MIT sample .vpax archive with full model and byte-footprint parity.

    Args:
        sample_name: The file name of the sample.
        library: The open library.
        mit_vpax_oracle_results: Cached oracle summaries keyed by sample file name.
    """
    artifact = inspect_artifact(library, SAMPLES_DIRECTORY / sample_name)
    assert_vpax_matches_inspect(mit_vpax_oracle_results[sample_name], artifact)


AUTHORING_VPAX_CASES = ("pbip_project", "pbit_template", "rich_bim", "rich_tmdl", "save_to_folder")


@pytest.fixture(scope="session")
def authoring_vpax_oracle_cases(
    library: BloodPbiLibrary, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, tuple[Path, dict[str, Any]]]:
    """Exports .pbip, .pbit, model.bim, TMDL, and SaveToFolder inputs to .vpax and reads them via Dax.Vpax.

    Args:
        library: The open library.
        tmp_path_factory: The pytest temporary directory factory.
    """
    require_vpax_oracle()
    root = tmp_path_factory.mktemp("authoring_vpax_oracle")

    fixture_builders.write_files(root / "pbip", fixture_builders.build_pbip_files())
    pbip_path = root / "pbip" / "Sales.pbip"

    pbit_path = root / "Sales.pbit"
    pbit_path.write_bytes(fixture_builders.build_pbit())

    rich_bim_doc = build_rich_authoring_bim()
    bim_path = root / "rich.bim"
    bim_path.write_text(json.dumps(rich_bim_doc, ensure_ascii=False), encoding="utf-8")

    tmdl_root = root / "rich_tmdl"
    for relative_path, text in convert_to_tmdl(library, bim_path).items():
        target = tmdl_root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")
    tmdl_path = tmdl_root / "definition"

    folder_root = root / "save_to_folder"
    (folder_root / "tables").mkdir(parents=True)
    (folder_root / "relationships").mkdir(parents=True)
    (folder_root / "roles").mkdir(parents=True)
    database_stub = {
        "name": "SaveToFolderOracleModel",
        "compatibilityLevel": rich_bim_doc["compatibilityLevel"],
        "model": {"culture": "en-US", "defaultMode": "import"},
    }
    (folder_root / "database.json").write_text(json.dumps(database_stub, ensure_ascii=False), encoding="utf-8")
    for table in rich_bim_doc["model"]["tables"]:
        (folder_root / "tables" / f"{table['name']}.json").write_text(json.dumps(table), encoding="utf-8")
    for relationship in rich_bim_doc["model"]["relationships"]:
        (folder_root / "relationships" / f"{relationship['name']}.json").write_text(
            json.dumps(relationship), encoding="utf-8"
        )
    for role in rich_bim_doc["model"]["roles"]:
        (folder_root / "roles" / f"{role['name']}.json").write_text(json.dumps(role), encoding="utf-8")

    sources = {
        "pbip_project": pbip_path,
        "pbit_template": pbit_path,
        "rich_bim": bim_path,
        "rich_tmdl": tmdl_path,
        "save_to_folder": folder_root,
    }
    vpax_paths: list[Path] = []
    for case_name in AUTHORING_VPAX_CASES:
        vpax_path = root / f"{case_name}.vpax"
        vpax_path.write_bytes(export_vpax(library, sources[case_name]))
        vpax_paths.append(vpax_path)

    results = vpax_oracle.inspect_vpax_files(vpax_paths)
    return {
        case_name: (sources[case_name], result)
        for case_name, result in zip(AUTHORING_VPAX_CASES, results, strict=True)
    }


@pytest.mark.parametrize("case_name", AUTHORING_VPAX_CASES)
def test_dax_vpax_imports_authoring_format(
    case_name: str,
    library: BloodPbiLibrary,
    authoring_vpax_oracle_cases: dict[str, tuple[Path, dict[str, Any]]],
) -> None:
    """Upstream Dax.Vpax imports .vpax archives exported from .pbip, .pbit, model.bim, TMDL, and SaveToFolder.

    Args:
        case_name: The authoring fixture case identifier.
        library: The open library.
        authoring_vpax_oracle_cases: Cached source paths and oracle summaries keyed by case name.
    """
    source_path, oracle_result = authoring_vpax_oracle_cases[case_name]
    artifact = inspect_artifact(library, source_path)
    assert_vpax_matches_inspect(oracle_result, artifact)


def test_dax_vpax_imports_idfx_archive(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """Upstream Dax.Vpax imports .vpax exported from a real Microsoft .idfx archive with exact footprints.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    source_path = Path(__file__).resolve().parents[1] / "fixtures" / "idfx-samples" / "synthetic_idfx_multi.abf"
    vpax_path = tmp_path / "synthetic_idfx_multi.vpax"
    vpax_path.write_bytes(export_vpax(library, source_path))

    oracle_result = vpax_oracle.inspect_vpax_files([vpax_path])[0]
    artifact = inspect_artifact(library, source_path)
    assert_vpax_matches_inspect(oracle_result, artifact)
