"""Differential and external-judge tests for lossless PBIR report rewriting across CLI, C ABI and Wasm."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from cabi_harness import (
    BloodPbiError,
    BloodPbiLibrary,
    audit_artifact,
    rewrite_pbir_json,
    serialize_project_files,
)
from test_external_judges import (
    read_program_json,
    run_program,
    run_webassembly_host,
)

TINY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def decode_virtual_file_entries(entries: list[dict[str, Any]]) -> dict[str, bytes]:
    """Converts a JSON virtual file list into a path-to-bytes mapping.

    Args:
        entries: Decoded JSON list of virtual file entries using text or base64 keys.
    """
    result: dict[str, bytes] = {}
    for entry in entries:
        if "text" in entry:
            result[entry["path"]] = entry["text"].encode("utf-8")
        else:
            result[entry["path"]] = base64.b64decode(entry["base64"])
    return result


def build_migration_project(root_directory: Path) -> tuple[Path, Path, Path, Path]:
    """Creates a .pbip project with a Gold semantic model and a legacy PBIR report needing rewrites.

    Args:
        root_directory: Temporary directory where the project is written.
    """
    project_file = root_directory / "Migration.pbip"
    report_directory = root_directory / "Migration.Report"
    legacy_model_directory = root_directory / "Legacy.SemanticModel"
    gold_model_directory = root_directory / "Gold.SemanticModel"

    (report_directory / "definition" / "pages" / "page_sales" / "visuals" / "vis_main").mkdir(parents=True)
    (report_directory / "definition" / "pages" / "page_static").mkdir(parents=True)
    (report_directory / "definition" / "bookmarks").mkdir(parents=True)
    (report_directory / "StaticResources" / "RegisteredResources").mkdir(parents=True)
    (gold_model_directory / "definition" / "tables").mkdir(parents=True)
    (legacy_model_directory / "definition" / "tables").mkdir(parents=True)

    project_file.write_text(
        json.dumps({"version": "1.0", "artifacts": [{"report": {"path": "Migration.Report"}}]}, indent=2),
        encoding="utf-8",
    )
    (report_directory / ".platform").write_text(
        '{"$schema":"https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json","metadata":{"type":"Report","displayName":"Migration"}}',
        encoding="utf-8",
    )
    (report_directory / "definition.pbir").write_text(
        json.dumps(
            {
                "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definitionProperties/2.0.0/schema.json",
                "version": "4.0",
                "datasetReference": {"byPath": {"path": "../Legacy.SemanticModel"}},
            }
        ),
        encoding="utf-8",
    )
    (report_directory / "definition" / "version.json").write_text('  {"version":"2.0.0"}  ', encoding="utf-8")
    (report_directory / "definition" / "pages" / "pages.json").write_text(
        json.dumps({"pageOrder": ["page_sales", "page_static"]}),
        encoding="utf-8",
    )
    (report_directory / "StaticResources" / "RegisteredResources" / "logo.png").write_bytes(TINY_PNG_BYTES)

    report_json = {
        "customReportMetadata": {"owner": "analytics", "preserved": True},
        "filterConfig": {
            "filters": [
                {
                    "name": "report_filter",
                    "field": {
                        "Column": {
                            "Expression": {"SourceRef": {"Entity": "LegacyCust"}},
                            "Property": "CustName",
                        }
                    },
                    "filter": {
                        "Version": 2,
                        "From": [{"Name": "c", "Entity": "LegacyCust", "Type": 0}],
                        "Where": [
                            {
                                "Condition": {
                                    "In": {
                                        "Expressions": [
                                            {
                                                "Column": {
                                                    "Expression": {"SourceRef": {"Source": "c"}},
                                                    "Property": "CustName",
                                                }
                                            }
                                        ],
                                        "Values": [[{"Literal": {"Value": "'Contoso'"}}]],
                                    }
                                }
                            }
                        ],
                    },
                }
            ]
        },
    }
    (report_directory / "definition" / "report.json").write_text(json.dumps(report_json), encoding="utf-8")

    (report_directory / "definition" / "pages" / "page_sales" / "page.json").write_text(
        json.dumps({"name": "page_sales", "displayName": "Sales", "width": 1280, "height": 720}),
        encoding="utf-8",
    )
    (report_directory / "definition" / "pages" / "page_static" / "page.json").write_text(
        '{"name":"page_static","displayName":"Static","width":1280,"height":720}',
        encoding="utf-8",
    )

    visual_json = {
        "name": "vis_main",
        "customVisualExtension": {"keepKey": [1, 2, 3]},
        "position": {"x": 10, "y": 20, "width": 600, "height": 400},
        "visual": {
            "visualType": "clusteredColumnChart",
            "query": {
                "queryState": {
                    "Category": {
                        "projections": [
                            {
                                "field": {
                                    "HierarchyLevel": {
                                        "Expression": {
                                            "Hierarchy": {
                                                "Expression": {"SourceRef": {"Entity": "LegacyDate"}},
                                                "Hierarchy": "CalHier",
                                            }
                                        },
                                        "Level": "Year",
                                    }
                                },
                                "queryRef": "LegacyDate.CalHier.Year",
                                "nativeQueryRef": "Year",
                            }
                        ]
                    },
                    "Y": {
                        "projections": [
                            {
                                "field": {
                                    "Measure": {
                                        "Expression": {"SourceRef": {"Entity": "LegacySales"}},
                                        "Property": "TotAmt",
                                    }
                                },
                                "queryRef": "LegacySales.TotAmt",
                                "nativeQueryRef": "TotAmt",
                                "displayName": "Board Revenue",
                            },
                            {
                                "field": {
                                    "Aggregation": {
                                        "Expression": {
                                            "Column": {
                                                "Expression": {"SourceRef": {"Entity": "LegacySales"}},
                                                "Property": "Amt",
                                            }
                                        },
                                        "Function": 0,
                                    }
                                },
                                "queryRef": "Sum(LegacySales.Amt)",
                                "nativeQueryRef": "Amt",
                            },
                            {
                                "field": {
                                    "Measure": {
                                        "Expression": {"SourceRef": {"Entity": "LegacySales"}},
                                        "Property": "ThinMargin",
                                    }
                                },
                                "queryRef": "LegacySales.ThinMargin",
                                "nativeQueryRef": "ThinMargin",
                            },
                            {
                                "field": {
                                    "NativeVisualCalculation": {
                                        "Language": "dax",
                                        "Expression": [
                                            "// keep LegacySales[Amt] comment",
                                            "RUNNINGSUM([TotAmt]) + [VisualDelta] + CALCULATE(SUM(LegacySales[Amt]), ALL(LegacyCust))",
                                        ],
                                        "Name": "RunningSales",
                                    }
                                }
                            },
                        ]
                    },
                },
                "sortDefinition": {
                    "sort": [
                        {
                            "field": {"SelectRef": {"ExpressionName": "LegacySales.TotAmt"}},
                            "direction": "Descending",
                        }
                    ]
                },
            },
            "objects": {
                "columnWidth": [
                    {
                        "properties": {"value": {"expr": {"Literal": {"Value": "140D"}}}},
                        "selector": {"metadata": "Sum(LegacySales.Amt)"},
                    }
                ]
            },
        },
        "filterConfig": {
            "filters": [
                {
                    "name": "split_filter",
                    "field": {
                        "Column": {
                            "Expression": {"SourceRef": {"Entity": "LegacySales"}},
                            "Property": "OrderDt",
                        }
                    },
                    "filter": {
                        "Version": 2,
                        "From": [{"Name": "s", "Entity": "LegacySales", "Type": 0}],
                        "Where": [
                            {
                                "Condition": {
                                    "And": {
                                        "Left": {
                                            "Column": {
                                                "Expression": {"SourceRef": {"Source": "s"}},
                                                "Property": "OrderDt",
                                            }
                                        },
                                        "Right": {
                                            "Measure": {
                                                "Expression": {"SourceRef": {"Source": "s"}},
                                                "Property": "TotAmt",
                                            }
                                        },
                                    }
                                }
                            }
                        ],
                    },
                }
            ]
        },
    }
    (report_directory / "definition" / "pages" / "page_sales" / "visuals" / "vis_main" / "visual.json").write_text(
        json.dumps(visual_json),
        encoding="utf-8",
    )

    bookmark_json = {
        "name": "bm_sales",
        "displayName": "Sales Focus",
        "explorationState": {
            "sections": {
                "page_sales": {
                    "visualContainers": {
                        "vis_main": {
                            "singleVisual": {
                                "projections": {
                                    "Y": [{"queryRef": "LegacySales.TotAmt"}],
                                },
                                "prototypeQuery": {
                                    "Version": 2,
                                    "From": [{"Name": "s", "Entity": "LegacySales", "Type": 0}],
                                    "Select": [
                                        {
                                            "Measure": {
                                                "Expression": {"SourceRef": {"Source": "s"}},
                                                "Property": "TotAmt",
                                            },
                                            "Name": "LegacySales.TotAmt",
                                            "NativeReferenceName": "TotAmt",
                                        }
                                    ],
                                },
                                "objects": {
                                    "dataPoint": [
                                        {
                                            "properties": {
                                                "fill": {
                                                    "expr": {
                                                        "SelectRef": {"ExpressionName": "LegacySales.TotAmt"}
                                                    }
                                                }
                                            },
                                            "selector": {"metadata": "LegacySales.TotAmt"},
                                        }
                                    ]
                                },
                            }
                        }
                    }
                }
            }
        },
    }
    (report_directory / "definition" / "bookmarks" / "bm_sales.bookmark.json").write_text(
        json.dumps(bookmark_json),
        encoding="utf-8",
    )

    extensions_json = {
        "entities": [
            {
                "name": "LegacySales",
                "measures": [
                    {
                        "name": "ThinMargin",
                        "expression": [
                            "-- keep LegacySales[Amt] line comment",
                            "/* keep ALL(LegacyCust) block comment */",
                            'VAR Label = "LegacySales[Amt] [TotAmt]"',
                            "RETURN",
                            "DIVIDE([TotAmt], CALCULATE(SUM(LegacySales[Amt]), ALL(LegacyCust)))",
                        ],
                        "formatStringDefinition": {
                            "expression": 'IF([TotAmt] > 0, "$#,0", "0")',
                        },
                    }
                ],
            }
        ]
    }
    (report_directory / "definition" / "reportExtensions.json").write_text(
        json.dumps(extensions_json),
        encoding="utf-8",
    )

    gold_bim = {
        "name": "Gold",
        "compatibilityLevel": 1567,
        "model": {
            "tables": [
                {
                    "name": "FactSales",
                    "columns": [
                        {"name": "Amount", "dataType": "decimal", "sourceColumn": "Amount"},
                        {"name": "OrderDate", "dataType": "dateTime", "sourceColumn": "OrderDate"},
                    ],
                    "partitions": [
                        {
                            "name": "FactSales",
                            "mode": "import",
                            "source": {"type": "m", "expression": "let Source = #table({}, {}) in Source"},
                        }
                    ],
                },
                {
                    "name": "Customer",
                    "columns": [
                        {"name": "Customer Name", "dataType": "string", "sourceColumn": "CustomerName"},
                    ],
                    "partitions": [
                        {
                            "name": "Customer",
                            "mode": "import",
                            "source": {"type": "m", "expression": "let Source = #table({}, {}) in Source"},
                        }
                    ],
                },
                {
                    "name": "DimDate",
                    "columns": [
                        {"name": "Year", "dataType": "int64", "sourceColumn": "Year"},
                    ],
                    "hierarchies": [
                        {
                            "name": "Calendar",
                            "levels": [{"name": "Year", "ordinal": 0, "column": "Year"}],
                        }
                    ],
                    "partitions": [
                        {
                            "name": "DimDate",
                            "mode": "import",
                            "source": {"type": "m", "expression": "let Source = #table({}, {}) in Source"},
                        }
                    ],
                },
                {
                    "name": "KeyMeasures",
                    "columns": [],
                    "measures": [
                        {"name": "Total Sales", "expression": "SUM(FactSales[Amount])"},
                    ],
                    "partitions": [
                        {
                            "name": "KeyMeasures",
                            "mode": "import",
                            "source": {"type": "m", "expression": "let Source = #table({}, {}) in Source"},
                        }
                    ],
                },
            ]
        },
    }
    (gold_model_directory / "model.bim").write_text(json.dumps(gold_bim), encoding="utf-8")
    (legacy_model_directory / "model.bim").write_text(json.dumps(gold_bim), encoding="utf-8")

    return project_file, report_directory, gold_model_directory, legacy_model_directory


def build_migration_map() -> dict[str, Any]:
    """Builds the rewrite map migrating legacy report names to Gold semantic model names."""
    return {
        "tables": {
            "LegacySales": "FactSales",
            "LegacyCust": "Customer",
            "LegacyDate": "DimDate",
        },
        "fields": [
            {
                "kind": "column",
                "from_table": "LegacySales",
                "from_name": "Amt",
                "to_name": "Amount",
            },
            {
                "kind": "column",
                "from_table": "LegacySales",
                "from_name": "OrderDt",
                "to_name": "OrderDate",
            },
            {
                "kind": "column",
                "from_table": "LegacyCust",
                "from_name": "CustName",
                "to_name": "Customer Name",
            },
            {
                "kind": "measure",
                "from_table": "LegacySales",
                "from_name": "TotAmt",
                "to_table": "KeyMeasures",
                "to_name": "Total Sales",
            },
            {
                "kind": "measure",
                "from_table": "LegacySales",
                "from_name": "ThinMargin",
                "to_table": "KeyMeasures",
                "to_name": "Thin Margin",
            },
            {
                "kind": "hierarchyLevel",
                "from_table": "LegacyDate",
                "from_name": "CalHier",
                "to_name": "Calendar",
            },
        ],
        "dataset_reference": {
            "by_path": "../Gold.SemanticModel",
        },
    }


def test_end_to_end_migration_rewrites_report_to_zero_audit_findings(
    library: BloodPbiLibrary,
    command_line_path: Path,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """Rewriting a broken legacy PBIR report yields zero audit findings and matches across CLI, C ABI and Wasm.

    Args:
        library: Open C11 shared library.
        command_line_path: Compiled CLI binary path.
        webassembly_path: Compiled freestanding WebAssembly module path.
        tmp_path: Pytest temporary directory.
    """
    project_file, report_directory, _gold_model, _legacy_model = build_migration_project(tmp_path)
    rewrite_map = build_migration_map()
    map_path = tmp_path / "rewrite_map.json"
    map_bytes = json.dumps(rewrite_map, indent=2).encode("utf-8")
    map_path.write_bytes(map_bytes)

    before_audit = audit_artifact(library, project_file)
    before_rules = {finding["rule_id"] for finding in before_audit["findings"]}
    assert "broken-visual-ref" in before_rules
    assert "broken-dax-ref" in before_rules
    assert before_audit["counts"]["errors"] > 0

    report_files = sorted(path for path in report_directory.rglob("*") if path.is_file())
    files_json_bytes = serialize_project_files(report_directory, report_files)
    files_json_path = tmp_path / "report_files.json"
    files_json_path.write_bytes(files_json_bytes)

    cabi_entries = rewrite_pbir_json(library, files_json_bytes, map_bytes)
    cabi_files = decode_virtual_file_entries(cabi_entries)

    wasm_result = run_webassembly_host(webassembly_path, files_json_path, "--rewrite-pbir", str(map_path))
    assert wasm_result.returncode == 0, wasm_result.stderr
    wasm_entries = json.loads(wasm_result.stdout)
    assert wasm_entries == cabi_entries

    out_directory = tmp_path / "Rewritten.Report"
    cli_out = run_program(
        command_line_path,
        "rewrite-report",
        "--map",
        map_path,
        "--out-dir",
        out_directory,
        project_file,
    )
    assert cli_out.returncode == 0, cli_out.stderr

    cli_files = {
        path.relative_to(out_directory).as_posix(): path.read_bytes()
        for path in sorted(out_directory.rglob("*"))
        if path.is_file()
    }
    assert cli_files == cabi_files

    assert cli_files["StaticResources/RegisteredResources/logo.png"] == TINY_PNG_BYTES
    assert cli_files["definition/version.json"] == b'  {"version":"2.0.0"}  '
    assert (
        cli_files["definition/pages/page_static/page.json"]
        == b'{"name":"page_static","displayName":"Static","width":1280,"height":720}'
    )

    visual_doc = json.loads(cli_files["definition/pages/page_sales/visuals/vis_main/visual.json"])
    assert visual_doc["customVisualExtension"] == {"keepKey": [1, 2, 3]}
    y_projections = visual_doc["visual"]["query"]["queryState"]["Y"]["projections"]
    assert y_projections[0]["queryRef"] == "KeyMeasures.Total Sales"
    assert y_projections[0]["nativeQueryRef"] == "Total Sales"
    assert y_projections[0]["displayName"] == "Board Revenue"
    assert y_projections[1]["queryRef"] == "Sum(FactSales.Amount)"
    assert y_projections[1]["nativeQueryRef"] == "Amount"
    assert y_projections[2]["queryRef"] == "KeyMeasures.Thin Margin"
    assert y_projections[2]["nativeQueryRef"] == "Thin Margin"
    assert y_projections[3]["field"]["NativeVisualCalculation"]["Expression"] == [
        "// keep LegacySales[Amt] comment",
        "RUNNINGSUM([Total Sales]) + [VisualDelta] + CALCULATE(SUM(FactSales[Amount]), ALL(Customer))",
    ]
    assert visual_doc["visual"]["query"]["sortDefinition"]["sort"][0]["field"]["SelectRef"] == {
        "ExpressionName": "KeyMeasures.Total Sales"
    }
    assert visual_doc["visual"]["objects"]["columnWidth"][0]["selector"]["metadata"] == "Sum(FactSales.Amount)"

    split_filter = visual_doc["filterConfig"]["filters"][0]["filter"]
    assert split_filter["From"] == [
        {"Name": "s", "Entity": "FactSales", "Type": 0},
        {"Name": "k", "Entity": "KeyMeasures", "Type": 0},
    ]
    split_condition = split_filter["Where"][0]["Condition"]["And"]
    assert split_condition["Left"]["Column"]["Expression"]["SourceRef"] == {"Source": "s"}
    assert split_condition["Left"]["Column"]["Property"] == "OrderDate"
    assert split_condition["Right"]["Measure"]["Expression"]["SourceRef"] == {"Source": "k"}
    assert split_condition["Right"]["Measure"]["Property"] == "Total Sales"

    extensions_doc = json.loads(cli_files["definition/reportExtensions.json"])
    assert len(extensions_doc["entities"]) == 1
    assert extensions_doc["entities"][0]["name"] == "KeyMeasures"
    ext_measure = extensions_doc["entities"][0]["measures"][0]
    assert ext_measure["name"] == "Thin Margin"
    assert ext_measure["expression"] == [
        "-- keep LegacySales[Amt] line comment",
        "/* keep ALL(LegacyCust) block comment */",
        'VAR Label = "LegacySales[Amt] [TotAmt]"',
        "RETURN",
        "DIVIDE([Total Sales], CALCULATE(SUM(FactSales[Amount]), ALL(Customer)))",
    ]
    assert ext_measure["formatStringDefinition"]["expression"] == 'IF([Total Sales] > 0, "$#,0", "0")'

    pbir_doc = json.loads(cli_files["definition.pbir"])
    assert pbir_doc["$schema"].endswith("/schema.json")
    assert pbir_doc["datasetReference"] == {"byPath": {"path": "../Gold.SemanticModel"}}

    cli_in_place = run_program(
        command_line_path,
        "rewrite-report",
        "--map",
        map_path,
        "--in-place",
        project_file,
    )
    assert cli_in_place.returncode == 0, cli_in_place.stderr
    modified_first = [line for line in cli_in_place.stdout.decode("utf-8").splitlines() if line]
    assert len(modified_first) == 5

    cli_second = run_program(
        command_line_path,
        "rewrite-report",
        "--map",
        map_path,
        "--in-place",
        project_file,
    )
    assert cli_second.returncode == 0, cli_second.stderr
    assert cli_second.stdout == b""

    after_audit_cli = read_program_json(command_line_path, "audit", project_file)
    after_audit_cabi = audit_artifact(library, project_file)
    assert after_audit_cli == after_audit_cabi
    assert after_audit_cli["counts"]["errors"] == 0
    assert after_audit_cli["counts"]["warnings"] == 0
    assert after_audit_cli["findings"] == []


def test_by_connection_relocated_measure_and_error_guards(
    library: BloodPbiLibrary,
    command_line_path: Path,
    tmp_path: Path,
) -> None:
    """Verifies byConnection rewrites, relocated-measure cleanup, and fail-closed CLI and C ABI errors.

    Args:
        library: Open C11 shared library.
        command_line_path: Compiled CLI binary path.
        tmp_path: Pytest temporary directory.
    """
    project_file, report_directory, gold_model, _legacy_model = build_migration_project(tmp_path)
    (report_directory / "definition.pbir").write_text(
        json.dumps(
            {
                "version": "4.0",
                "datasetReference": {"byPath": {"path": "../Gold.SemanticModel"}},
            }
        ),
        encoding="utf-8",
    )
    relocated_visual = {
        "name": "vis_main",
        "position": {"x": 0, "y": 0, "width": 300, "height": 200},
        "visual": {
            "visualType": "card",
            "query": {
                "queryState": {
                    "Values": {
                        "projections": [
                            {
                                "field": {
                                    "Measure": {
                                        "Expression": {"SourceRef": {"Entity": "FactSales"}},
                                        "Property": "Total Sales",
                                    }
                                },
                                "queryRef": "FactSales.Total Sales",
                                "nativeQueryRef": "Total Sales",
                            }
                        ]
                    }
                }
            },
        },
    }
    (report_directory / "definition" / "pages" / "page_sales" / "visuals" / "vis_main" / "visual.json").write_text(
        json.dumps(relocated_visual),
        encoding="utf-8",
    )
    (report_directory / "definition" / "report.json").write_text("{}", encoding="utf-8")
    (report_directory / "definition" / "reportExtensions.json").unlink()
    (report_directory / "definition" / "bookmarks" / "bm_sales.bookmark.json").unlink()

    before_audit = audit_artifact(library, project_file)
    assert any(finding["rule_id"] == "relocated-measure-ref" for finding in before_audit["findings"])

    connection_string = "Data Source=powerbi://api.powerbi.com/v1.0/myorg/Gold;Initial Catalog=Gold"
    rewrite_map = {
        "fields": [
            {
                "kind": "measure",
                "from_table": "FactSales",
                "from_name": "Total Sales",
                "to_table": "KeyMeasures",
            }
        ],
        "dataset_reference": {
            "by_connection": {
                "connection_string": connection_string,
            }
        },
    }
    map_path = tmp_path / "conn_map.json"
    map_path.write_text(json.dumps(rewrite_map), encoding="utf-8")

    missing_mode = run_program(command_line_path, "rewrite-report", "--map", map_path, report_directory)
    assert missing_mode.returncode == 2
    both_modes = run_program(
        command_line_path,
        "rewrite-report",
        "--map",
        map_path,
        "--in-place",
        "--out-dir",
        tmp_path / "out",
        report_directory,
    )
    assert both_modes.returncode == 2

    out_dir = tmp_path / "Connected.Report"
    first_run = run_program(
        command_line_path,
        "rewrite-report",
        "--map",
        map_path,
        "--out-dir",
        out_dir,
        report_directory,
    )
    assert first_run.returncode == 0, first_run.stderr

    second_out = run_program(
        command_line_path,
        "rewrite-report",
        "--map",
        map_path,
        "--out-dir",
        out_dir,
        report_directory,
    )
    assert second_out.returncode == 2

    pbir_doc = json.loads((out_dir / "definition.pbir").read_text(encoding="utf-8"))
    assert pbir_doc["datasetReference"] == {"byConnection": {"connectionString": connection_string}}

    visual_doc = json.loads(
        (out_dir / "definition" / "pages" / "page_sales" / "visuals" / "vis_main" / "visual.json").read_text(
            encoding="utf-8"
        )
    )
    projection = visual_doc["visual"]["query"]["queryState"]["Values"]["projections"][0]
    assert projection["field"]["Measure"]["Expression"]["SourceRef"]["Entity"] == "KeyMeasures"
    assert projection["queryRef"] == "KeyMeasures.Total Sales"

    with pytest.raises(BloodPbiError) as bad_map_error:
        library.rewrite_pbir_json(b"[]", b'{"unknown_key": 1}')
    assert bad_map_error.value.return_code == -1

    with pytest.raises(BloodPbiError) as missing_report_error:
        library.rewrite_pbir_json(b'[{"path":"a.txt","text":"hi"}]', b"{}")
    assert missing_report_error.value.return_code == -2

    assert gold_model.is_dir()
