"""Judges spatial visual coordinates, byte attribution, DAX formula checks, and visibility reachability."""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import polars
import pytest
from cabi_harness import (
    BloodPbiLibrary,
    audit_artifact,
    diff_artifacts,
    export_catalog,
    inspect_artifact,
)
from test_external_judges import (
    read_program_json,
    run_webassembly_host,
)

SAMPLES_DIRECTORY = Path(__file__).resolve().parents[1] / "fixtures" / "mit-samples"
MANIFEST = json.loads((SAMPLES_DIRECTORY / "manifest.json").read_text(encoding="utf-8"))
FILE_NAMES = tuple(sample["file"] for sample in MANIFEST["samples"])


def sum_stored_column_bytes(inspected: dict[str, Any]) -> int:
    """Sums data, dictionary and hierarchy bytes across all non-row-number columns in storage.

    Args:
        inspected: Decoded inspect JSON dictionary of an artifact.
    """
    storage = inspected.get("storage")
    if storage is None:
        return 0

    total = 0
    for table in storage.get("tables", []):
        for column in table.get("columns", []):
            if not column["column"].lower().startswith("rownumber-"):
                total += column["data_bytes"] + column["dictionary_bytes"] + column["hierarchy_bytes"]
    return total


def independent_layout_group_placements(sample_path: Path) -> dict[tuple[str, str], tuple[float, float, bool]]:
    """Computes composed visual coordinates and inherited hidden flags from raw Report/Layout UTF-16LE JSON.

    Args:
        sample_path: Path to a .pbix archive containing a legacy Report/Layout part.
    """
    with zipfile.ZipFile(sample_path) as archive:
        document = json.loads(archive.read("Report/Layout").decode("utf-16-le"))

    resolved: dict[tuple[str, str], tuple[float, float, bool]] = {}
    for index, section in enumerate(document["sections"]):
        page_identifier = section.get("name") or str(index)
        raw_visuals: dict[str, tuple[float, float, str, bool]] = {}
        for visual_index, container in enumerate(section.get("visualContainers", [])):
            raw_config = container.get("config") or "{}"
            config = json.loads(raw_config) if isinstance(raw_config, str) else raw_config
            visual_identifier = config.get("name") or str(visual_index)
            parent_group = config.get("parentGroupName") or ""

            if container.get("width") is None and config.get("layouts"):
                position = config["layouts"][0].get("position") or {}
                local_x = float(position.get("x") or 0.0)
                local_y = float(position.get("y") or 0.0)
            else:
                local_x = float(container.get("x") or 0.0)
                local_y = float(container.get("y") or 0.0)

            is_hidden = False
            if "singleVisualGroup" in config:
                is_hidden = bool(config["singleVisualGroup"].get("isHidden", False))
            elif "singleVisual" in config:
                display = config["singleVisual"].get("display") or {}
                is_hidden = display.get("mode") == "hidden"

            raw_visuals[visual_identifier] = (local_x, local_y, parent_group, is_hidden)

        for visual_identifier, (start_x, start_y, parent_group, own_hidden) in raw_visuals.items():
            page_x = start_x
            page_y = start_y
            effective_hidden = own_hidden
            visited = {visual_identifier}
            cursor = parent_group
            while cursor and cursor in raw_visuals and cursor not in visited:
                visited.add(cursor)
                parent_x, parent_y, next_parent, parent_hidden = raw_visuals[cursor]
                page_x += parent_x
                page_y += parent_y
                effective_hidden = effective_hidden or parent_hidden
                cursor = next_parent
            resolved[(page_identifier, visual_identifier)] = (page_x, page_y, effective_hidden)

    return resolved


@pytest.mark.parametrize("file_name", FILE_NAMES)
def test_mit_corpus_visuals_catalog_and_inspect_conserve_bytes_and_match_wasm(
    file_name: str,
    library: BloodPbiLibrary,
    command_line_path: Path,
    webassembly_path: Path,
) -> None:
    """CLI, C ABI, catalog IPC and freestanding WebAssembly emit matching geometry, asset paths and byte attribution.

    Args:
        file_name: File name of the MIT sample.
        library: Open C11 shared library.
        command_line_path: Compiled CLI binary path.
        webassembly_path: Compiled freestanding WebAssembly module path.
    """
    sample_path = SAMPLES_DIRECTORY / file_name
    inspected = inspect_artifact(library, sample_path)
    cli_inspected = read_program_json(command_line_path, "inspect", sample_path)
    assert cli_inspected == inspected

    wasm_result = run_webassembly_host(webassembly_path, sample_path)
    assert wasm_result.returncode == 0, wasm_result.stderr
    assert json.loads(wasm_result.stdout) == inspected

    audited = audit_artifact(library, sample_path)
    broken_dax = [finding for finding in audited["findings"] if finding["rule_id"] == "broken-dax-ref"]
    hidden_only = [finding for finding in audited["findings"] if finding["rule_id"] == "hidden-only-column"]
    assert broken_dax == []
    assert hidden_only == []

    streams = export_catalog(library, sample_path, "ipc")
    visuals_dataframe = polars.read_ipc_stream(streams["visuals"])
    stored_ceiling = sum_stored_column_bytes(inspected)

    total_exclusive = 0
    for row in visuals_dataframe.iter_rows(named=True):
        assert not row["image_path"].lower().startswith("data:")
        assert 0 <= row["exclusive_bytes"] <= row["footprint_bytes"] <= stored_ceiling
        total_exclusive += row["exclusive_bytes"]
    assert total_exclusive <= stored_ceiling

    if inspected["storage"] is not None:
        storage_visuals = {
            (page_item["page_id"], visual_item["visual_id"]): (
                visual_item["footprint_bytes"],
                visual_item["exclusive_bytes"],
            )
            for page_item in inspected["storage"]["pages"]
            for visual_item in page_item["visuals"]
        }
        for page_item in inspected["storage"]["pages"]:
            assert 0 <= page_item["exclusive_bytes"] <= page_item["footprint_bytes"] <= stored_ceiling
        for row in visuals_dataframe.iter_rows(named=True):
            assert storage_visuals[(row["page_id"], row["visual_id"])] == (
                row["footprint_bytes"],
                row["exclusive_bytes"],
            )


def test_independent_zip_oracle_matches_nested_groups_page_roles_and_static_assets(
    library: BloodPbiLibrary,
) -> None:
    """Nested group coordinates, effective hidden state, tooltip/drillthrough roles and static paths match raw archives.

    Args:
        library: Open C11 shared library.
    """
    rls_path = SAMPLES_DIRECTORY / "rls_sample_report.pbix"
    expected_placements = independent_layout_group_placements(rls_path)
    rls_inspected = inspect_artifact(library, rls_path)

    nested_offsets = 0
    for page in rls_inspected["report"]["pages"]:
        assert not page["background_image"].lower().startswith("data:")
        for visual in page["visuals"]:
            expected_x, expected_y, expected_hidden = expected_placements[(page["id"], visual["id"])]
            assert visual["page_x"] == pytest.approx(expected_x, abs=1e-9)
            assert visual["page_y"] == pytest.approx(expected_y, abs=1e-9)
            assert visual["is_effectively_hidden"] == expected_hidden
            if visual["parent_group"] and (visual["page_x"] != visual["x"] or visual["page_y"] != visual["y"]):
                nested_offsets += 1
    assert nested_offsets >= 15

    sales_returns_path = SAMPLES_DIRECTORY / "Sales_and_Returns_201912.pbix"
    sales_returns_inspected = inspect_artifact(library, sales_returns_path)
    net_sales_page = next(
        page for page in sales_returns_inspected["report"]["pages"] if page["display_name"] == "Net Sales"
    )
    assert sum(1 for visual in net_sales_page["visuals"] if visual["is_effectively_hidden"]) == 17
    tooltip_pages = [
        page for page in sales_returns_inspected["report"]["pages"] if page["page_type"] == "tooltip"
    ]
    assert len(tooltip_pages) == 12

    regional_path = SAMPLES_DIRECTORY / "2026_Regional_Sales.pbix"
    regional_inspected = inspect_artifact(library, regional_path)
    drillthrough_pages = [
        page for page in regional_inspected["report"]["pages"] if page["page_type"] == "drillthrough"
    ]
    assert len(drillthrough_pages) == 4
    with zipfile.ZipFile(regional_path) as archive:
        archive_names = {entry.lower() for entry in archive.namelist()}
    found_assets = 0
    for page in regional_inspected["report"]["pages"]:
        for visual in page["visuals"]:
            if visual["image_path"]:
                assert f"report/{visual['image_path'].lower()}" in archive_names
                found_assets += 1
    assert found_assets >= 1

    adventure_path = SAMPLES_DIRECTORY / "2026_AdventureWorks_Sales.pbix"
    adventure_streams = export_catalog(library, adventure_path, "ipc")
    adventure_visuals = polars.read_ipc_stream(adventure_streams["visuals"])
    assert adventure_visuals["footprint_bytes"].max() > 100_000
    assert adventure_visuals["exclusive_bytes"].sum() > 0


def test_pbip_audit_detects_broken_dax_refs_unused_measures_and_hidden_only_columns(
    library: BloodPbiLibrary,
    command_line_path: Path,
    tmp_path: Path,
) -> None:
    """CLI and C ABI report broken DAX references, unused measures and hidden-only columns in Rule.ALL order.

    Args:
        library: Open C11 shared library.
        command_line_path: Compiled CLI binary path.
        tmp_path: Temporary test directory.
    """
    project_root = tmp_path / "Sample.pbip"
    model_dir = tmp_path / "Sample.SemanticModel"
    report_dir = tmp_path / "Sample.Report"
    (report_dir / "definition" / "pages" / "main" / "visuals" / "v_visible").mkdir(parents=True)
    (report_dir / "definition" / "pages" / "draft" / "visuals" / "v_draft").mkdir(parents=True)
    model_dir.mkdir(parents=True)

    project_root.write_text(
        json.dumps({"version": "1.0", "artifacts": [{"report": {"path": "Sample.Report"}}]}),
        encoding="utf-8",
    )
    (report_dir / "definition.pbir").write_text(
        json.dumps({"version": "4.0", "datasetReference": {"byPath": {"path": "../Sample.SemanticModel"}}}),
        encoding="utf-8",
    )
    (report_dir / "definition" / "report.json").write_text("{}", encoding="utf-8")
    (report_dir / "definition" / "pages" / "pages.json").write_text(
        json.dumps({"pageOrder": ["main", "draft"]}),
        encoding="utf-8",
    )
    (report_dir / "definition" / "pages" / "main" / "page.json").write_text(
        json.dumps({"name": "main", "displayName": "Main", "width": 1280, "height": 720}),
        encoding="utf-8",
    )
    (report_dir / "definition" / "pages" / "draft" / "page.json").write_text(
        json.dumps(
            {
                "name": "draft",
                "displayName": "Old Draft",
                "visibility": "HiddenInViewMode",
                "width": 1280,
                "height": 720,
            }
        ),
        encoding="utf-8",
    )

    visible_visual = {
        "name": "v_visible",
        "position": {"x": 10, "y": 20, "width": 300, "height": 200},
        "visual": {
            "visualType": "card",
            "query": {
                "queryState": {
                    "Values": {
                        "projections": [
                            {
                                "field": {
                                    "Measure": {
                                        "Expression": {"SourceRef": {"Entity": "Sales"}},
                                        "Property": "Live KPI",
                                    }
                                },
                                "queryRef": "Sales.Live KPI",
                            }
                        ]
                    }
                }
            },
        },
    }
    draft_visual = {
        "name": "v_draft",
        "position": {"x": 10, "y": 20, "width": 300, "height": 200},
        "visual": {
            "visualType": "card",
            "query": {
                "queryState": {
                    "Values": {
                        "projections": [
                            {
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "Sales"}},
                                        "Property": "DraftCol",
                                    }
                                },
                                "queryRef": "Sales.DraftCol",
                            }
                        ]
                    }
                }
            },
        },
    }
    (report_dir / "definition" / "pages" / "main" / "visuals" / "v_visible" / "visual.json").write_text(
        json.dumps(visible_visual),
        encoding="utf-8",
    )
    (report_dir / "definition" / "pages" / "draft" / "visuals" / "v_draft" / "visual.json").write_text(
        json.dumps(draft_visual),
        encoding="utf-8",
    )

    bim_document = {
        "name": "Sample",
        "compatibilityLevel": 1567,
        "model": {
            "tables": [
                {
                    "name": "Sales",
                    "columns": [
                        {"name": "LiveAmount", "dataType": "decimal", "sourceColumn": "LiveAmount"},
                        {"name": "DraftCol", "dataType": "string", "sourceColumn": "DraftCol"},
                        {"name": "DeadMeasureCol", "dataType": "int64", "sourceColumn": "DeadMeasureCol"},
                    ],
                    "measures": [
                        {"name": "Live KPI", "expression": "SUM(Sales[LiveAmount])"},
                        {"name": "Broken KPI", "expression": "DIVIDE([Missing Base], SUM(Sales[MissingCol]))"},
                    ],
                    "partitions": [
                        {
                            "name": "Sales",
                            "mode": "import",
                            "source": {"type": "m", "expression": "let Source = #table({}, {}) in Source"},
                        }
                    ],
                }
            ]
        },
    }
    (model_dir / "model.bim").write_text(json.dumps(bim_document), encoding="utf-8")

    cabi_report = audit_artifact(library, project_root)
    cli_report = read_program_json(command_line_path, "audit", project_root)
    assert cli_report == cabi_report

    rules_and_objects = [(finding["rule_id"], finding["object_name"]) for finding in cabi_report["findings"]]
    assert rules_and_objects == [
        ("broken-dax-ref", "Sales[Broken KPI]"),
        ("broken-dax-ref", "Sales[Broken KPI]"),
        ("unused-column", "Sales[DeadMeasureCol]"),
        ("unused-measure", "Sales[Broken KPI]"),
        ("hidden-only-column", "Sales[DraftCol]"),
    ]
    assert cabi_report["counts"]["errors"] == 2
    assert cabi_report["counts"]["unused_measures"] == 1
    hidden_finding = next(finding for finding in cabi_report["findings"] if finding["rule_id"] == "hidden-only-column")
    assert hidden_finding["severity"] == "warning"


def test_cli_version_flags_print_release_version(command_line_path: Path) -> None:
    """The CLI reports the current release version on --version and -V with exit status 0.

    Args:
        command_line_path: Compiled CLI binary path.
    """
    for flag in ("--version", "-V"):
        completed = subprocess.run(
            [str(command_line_path), flag],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0
        assert completed.stdout == "bloodpbi 0.3.0\n"
        assert completed.stderr == ""


def test_diff_detects_visual_z_assets_calculations_and_extension_measures(
    library: BloodPbiLibrary,
    command_line_path: Path,
    tmp_path: Path,
) -> None:
    """CLI and C ABI diff report visual z-order, assets, text preview, calculations, and extension measures.

    Args:
        library: Open C11 shared library.
        command_line_path: Compiled CLI binary path.
        tmp_path: Pytest temporary directory.
    """

    def write_report(
        root: Path,
        z_order: int,
        image_name: str,
        text_body: str,
        calc_expr: str,
        ext_expr: str,
    ) -> Path:
        (root / "definition" / "pages" / "p1" / "visuals" / "v1").mkdir(parents=True)
        (root / "definition" / "report.json").write_text("{}", encoding="utf-8")
        (root / "definition" / "pages" / "p1" / "page.json").write_text(
            json.dumps({"name": "p1", "displayName": "Overview", "width": 1280, "height": 720}),
            encoding="utf-8",
        )
        visual = {
            "name": "v1",
            "position": {"x": 10, "y": 20, "width": 200, "height": 100, "z": z_order},
            "visual": {
                "visualType": "textbox",
                "objects": {
                    "general": [
                        {
                            "properties": {
                                "paragraphs": [{"textRuns": [{"value": text_body}]}],
                                "imageUrl": {
                                    "expr": {
                                        "ResourcePackageItem": {
                                            "PackageName": "RegisteredResources",
                                            "ItemName": image_name,
                                        }
                                    }
                                },
                            }
                        }
                    ]
                },
                "query": {
                    "queryState": {
                        "Values": {
                            "projections": [
                                {
                                    "field": {
                                        "NativeVisualCalculation": {
                                            "Language": "dax",
                                            "Expression": calc_expr,
                                            "Name": "RunningSales",
                                        }
                                    }
                                }
                            ]
                        }
                    }
                },
            },
        }
        (root / "definition" / "pages" / "p1" / "visuals" / "v1" / "visual.json").write_text(
            json.dumps(visual),
            encoding="utf-8",
        )
        extensions = {
            "entities": [
                {
                    "name": "Sales",
                    "measures": [{"name": "ThinKPI", "expression": ext_expr}],
                }
            ]
        }
        (root / "definition" / "reportExtensions.json").write_text(json.dumps(extensions), encoding="utf-8")
        return root

    before_dir = write_report(
        tmp_path / "before",
        z_order=100,
        image_name="logo_v1.png",
        text_body="Summary v1",
        calc_expr="RUNNINGSUM([Sales])",
        ext_expr="SUM(Sales[Amount])",
    )
    after_dir = write_report(
        tmp_path / "after",
        z_order=250,
        image_name="logo_v2.png",
        text_body="Summary v2",
        calc_expr="RUNNINGSUM([Sales]) * 2",
        ext_expr="SUM(Sales[Amount]) * 2",
    )

    cli_diff = read_program_json(command_line_path, "diff", before_dir, after_dir)
    assert cli_diff == diff_artifacts(library, before_dir, after_dir)
    assert cli_diff["changes"] == [
        {
            "kind": "modified",
            "object_type": "measure",
            "object_name": "Sales[ThinKPI]",
            "path": "report/extensions/tables/Sales/measures/ThinKPI",
            "changed_properties": ["expression"],
        },
        {
            "kind": "modified",
            "object_type": "visual",
            "object_name": "v1",
            "path": "report/pages/p1/visuals/v1",
            "changed_properties": ["image_path", "text_preview", "z", "calculations"],
        },
    ]
