"""Differential and external-judge tests for Power BI Paginated Reports (.rdl)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as element_tree
from pathlib import Path
from typing import Any

import duckdb
import polars
import pytest
from cabi_harness import (
    CATALOG_TABLE_NAMES,
    BloodPbiLibrary,
    audit_artifact,
    diff_artifacts,
    export_catalog,
    extract_expressions,
    inspect_artifact,
)
from test_external_judges import (
    read_program_json,
    run_program,
    run_webassembly_host,
)

UNIT_FACTORS: dict[str, float] = {
    "in": 96.0,
    "cm": 96.0 / 2.54,
    "mm": 96.0 / 25.4,
    "pt": 96.0 / 72.0,
    "pc": 16.0,
    "px": 1.0,
    "": 1.0,
}

LENGTH_PATTERN = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z]*)\s*$")


def strip_xml_namespace(tag: str) -> str:
    """Returns the local name of an ElementTree tag without its Clark namespace prefix.

    Args:
        tag: ElementTree tag string such as '{uri}Tablix'.
    """
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def oracle_length_pixels(raw_value: str | None) -> float:
    """Converts an RDL physical length string to pixels independently in Python.

    Args:
        raw_value: Length literal such as '2.54cm', '72pt', '6pc', '25.4mm', or '1in'.
    """
    if not raw_value:
        return 0.0
    matched = LENGTH_PATTERN.match(raw_value)
    if matched is None:
        return 0.0
    magnitude = float(matched.group(1))
    unit = matched.group(2).lower()
    return magnitude * UNIT_FACTORS.get(unit, 0.0)


def direct_child_text(element: element_tree.Element, local_name: str) -> str:
    """Reads text of the first direct child matching a local XML element name.

    Args:
        element: Parent XML element.
        local_name: Target child local tag name.
    """
    for child in element:
        if strip_xml_namespace(child.tag) == local_name:
            return (child.text or "").strip()
    return ""


def independent_rdl_geometry_oracle(
    xml_text: str,
) -> tuple[list[tuple[str, float, float]], dict[tuple[str, str], tuple[float, float, float, float, float, float, bool]]]:
    """Parses RDL sections and nested Rectangle visuals independently using ElementTree.

    Args:
        xml_text: Full XML text of an RDL 2008, 2010, or 2016 report.
    """
    root = element_tree.fromstring(xml_text)
    section_elements: list[element_tree.Element] = []
    for child in root:
        if strip_xml_namespace(child.tag) == "ReportSections":
            for section in child:
                if strip_xml_namespace(section.tag) == "ReportSection":
                    section_elements.append(section)
    if not section_elements:
        section_elements.append(root)

    pages: list[tuple[str, float, float]] = []
    visuals: dict[tuple[str, str], tuple[float, float, float, float, float, float, bool]] = {}

    def walk_report_items(
        page_identifier: str,
        container: element_tree.Element,
        offset_x: float,
        offset_y: float,
        parent_hidden: bool,
    ) -> None:
        """Walks ReportItems recursively across Rectangles to compute absolute page coordinates.

        Args:
            page_identifier: Generated section page identifier.
            container: ReportItems XML element.
            offset_x: Accumulated horizontal offset from enclosing Rectangles.
            offset_y: Accumulated vertical offset from enclosing Rectangles.
            parent_hidden: Whether any enclosing Rectangle is statically hidden.
        """
        for item in container:
            item_tag = strip_xml_namespace(item.tag)
            item_name = (item.attrib.get("Name") or "").strip()
            local_x = oracle_length_pixels(direct_child_text(item, "Left"))
            local_y = oracle_length_pixels(direct_child_text(item, "Top"))
            width = oracle_length_pixels(direct_child_text(item, "Width"))
            height = oracle_length_pixels(direct_child_text(item, "Height"))
            own_hidden = False
            for item_child in item:
                if strip_xml_namespace(item_child.tag) == "Visibility":
                    hidden_text = direct_child_text(item_child, "Hidden")
                    own_hidden = hidden_text.lower() == "true"

            page_x = offset_x + local_x
            page_y = offset_y + local_y
            effective_hidden = parent_hidden or own_hidden
            visuals[(page_identifier, item_name)] = (
                local_x,
                local_y,
                page_x,
                page_y,
                width,
                height,
                effective_hidden,
            )

            if item_tag == "Rectangle":
                for item_child in item:
                    if strip_xml_namespace(item_child.tag) == "ReportItems":
                        walk_report_items(page_identifier, item_child, page_x, page_y, effective_hidden)

    for index, section in enumerate(section_elements):
        page_identifier = f"Section{index + 1}"
        page_width = 0.0
        page_height = 0.0
        section_width = oracle_length_pixels(direct_child_text(section, "Width"))
        body_height = 0.0
        body_element: element_tree.Element | None = None

        for child in section:
            child_tag = strip_xml_namespace(child.tag)
            if child_tag == "Page":
                page_width = oracle_length_pixels(direct_child_text(child, "PageWidth"))
                page_height = oracle_length_pixels(direct_child_text(child, "PageHeight"))
            elif child_tag == "Body":
                body_element = child
                body_height = oracle_length_pixels(direct_child_text(child, "Height"))

        resolved_width = page_width if page_width > 0.0 else section_width
        resolved_height = page_height if page_height > 0.0 else body_height
        pages.append((page_identifier, resolved_width, resolved_height))

        if body_element is not None:
            for child in body_element:
                if strip_xml_namespace(child.tag) == "ReportItems":
                    walk_report_items(page_identifier, child, 0.0, 0.0, False)

    return pages, visuals


def build_rdl_2016_report(include_broken_ref: bool = True, extra_column: bool = False) -> str:
    """Builds a comprehensive RDL 2016 report covering SQL, DAX, MDX, StoredProc, Lookup, and nested Rectangles.

    Args:
        include_broken_ref: Whether to include a visual expression referencing a missing dataset column.
        extra_column: Whether to include an additional column in SalesDS for diff testing.
    """
    broken_box = (
        """
          <Textbox Name="BrokenBox">
            <Left>0.5in</Left>
            <Top>4.5in</Top>
            <Width>2in</Width>
            <Height>0.5in</Height>
            <Paragraphs>
              <Paragraph>
                <TextRuns>
                  <TextRun>
                    <Value>=Sum(Fields!MissingMetric.Value, "SalesDS")</Value>
                  </TextRun>
                </TextRuns>
              </Paragraph>
            </Paragraphs>
          </Textbox>"""
        if include_broken_ref
        else ""
    )
    extra_field = (
        """
        <Field Name="Discount">
          <DataField>Discount</DataField>
          <rd:TypeName>System.Decimal</rd:TypeName>
        </Field>"""
        if extra_column
        else ""
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Report xmlns="http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition"
        xmlns:rd="http://schemas.microsoft.com/SQLServer/reporting/reportdesigner">
  <DataSources>
    <DataSource Name="SqlDW">
      <ConnectionProperties>
        <DataProvider>SQL</DataProvider>
        <ConnectString>Data Source=warehouse.local;Initial Catalog=Sales</ConnectString>
      </ConnectionProperties>
    </DataSource>
    <DataSource Name="PowerBIModel">
      <ConnectionProperties>
        <DataProvider>PBIDATASET</DataProvider>
        <ConnectString>Data Source=pbiazure://api.powerbi.com</ConnectString>
      </ConnectionProperties>
    </DataSource>
  </DataSources>
  <DataSets>
    <DataSet Name="SalesDS">
      <Query>
        <DataSourceName>SqlDW</DataSourceName>
        <CommandText>SELECT OrderID, RegionID, UnitPrice, Quantity, Amount, UnusedNotes FROM dbo.Sales</CommandText>
      </Query>
      <Fields>
        <Field Name="OrderID">
          <DataField>OrderID</DataField>
          <rd:TypeName>System.Int64</rd:TypeName>
        </Field>
        <Field Name="RegionID">
          <DataField>RegionID</DataField>
          <rd:TypeName>System.Int32</rd:TypeName>
        </Field>
        <Field Name="UnitPrice">
          <DataField>UnitPrice</DataField>
          <rd:TypeName>System.Decimal</rd:TypeName>
        </Field>
        <Field Name="Quantity">
          <DataField>Quantity</DataField>
          <rd:TypeName>System.Int32</rd:TypeName>
        </Field>
        <Field Name="Amount">
          <DataField>Amount</DataField>
          <rd:TypeName>System.Decimal</rd:TypeName>
        </Field>
        <Field Name="ExtendedPrice">
          <Value>=Fields!UnitPrice.Value * Fields("Quantity").Value</Value>
          <rd:TypeName>System.Decimal</rd:TypeName>
        </Field>
        <Field Name="UnusedNotes">
          <DataField>UnusedNotes</DataField>
          <rd:TypeName>System.String</rd:TypeName>
        </Field>{extra_field}
      </Fields>
    </DataSet>
    <DataSet Name="LookupDS">
      <Query>
        <DataSourceName>PowerBIModel</DataSourceName>
        <CommandText>EVALUATE SUMMARIZECOLUMNS(Region[ID], Region[RegionName])</CommandText>
      </Query>
      <Fields>
        <Field Name="ID">
          <DataField>Region[ID]</DataField>
          <rd:TypeName>System.Int32</rd:TypeName>
        </Field>
        <Field Name="RegionName">
          <DataField>Region[RegionName]</DataField>
          <rd:TypeName>System.String</rd:TypeName>
        </Field>
      </Fields>
    </DataSet>
    <DataSet Name="MdxDS">
      <Query>
        <DataSourceName>PowerBIModel</DataSourceName>
        <CommandText>SELECT {{[Measures].[NetRevenue]}} ON COLUMNS, {{[Date].[Year].Members}} ON ROWS FROM [Model]</CommandText>
      </Query>
      <Fields>
        <Field Name="NetRevenue">
          <DataField>NetRevenue</DataField>
          <rd:TypeName>System.Decimal</rd:TypeName>
        </Field>
      </Fields>
    </DataSet>
    <DataSet Name="PeriodParamDS">
      <Query>
        <DataSourceName>SqlDW</DataSourceName>
        <CommandType>StoredProcedure</CommandType>
        <CommandText>dbo.usp_GetFiscalPeriods</CommandText>
      </Query>
      <Fields>
        <Field Name="PeriodCode">
          <DataField>PeriodCode</DataField>
          <rd:TypeName>System.String</rd:TypeName>
        </Field>
        <Field Name="PeriodName">
          <DataField>PeriodName</DataField>
          <rd:TypeName>System.String</rd:TypeName>
        </Field>
      </Fields>
    </DataSet>
  </DataSets>
  <ReportParameters>
    <ReportParameter Name="FiscalPeriod">
      <ValidValues>
        <DataSetReference>
          <DataSetName>PeriodParamDS</DataSetName>
          <ValueField>PeriodCode</ValueField>
          <LabelField>PeriodName</LabelField>
        </DataSetReference>
      </ValidValues>
    </ReportParameter>
  </ReportParameters>
  <ReportSections>
    <ReportSection>
      <Body>
        <Height>6in</Height>
        <ReportItems>
          <Textbox Name="UnitSample">
            <Left>2.54cm</Left>
            <Top>25.4mm</Top>
            <Width>72pt</Width>
            <Height>6pc</Height>
            <Paragraphs>
              <Paragraph>
                <TextRuns>
                  <TextRun>
                    <Value>=Sum(Fields!Amount.Value, "SalesDS")</Value>
                  </TextRun>
                </TextRuns>
              </Paragraph>
            </Paragraphs>
          </Textbox>
          <Rectangle Name="OuterPanel">
            <Left>1in</Left>
            <Top>0.5in</Top>
            <Width>6in</Width>
            <Height>4in</Height>
            <Visibility>
              <Hidden>true</Hidden>
            </Visibility>
            <ReportItems>
              <Rectangle Name="InnerPanel">
                <Left>0.5in</Left>
                <Top>2.54cm</Top>
                <Width>5in</Width>
                <Height>3in</Height>
                <ReportItems>
                  <Tablix Name="OrderGrid">
                    <DataSetName>SalesDS</DataSetName>
                    <Left>36pt</Left>
                    <Top>3pc</Top>
                    <Width>4in</Width>
                    <Height>2in</Height>
                    <Filters>
                      <Filter>
                        <FilterExpression>=Fields!OrderID.Value</FilterExpression>
                      </Filter>
                    </Filters>
                    <SortExpressions>
                      <SortExpression>
                        <Value>=Fields!ExtendedPrice.Value</Value>
                      </SortExpression>
                    </SortExpressions>
                    <TablixBody>
                      <TablixRows>
                        <TablixRow>
                          <TablixCells>
                            <TablixCell>
                              <CellContents>
                                <Textbox Name="GridRegionCell">
                                  <Paragraphs>
                                    <Paragraph>
                                      <TextRuns>
                                        <TextRun>
                                          <Value>=Lookup(Fields!RegionID.Value, Fields!ID.Value, Fields!RegionName.Value, "LookupDS")</Value>
                                        </TextRun>
                                      </TextRuns>
                                    </Paragraph>
                                  </Paragraphs>
                                </Textbox>
                              </CellContents>
                            </TablixCell>
                          </TablixCells>
                        </TablixRow>
                      </TablixRows>
                    </TablixBody>
                  </Tablix>
                </ReportItems>
              </Rectangle>
            </ReportItems>
          </Rectangle>
          <Chart Name="RevenueChart">
            <DataSetName>MdxDS</DataSetName>
            <Left>0.25in</Left>
            <Top>5in</Top>
            <Width>3in</Width>
            <Height>1in</Height>
            <ChartTitles>
              <ChartTitle Name="MainTitle">
                <Caption>Net Revenue</Caption>
              </ChartTitle>
            </ChartTitles>
            <ChartData>
              <ChartSeriesCollection>
                <ChartSeries Name="RevSeries">
                  <ChartDataPoints>
                    <ChartDataPoint>
                      <ChartDataPointValues>
                        <Y>=Fields!NetRevenue.Value</Y>
                      </ChartDataPointValues>
                    </ChartDataPoint>
                  </ChartDataPoints>
                </ChartSeries>
              </ChartSeriesCollection>
            </ChartData>
          </Chart>{broken_box}
        </ReportItems>
      </Body>
      <Width>8.5in</Width>
      <Page>
        <PageWidth>8.5in</PageWidth>
        <PageHeight>11in</PageHeight>
      </Page>
    </ReportSection>
  </ReportSections>
</Report>
"""


def build_rdl_2008_report() -> str:
    """Builds an RDL 2008/01 report with root Body and Page elements."""
    return """<?xml version="1.0" encoding="utf-8"?>
<Report xmlns="http://schemas.microsoft.com/sqlserver/reporting/2008/01/reportdefinition"
        xmlns:rd="http://schemas.microsoft.com/SQLServer/reporting/reportdesigner">
  <DataSets>
    <DataSet Name="LegacyDS">
      <Query>
        <DataSourceName>SqlLegacy</DataSourceName>
        <CommandText>SELECT AccountName FROM dbo.Accounts</CommandText>
      </Query>
      <Fields>
        <Field Name="AccountName">
          <DataField>AccountName</DataField>
          <rd:TypeName>System.String</rd:TypeName>
        </Field>
      </Fields>
    </DataSet>
  </DataSets>
  <Body>
    <Height>3in</Height>
    <ReportItems>
      <Textbox Name="LegacyTitle">
        <Left>1in</Left>
        <Top>0.5in</Top>
        <Width>4in</Width>
        <Height>0.5in</Height>
        <Paragraphs>
          <Paragraph>
            <TextRuns>
              <TextRun>
                <Value>=Fields!AccountName.Value</Value>
              </TextRun>
            </TextRuns>
          </Paragraph>
        </Paragraphs>
      </Textbox>
    </ReportItems>
  </Body>
  <Width>6.5in</Width>
  <Page>
    <PageWidth>6.5in</PageWidth>
    <PageHeight>9in</PageHeight>
  </Page>
</Report>
"""


def build_rdl_2010_report() -> str:
    """Builds a prefixed RDL 2010/01 multi-section report."""
    return """<?xml version="1.0" encoding="utf-8"?>
<r:Report xmlns:r="http://schemas.microsoft.com/sqlserver/reporting/2010/01/reportdefinition"
          xmlns:rd="http://schemas.microsoft.com/SQLServer/reporting/reportdesigner">
  <r:DataSets>
    <r:DataSet Name="SummaryDS">
      <r:Query>
        <r:DataSourceName>DW</r:DataSourceName>
        <r:CommandText>SELECT Metric FROM dbo.Summary</r:CommandText>
      </r:Query>
      <r:Fields>
        <r:Field Name="Metric">
          <r:DataField>Metric</r:DataField>
          <rd:TypeName>System.Double</rd:TypeName>
        </r:Field>
      </r:Fields>
    </r:DataSet>
  </r:DataSets>
  <r:ReportSections>
    <r:ReportSection>
      <r:Body>
        <r:Height>2in</r:Height>
        <r:ReportItems>
          <r:Textbox Name="CoverTitle">
            <r:Left>0.5in</r:Left>
            <r:Top>0.5in</r:Top>
            <r:Width>3in</r:Width>
            <r:Height>0.5in</r:Height>
            <r:Paragraphs>
              <r:Paragraph>
                <r:TextRuns>
                  <r:TextRun>
                    <r:Value>Executive Cover</r:Value>
                  </r:TextRun>
                </r:TextRuns>
              </r:Paragraph>
            </r:Paragraphs>
          </r:Textbox>
        </r:ReportItems>
      </r:Body>
      <r:Width>8in</r:Width>
      <r:Page>
        <r:PageWidth>8in</r:PageWidth>
        <r:PageHeight>10in</r:PageHeight>
      </r:Page>
    </r:ReportSection>
    <r:ReportSection>
      <r:Body>
        <r:Height>4in</r:Height>
        <r:ReportItems>
          <r:Textbox Name="MetricValue">
            <r:Left>1in</r:Left>
            <r:Top>1in</r:Top>
            <r:Width>2in</r:Width>
            <r:Height>0.5in</r:Height>
            <r:Paragraphs>
              <r:Paragraph>
                <r:TextRuns>
                  <r:TextRun>
                    <r:Value>=Fields!Metric.Value</r:Value>
                  </r:TextRun>
                </r:TextRuns>
              </r:Paragraph>
            </r:Paragraphs>
          </r:Textbox>
        </r:ReportItems>
      </r:Body>
      <r:Width>8in</r:Width>
    </r:ReportSection>
  </r:ReportSections>
</r:Report>
"""


def test_rdl_2016_end_to_end_cli_cabi_catalog_parquet_duckdb_and_wasm(
    library: BloodPbiLibrary,
    command_line_path: Path,
    webassembly_path: Path,
    tmp_path: Path,
) -> None:
    """Verifies RDL 2016 decoding across CLI, C ABI, Parquet/DuckDB/Polars, and freestanding WebAssembly.

    Args:
        library: Open C11 shared library.
        command_line_path: Compiled CLI binary path.
        webassembly_path: Compiled freestanding WebAssembly module path.
        tmp_path: Temporary test directory.
    """
    xml_text = build_rdl_2016_report(include_broken_ref=True, extra_column=False)
    rdl_path = tmp_path / "QuarterlySales.rdl"
    rdl_path.write_text(xml_text, encoding="utf-8")

    inspected = inspect_artifact(library, rdl_path)
    cli_inspected = read_program_json(command_line_path, "inspect", rdl_path)
    assert cli_inspected == inspected
    assert inspected["kind"] == "rdl"
    assert inspected["report"]["name"] == "QuarterlySales"

    wasm_result = run_webassembly_host(webassembly_path, rdl_path)
    assert wasm_result.returncode == 0, wasm_result.stderr
    assert json.loads(wasm_result.stdout) == inspected

    oracle_pages, oracle_visuals = independent_rdl_geometry_oracle(xml_text)
    actual_pages = [
        (page["id"], page["width"], page["height"])
        for page in inspected["report"]["pages"]
    ]
    assert len(actual_pages) == len(oracle_pages)
    for actual_page, expected_page in zip(actual_pages, oracle_pages, strict=True):
        assert actual_page[0] == expected_page[0]
        assert actual_page[1] == pytest.approx(expected_page[1], abs=1e-9)
        assert actual_page[2] == pytest.approx(expected_page[2], abs=1e-9)

    for page in inspected["report"]["pages"]:
        for visual in page["visuals"]:
            expected = oracle_visuals[(page["id"], visual["id"])]
            assert visual["x"] == pytest.approx(expected[0], abs=1e-9)
            assert visual["y"] == pytest.approx(expected[1], abs=1e-9)
            assert visual["page_x"] == pytest.approx(expected[2], abs=1e-9)
            assert visual["page_y"] == pytest.approx(expected[3], abs=1e-9)
            assert visual["width"] == pytest.approx(expected[4], abs=1e-9)
            assert visual["height"] == pytest.approx(expected[5], abs=1e-9)
            assert visual["is_effectively_hidden"] == expected[6]

    expressions = extract_expressions(library, rdl_path)
    cli_expr_run = run_program(command_line_path, "expressions", rdl_path)
    assert cli_expr_run.returncode == 0, cli_expr_run.stderr
    cli_expressions = [json.loads(line) for line in cli_expr_run.stdout.decode("utf-8").splitlines() if line.strip()]
    assert cli_expressions == expressions

    language_by_table = {item["table"]: (item["source_lang"], item["mode"], item["kind"]) for item in expressions}
    assert language_by_table == {
        "SalesDS": ("tsql", "stmt", "nativeQuery"),
        "LookupDS": ("dax", "stmt", "nativeQuery"),
        "MdxDS": ("mdx", "stmt", "nativeQuery"),
    }
    assert "PeriodParamDS" not in language_by_table

    audited = audit_artifact(library, rdl_path)
    cli_audited = read_program_json(command_line_path, "audit", rdl_path)
    assert cli_audited == audited

    broken_refs = [finding for finding in audited["findings"] if finding["rule_id"] == "broken-visual-ref"]
    assert any("MissingMetric" in finding["object_name"] for finding in broken_refs)

    unused_columns = {
        finding["object_name"] for finding in audited["findings"] if finding["rule_id"] == "unused-column"
    }
    assert "SalesDS[UnusedNotes]" in unused_columns
    assert "SalesDS[UnitPrice]" not in unused_columns
    assert "SalesDS[Quantity]" not in unused_columns
    assert "SalesDS[ExtendedPrice]" not in unused_columns
    assert "SalesDS[Amount]" not in unused_columns
    assert "SalesDS[OrderID]" not in unused_columns
    assert "SalesDS[RegionID]" not in unused_columns
    assert "LookupDS[ID]" not in unused_columns
    assert "LookupDS[RegionName]" not in unused_columns
    assert "PeriodParamDS[PeriodCode]" not in unused_columns
    assert "PeriodParamDS[PeriodName]" not in unused_columns
    assert "MdxDS[NetRevenue]" not in unused_columns

    broken_dax = [finding for finding in audited["findings"] if finding["rule_id"] == "broken-dax-ref"]
    assert broken_dax == []

    catalog_dir = tmp_path / "catalog-parquet"
    export_run = run_program(
        command_line_path,
        "export-catalog",
        "--format",
        "parquet",
        "--out-dir",
        catalog_dir,
        rdl_path,
    )
    assert export_run.returncode == 0, export_run.stderr

    for table_name in CATALOG_TABLE_NAMES:
        assert (catalog_dir / f"{table_name}.parquet").is_file()

    partitions_dataframe = polars.read_parquet(catalog_dir / "partitions.parquet")
    assert set(partitions_dataframe["table_name"].to_list()) == {"SalesDS", "LookupDS", "MdxDS", "PeriodParamDS"}

    expressions_dataframe = polars.read_parquet(catalog_dir / "expressions.parquet")
    assert set(expressions_dataframe["table_name"].to_list()) == {"SalesDS", "LookupDS", "MdxDS"}

    connection = duckdb.connect()
    duckdb_visuals = connection.execute(
        f"SELECT visual_id, page_x, page_y, is_effectively_hidden FROM '{catalog_dir / 'visuals.parquet'}' "
        "WHERE visual_id = 'OrderGrid'"
    ).fetchall()
    assert len(duckdb_visuals) == 1
    visual_identifier, page_x, page_y, is_effectively_hidden = duckdb_visuals[0]
    assert visual_identifier == "OrderGrid"
    assert page_x == pytest.approx(96.0 + 48.0 + 48.0, abs=1e-9)
    assert page_y == pytest.approx(48.0 + 96.0 + 48.0, abs=1e-9)
    assert is_effectively_hidden is True

    field_refs_dataframe = polars.read_parquet(catalog_dir / "field_refs.parquet")
    ref_tuples = set(
        zip(
            field_refs_dataframe["visual_id"].to_list(),
            field_refs_dataframe["origin"].to_list(),
            field_refs_dataframe["table_name"].to_list(),
            field_refs_dataframe["field_name"].to_list(),
            strict=True,
        )
    )
    assert ("UnitSample", "projection", "SalesDS", "Amount") in ref_tuples
    assert ("OrderGrid", "projection", "SalesDS", "RegionID") in ref_tuples
    assert ("OrderGrid", "projection", "LookupDS", "ID") in ref_tuples
    assert ("OrderGrid", "projection", "LookupDS", "RegionName") in ref_tuples
    assert ("OrderGrid", "sort", "SalesDS", "ExtendedPrice") in ref_tuples
    assert ("OrderGrid", "sort", "SalesDS", "UnitPrice") in ref_tuples
    assert ("OrderGrid", "sort", "SalesDS", "Quantity") in ref_tuples
    assert ("", "reportFilter", "PeriodParamDS", "PeriodCode") in ref_tuples
    assert ("", "reportFilter", "PeriodParamDS", "PeriodName") in ref_tuples

    cabi_streams = export_catalog(library, rdl_path, "parquet")
    assert set(cabi_streams.keys()) == set(CATALOG_TABLE_NAMES)
    assert polars.read_parquet(cabi_streams["partitions"]).equals(partitions_dataframe)


def test_rdl_2008_and_2010_versions_and_diff_across_cli_and_cabi(
    library: BloodPbiLibrary,
    command_line_path: Path,
    tmp_path: Path,
) -> None:
    """Checks RDL 2008 root Body/Page, RDL 2010 prefixed multi-section reports, and RDL diffing.

    Args:
        library: Open C11 shared library.
        command_line_path: Compiled CLI binary path.
        tmp_path: Temporary test directory.
    """
    rdl_2008_text = build_rdl_2008_report()
    rdl_2008_path = tmp_path / "Legacy2008.rdl"
    rdl_2008_path.write_text(rdl_2008_text, encoding="utf-8")

    inspected_2008 = inspect_artifact(library, rdl_2008_path)
    oracle_pages_2008, oracle_visuals_2008 = independent_rdl_geometry_oracle(rdl_2008_text)
    assert [(p["id"], p["width"], p["height"]) for p in inspected_2008["report"]["pages"]] == oracle_pages_2008
    legacy_box = inspected_2008["report"]["pages"][0]["visuals"][0]
    assert legacy_box["x"] == pytest.approx(oracle_visuals_2008[("Section1", "LegacyTitle")][0], abs=1e-9)
    assert legacy_box["y"] == pytest.approx(oracle_visuals_2008[("Section1", "LegacyTitle")][1], abs=1e-9)
    assert [(r["table"], r["name"]) for r in legacy_box["field_refs"]] == [("LegacyDS", "AccountName")]

    rdl_2010_text = build_rdl_2010_report()
    rdl_2010_path = tmp_path / "MultiSection2010.rdl"
    rdl_2010_path.write_text(rdl_2010_text, encoding="utf-8")

    inspected_2010 = inspect_artifact(library, rdl_2010_path)
    oracle_pages_2010, _ = independent_rdl_geometry_oracle(rdl_2010_text)
    assert [(p["id"], p["width"], p["height"]) for p in inspected_2010["report"]["pages"]] == oracle_pages_2010
    assert inspected_2010["report"]["pages"][0]["visuals"][0]["text_preview"] == "Executive Cover"
    assert [(r["table"], r["name"]) for r in inspected_2010["report"]["pages"][1]["visuals"][0]["field_refs"]] == [
        ("SummaryDS", "Metric")
    ]

    before_path = tmp_path / "Before.rdl"
    after_path = tmp_path / "After.rdl"
    before_path.write_text(build_rdl_2016_report(include_broken_ref=True, extra_column=False), encoding="utf-8")
    after_path.write_text(build_rdl_2016_report(include_broken_ref=False, extra_column=True), encoding="utf-8")

    cabi_diff = diff_artifacts(library, before_path, after_path)
    cli_diff = read_program_json(command_line_path, "diff", before_path, after_path)
    assert cli_diff == cabi_diff
    change_summary = {
        (change["object_type"], change["kind"], change["object_name"]) for change in cabi_diff["changes"]
    }
    assert ("column", "added", "SalesDS[Discount]") in change_summary
    assert ("visual", "removed", "BrokenBox") in change_summary
