"""Judges the semantic model readers and writers with Python json and sqlite3 as the outside reference."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import fixture_builders
import pytest
from cabi_harness import (
    BloodPbiError,
    BloodPbiLibrary,
    convert_to_bim,
    convert_to_tmdl,
    diff_artifacts,
    export_vpax,
    extract_expressions,
    inspect_artifact,
)

TRANSLATED_COLUMNS = 60_000
CONVERSION_SECONDS = 10
EXPRESSION_OBJECT_TYPE = 41
QUERY_GROUP_OBJECT_TYPE = 51
QUERY_GROUPS = [
    {"folder": "Parameters", "annotations": [{"name": "PBI_QueryGroupOrder", "value": "0"}]},
    {"folder": "Data\\Facts", "description": "Fact queries"},
]
MEMBER_TYPE_CODES = {"auto": 1, "user": 2, "group": 3}
ROLE_MEMBERS = [
    {"memberName": "ana@example.com"},
    {"memberId": "S-1-5-21-1004336348"},
    {
        "memberName": "readers@example.com",
        "memberId": "00000000-0000-4000-8000-000000000060",
        "identityProvider": "AzureAD",
        "memberType": "group",
    },
]
METADATA_PERMISSION_CODES = {"default": 0, "none": 1, "read": 2}
SECURED_ROLES = [
    {
        "name": "Restricted",
        "modelPermission": "read",
        "tablePermissions": [
            {"name": "Salary", "metadataPermission": "none"},
            {
                "name": "Sales",
                "filterExpression": "[Margin] > 0",
                "metadataPermission": "read",
                "columnPermissions": [{"name": "Margin", "metadataPermission": "none"}],
            },
        ],
    }
]


def write_model_bim(path: Path, model: dict[str, Any], compatibility_level: int = 1600) -> Path:
    """Write a model.bim that holds a TMSL model.

    Args:
        path: The file to write.
        model: The TMSL model.
        compatibility_level: The compatibility level of the database.
    """
    database = {"name": "Judged", "compatibilityLevel": compatibility_level, "model": model}
    path.write_text(json.dumps(database, ensure_ascii=False), encoding="utf-8")
    return path


def write_tmdl_folder(library: BloodPbiLibrary, source: Path, folder: Path) -> Path:
    """Convert an artifact to TMDL and write its files below a folder.

    Args:
        library: The open library.
        source: The artifact to convert.
        folder: The folder to write.
    """
    for relative_path, text in convert_to_tmdl(library, source).items():
        target = folder / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")
    return folder


def read_converted_model(library: BloodPbiLibrary, source: Path) -> dict[str, Any]:
    """Convert an artifact to model.bim and return its TMSL model.

    Args:
        library: The open library.
        source: The artifact to convert.
    """
    return json.loads(convert_to_bim(library, source))["model"]


def build_secured_tables() -> list[dict[str, Any]]:
    """Build the TMSL tables that the secured roles name."""
    return [
        {"name": "Sales", "columns": [{"name": "Margin", "dataType": "decimal"}]},
        {"name": "Salary", "columns": [{"name": "Amount", "dataType": "decimal"}]},
    ]


def write_metadata_pbix(path: Path, tables: dict[str, list[dict[str, Any]]], compatibility_level: int = 1600) -> Path:
    """Write a .pbix file whose data model holds the given metadata tables.

    Args:
        path: The file to write.
        tables: The rows of each metadata table.
        compatibility_level: The compatibility level of the database.
    """
    data_model = fixture_builders.build_abf(
        {
            f"{fixture_builders.DATABASE_NAME}.db.xml": fixture_builders.build_database_xml(compatibility_level),
            "metadata.sqlitedb": fixture_builders.build_metadata_database(tables),
        }
    )
    path.write_bytes(fixture_builders.build_archive({"DataModel": data_model}, stored_names=("DataModel",)))
    return path


def build_minimal_metadata() -> dict[str, list[dict[str, Any]]]:
    """Build the metadata tables of a model with the tables Sales and Salary."""
    return {
        "Model": [{"ID": 1, "Name": "Model", "Culture": "en-US", "DefaultMode": 0}],
        "Table": [
            {"ID": 10, "ModelID": 1, "Name": "Sales", "SystemFlags": 0},
            {"ID": 11, "ModelID": 1, "Name": "Salary", "SystemFlags": 0},
        ],
        "Column": [
            {"ID": 20, "TableID": 10, "ExplicitName": "Margin", "ExplicitDataType": 10, "Type": 1},
            {"ID": 21, "TableID": 11, "ExplicitName": "Amount", "ExplicitDataType": 10, "Type": 1},
        ],
    }


@pytest.mark.parametrize(("result_type", "mode"), [("Table", "stmt"), ("Text", "expr")])
def test_shared_expression_mode_follows_its_result_type(
    result_type: str, mode: str, library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """A shared expression of a .pbix file takes its mode from its PBI_ResultType annotation.

    Args:
        result_type: The result type that Power BI Desktop stored.
        mode: The expected mode.
        library: The open library.
        tmp_path: The folder of this test.
    """
    tables = build_minimal_metadata() | {
        "Expression": [{"ID": 30, "ModelID": 1, "Name": "Staging", "Kind": 0, "Expression": "Source"}],
        "Annotation": [
            {
                "ID": 40,
                "ObjectID": 30,
                "ObjectType": EXPRESSION_OBJECT_TYPE,
                "Name": "PBI_ResultType",
                "Value": result_type,
            }
        ],
    }
    pbix_path = write_metadata_pbix(tmp_path / "model.pbix", tables)

    extracted = extract_expressions(library, pbix_path)
    assert [(entry["path"], entry["mode"]) for entry in extracted] == [("expressions/Staging", mode)]


def test_table_level_security_survives_tmsl_tmdl_and_vpax(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """The metadataPermission of a table permission is equal in the source and in every converted model.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    bim_path = write_model_bim(tmp_path / "model.bim", {"tables": build_secured_tables(), "roles": SECURED_ROLES})
    assert read_converted_model(library, bim_path)["roles"] == SECURED_ROLES

    tmdl_path = write_tmdl_folder(library, bim_path, tmp_path / "tmdl")
    assert read_converted_model(library, tmdl_path)["roles"] == SECURED_ROLES

    vpax_path = tmp_path / "model.vpax"
    vpax_path.write_bytes(export_vpax(library, bim_path))
    assert read_converted_model(library, vpax_path)["roles"] == SECURED_ROLES

    assert inspect_artifact(library, bim_path)["semantic_model"]["roles"][0]["table_permissions"] == [
        {"table": "Salary", "filter_expression": "", "metadata_permission": "none"},
        {"table": "Sales", "filter_expression": "[Margin] > 0", "metadata_permission": "read"},
    ]


def test_table_level_security_is_read_from_a_pbix(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """The MetadataPermission code of a TablePermission row becomes the TMSL metadataPermission.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    tables = build_minimal_metadata() | {
        "Role": [{"ID": 30, "ModelID": 1, "Name": "Restricted", "ModelPermission": 2}],
        "TablePermission": [
            {
                "ID": 40,
                "RoleID": 30,
                "TableID": 11,
                "FilterExpression": None,
                "MetadataPermission": METADATA_PERMISSION_CODES["none"],
            },
            {
                "ID": 41,
                "RoleID": 30,
                "TableID": 10,
                "FilterExpression": "[Margin] > 0",
                "MetadataPermission": METADATA_PERMISSION_CODES["read"],
            },
        ],
        "ColumnPermission": [
            {
                "ID": 50,
                "TablePermissionID": 41,
                "ColumnID": 20,
                "MetadataPermission": METADATA_PERMISSION_CODES["none"],
            }
        ],
    }
    pbix_path = write_metadata_pbix(tmp_path / "model.pbix", tables)
    assert read_converted_model(library, pbix_path)["roles"] == SECURED_ROLES


def test_diff_reports_a_lifted_table_restriction(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """Removing the metadataPermission of a table permission is a change of the role.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    open_roles = json.loads(json.dumps(SECURED_ROLES))
    del open_roles[0]["tablePermissions"][0]["metadataPermission"]
    before = write_model_bim(tmp_path / "before.bim", {"tables": build_secured_tables(), "roles": SECURED_ROLES})
    after = write_model_bim(tmp_path / "after.bim", {"tables": build_secured_tables(), "roles": open_roles})

    changes = diff_artifacts(library, before, after)["changes"]
    assert [(change["object_type"], change["changed_properties"]) for change in changes] == [
        ("role", ["table_permissions"])
    ]


def test_an_unrelated_database_json_beside_a_project_is_ignored(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """A database.json without a TMSL model does not make a folder ambiguous.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    bim_path = write_model_bim(tmp_path / "model.bim", {"tables": build_secured_tables()})
    expected = inspect_artifact(library, bim_path)["semantic_model"]
    settings_path = tmp_path / "config" / "database.json"
    settings_path.parent.mkdir()
    settings_path.write_text(json.dumps({"name": "production", "host": "db01"}), encoding="utf-8")

    assert inspect_artifact(library, tmp_path)["semantic_model"] == expected


@pytest.mark.parametrize("version", [None, "powerBI_V1", "powerBI_V3"])
def test_model_bim_holds_only_what_its_source_set(version: str | None, library: BloodPbiLibrary, tmp_path: Path) -> None:
    """A converted model.bim adds no database name, level, data source version or expression kind.

    Args:
        version: The defaultPowerBIDataSourceVersion of the source, or None when it sets none.
        library: The open library.
        tmp_path: The folder of this test.
    """
    source_version = {} if version is None else {"defaultPowerBIDataSourceVersion": version}
    database = {
        "model": {
            **source_version,
            "dataSources": [{"type": "provider", "name": "Warehouse", "connectionString": "Data Source=sql01"}],
            "tables": build_secured_tables(),
            "expressions": [
                {"name": "Plain", "expression": "1"},
                {"name": "Typed", "kind": "m", "expression": "2"},
            ],
        }
    }
    bim_path = tmp_path / "model.bim"
    bim_path.write_text(json.dumps(database), encoding="utf-8")
    assert json.loads(convert_to_bim(library, bim_path)) == database

    tmdl_path = write_tmdl_folder(library, bim_path, tmp_path / "tmdl")
    assert read_converted_model(library, tmdl_path).get("defaultPowerBIDataSourceVersion") == version


@pytest.mark.parametrize(("code", "version"), [(0, None), (1, "powerBI_V2"), (2, "powerBI_V3")])
def test_data_source_version_is_read_from_a_pbix(
    code: int, version: str | None, library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """The DefaultPowerBIDataSourceVersion code of a .pbix file becomes its TMSL name, without the default.

    Args:
        code: The code of the TOM PowerBIDataSourceVersion enumeration.
        version: The expected TMSL name, or None for the default.
        library: The open library.
        tmp_path: The folder of this test.
    """
    tables = build_minimal_metadata()
    tables["Model"][0]["DefaultPowerBIDataSourceVersion"] = code
    pbix_path = write_metadata_pbix(tmp_path / "model.pbix", tables)
    assert read_converted_model(library, pbix_path).get("defaultPowerBIDataSourceVersion") == version


def test_query_groups_survive_tmsl_and_tmdl(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """Every queryGroup reference of a converted model names a group that the model still defines.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    partition = {
        "name": "Sales",
        "mode": "import",
        "queryGroup": "Data\\Facts",
        "source": {"type": "m", "expression": "Staging"},
    }
    model = {
        "queryGroups": QUERY_GROUPS,
        "tables": [{"name": "Sales", "partitions": [partition]}],
        "expressions": [{"name": "Staging", "kind": "m", "expression": "1", "queryGroup": "Parameters"}],
    }
    bim_path = write_model_bim(tmp_path / "model.bim", model)
    assert read_converted_model(library, bim_path) == model

    tmdl_path = write_tmdl_folder(library, bim_path, tmp_path / "tmdl")
    assert read_converted_model(library, tmdl_path) == model


def test_query_groups_are_read_from_a_pbix(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """The QueryGroup rows of a .pbix file become the queryGroups that its queries name.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    tables = build_minimal_metadata() | {
        "QueryGroup": [
            {"ID": 60, "ModelID": 1, "Folder": "Parameters", "Description": None},
            {"ID": 61, "ModelID": 1, "Folder": "Data\\Facts", "Description": "Fact queries"},
        ],
        "Partition": [
            {"ID": 70, "TableID": 10, "Name": "Sales", "Type": 4, "QueryDefinition": "Staging", "QueryGroupID": 61}
        ],
        "Expression": [
            {"ID": 80, "ModelID": 1, "Name": "Staging", "Kind": 0, "Expression": "1", "QueryGroupID": 60},
            {"ID": 81, "ModelID": 1, "Name": "Loose", "Kind": 0, "Expression": "2", "QueryGroupID": 0},
        ],
        "Annotation": [
            {
                "ID": 90,
                "ObjectID": 60,
                "ObjectType": QUERY_GROUP_OBJECT_TYPE,
                "Name": "PBI_QueryGroupOrder",
                "Value": "0",
            }
        ],
    }
    model = read_converted_model(library, write_metadata_pbix(tmp_path / "model.pbix", tables))

    assert model["queryGroups"] == QUERY_GROUPS
    assert model["tables"][0]["partitions"][0]["queryGroup"] == "Data\\Facts"
    assert [expression.get("queryGroup") for expression in model["expressions"]] == ["Parameters", None]


def test_role_members_keep_their_identity(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """A role member keeps its name, ID, identity provider and type through TMSL and TMDL.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    roles = [{"name": "Readers", "modelPermission": "read", "members": ROLE_MEMBERS}]
    bim_path = write_model_bim(tmp_path / "model.bim", {"tables": build_secured_tables(), "roles": roles})
    assert read_converted_model(library, bim_path)["roles"] == roles

    tmdl_path = write_tmdl_folder(library, bim_path, tmp_path / "tmdl")
    assert read_converted_model(library, tmdl_path)["roles"] == roles


def test_role_members_are_read_from_a_pbix(library: BloodPbiLibrary, tmp_path: Path) -> None:
    """The RoleMembership rows of a .pbix file become TMSL role members.

    Args:
        library: The open library.
        tmp_path: The folder of this test.
    """
    memberships = [
        {
            "ID": 40 + position,
            "RoleID": 30,
            "MemberName": member.get("memberName"),
            "MemberID": member.get("memberId"),
            "IdentityProvider": member.get("identityProvider"),
            "MemberType": MEMBER_TYPE_CODES[member.get("memberType", "auto")],
        }
        for position, member in enumerate(ROLE_MEMBERS)
    ]
    tables = build_minimal_metadata() | {
        "Role": [{"ID": 30, "ModelID": 1, "Name": "Readers", "ModelPermission": 2}],
        "RoleMembership": memberships,
    }
    model = read_converted_model(library, write_metadata_pbix(tmp_path / "model.pbix", tables))
    assert model["roles"] == [{"name": "Readers", "modelPermission": "read", "members": ROLE_MEMBERS}]


@pytest.mark.parametrize("details", ['{"protocol":"tds","address":{"server":"sql01"', "[]", "tds"])
def test_malformed_connection_details_of_a_pbix_are_refused(
    details: str, library: BloodPbiLibrary, tmp_path: Path
) -> None:
    """A data source with unreadable ConnectionDetails is an error and not a source without an address.

    Args:
        details: The stored ConnectionDetails text.
        library: The open library.
        tmp_path: The folder of this test.
    """
    tables = build_minimal_metadata() | {
        "DataSource": [{"ID": 30, "ModelID": 1, "Name": "Warehouse", "Type": 2, "ConnectionDetails": details}]
    }
    pbix_path = write_metadata_pbix(tmp_path / "model.pbix", tables)
    with pytest.raises(BloodPbiError):
        convert_to_bim(library, pbix_path)


@pytest.mark.parametrize("command", [("convert-bim", "--out"), ("convert-tmdl", "--out-dir")])
def test_translation_output_time_grows_with_the_input(
    command: tuple[str, str], command_line_path: Path, tmp_path: Path
) -> None:
    """A culture with many translated columns converts within seconds.

    Args:
        command: The conversion command and its output option.
        command_line_path: The command line program.
        tmp_path: The folder of this test.
    """
    columns = [{"name": f"c{position}", "translatedCaption": f"C{position}"} for position in range(TRANSLATED_COLUMNS)]
    translations = {"model": {"name": "Model", "tables": [{"name": "T", "columns": columns}]}}
    bim_path = write_model_bim(tmp_path / "model.bim", {"cultures": [{"name": "fr-FR", "translations": translations}]})

    result = subprocess.run(
        [command_line_path, command[0], command[1], tmp_path / "out", bim_path],
        capture_output=True,
        check=False,
        timeout=CONVERSION_SECONDS,
    )
    assert result.returncode == 0, result.stderr
