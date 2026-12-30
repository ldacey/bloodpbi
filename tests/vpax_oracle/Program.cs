using System.IO.Packaging;
using System.Text;
using System.Text.Json;
using Dax.Metadata;
using Dax.Vpax;
using Dax.Vpax.Tools;
using Microsoft.AnalysisServices;
using TOM = Microsoft.AnalysisServices.Tabular;

namespace VpaxOracle;

/// <summary>
/// Imports .vpax archives through upstream Dax.Vpax and emits a JSON summary for differential tests.
/// </summary>
public static class Program
{
    public static int Main(string[] args)
    {
        if (args.Length == 0)
        {
            Console.Error.WriteLine("usage: VpaxOracle <vpax-path> [<vpax-path> ...]");
            return 2;
        }

        var results = new List<object>(args.Length);
        foreach (var path in args)
        {
            results.Add(InspectVpax(path));
        }

        Console.Out.WriteLine(System.Text.Json.JsonSerializer.Serialize(results));
        return 0;
    }

    private static object InspectVpax(string path)
    {
        try
        {
            var content = VpaxTools.ImportVpax(path, importDatabase: true);
            VpaxTools.VpaxContent streamContent;
            using (var stream = File.OpenRead(path))
            {
                streamContent = VpaxTools.ImportVpax(stream, importDatabase: true);
            }

            var viewVpa = content.DaxModel != null ? new Dax.ViewVpaExport.Model(content.DaxModel) : null;
            var streamViewVpa = streamContent.DaxModel != null ? new Dax.ViewVpaExport.Model(streamContent.DaxModel) : null;
            var tomError = content.TomDatabase == null ? DiagnoseTomError(path) : null;

            return new
            {
                path,
                error = (object?)null,
                tom_error = tomError,
                has_dax_model = content.DaxModel != null,
                has_tom_database = content.TomDatabase != null,
                has_view_vpa = viewVpa != null,
                stream_matches = (streamContent.DaxModel != null) == (content.DaxModel != null)
                    && (streamContent.TomDatabase != null) == (content.TomDatabase != null)
                    && (streamViewVpa != null) == (viewVpa != null)
                    && (streamContent.DaxModel?.Tables.Count ?? -1) == (content.DaxModel?.Tables.Count ?? -1)
                    && (streamContent.TomDatabase?.Model?.Tables.Count ?? -1) == (content.TomDatabase?.Model?.Tables.Count ?? -1),
                dax_model = content.DaxModel != null ? SummarizeDaxModel(content.DaxModel) : null,
                view_vpa = viewVpa != null ? SummarizeViewVpa(viewVpa) : null,
                tom_database = content.TomDatabase != null ? SummarizeTomDatabase(content.TomDatabase) : null,
            };
        }
        catch (Exception ex)
        {
            return new
            {
                path,
                error = new
                {
                    type = ex.GetType().FullName,
                    message = ex.Message,
                    inner_type = ex.InnerException?.GetType().FullName,
                    inner_message = ex.InnerException?.Message,
                },
                tom_error = (object?)null,
                has_dax_model = false,
                has_tom_database = false,
                has_view_vpa = false,
                stream_matches = false,
                dax_model = (object?)null,
                view_vpa = (object?)null,
                tom_database = (object?)null,
            };
        }
    }

    private static object? DiagnoseTomError(string path)
    {
        using var package = Package.Open(path, FileMode.Open, FileAccess.Read);
        var bimUri = PackUriHelper.CreatePartUri(new Uri(VpaxFormat.TOMMODEL, UriKind.Relative));
        if (!package.PartExists(bimUri))
        {
            return new { message = "Model.bim part missing" };
        }

        string modelBim;
        using (var reader = new StreamReader(package.GetPart(bimUri).GetStream(), Encoding.UTF8))
        {
            modelBim = reader.ReadToEnd();
        }

        var compatMode = CompatibilityMode.Unknown;
        var compatUri = PackUriHelper.CreatePartUri(new Uri(VpaxFormat.COMPATMODE, UriKind.Relative));
        if (package.PartExists(compatUri))
        {
            using var reader = new StreamReader(package.GetPart(compatUri).GetStream(), Encoding.UTF8);
            Enum.TryParse(reader.ReadToEnd().Trim(), true, out compatMode);
        }

        var attempts = new List<object>();
        foreach (var mode in new[] { compatMode, CompatibilityMode.PowerBI, CompatibilityMode.AnalysisServices, CompatibilityMode.Excel }.Distinct())
        {
            try
            {
                TOM.JsonSerializer.DeserializeDatabase(modelBim, null, mode);
                attempts.Add(new { mode = mode.ToString(), ok = true, message = (string?)null });
            }
            catch (Exception ex)
            {
                attempts.Add(new { mode = mode.ToString(), ok = false, type = ex.GetType().FullName, message = ex.Message });
            }
        }

        return new { declared_mode = compatMode.ToString(), attempts };
    }

    private static object SummarizeDaxModel(Model model)
    {
        return new
        {
            dax_model_version = model.DaxModelVersion,
            extractor_app = model.ExtractorApp,
            model_name = model.ModelName?.Name,
            compatibility_level = model.CompatibilityLevel,
            compatibility_mode = model.CompatibilityMode,
            culture = model.Culture,
            default_mode = model.DefaultMode.ToString(),
            tables = model.Tables.Select(t => new
            {
                name = t.TableName?.Name,
                table_type = t.TableType,
                is_hidden = t.IsHidden,
                is_private = t.IsPrivate,
                rows_count = t.RowsCount,
                columns_data_size = t.ColumnsDataSize,
                columns_dictionary_size = t.ColumnsDictionarySize,
                columns_hierarchies_size = t.ColumnsHierarchiesSize,
                columns_total_size = t.ColumnsTotalSize,
                relationships_size = t.RelationshipsSize,
                user_hierarchies_size = t.UserHierarchiesSize,
                table_size = t.TableSize,
                partitions = t.Partitions.Select(p => new
                {
                    name = p.PartitionName?.Name,
                    number = p.PartitionNumber,
                    state = p.State?.ToString(),
                    type = p.Type?.ToString(),
                    mode = p.Mode?.ToString(),
                }).ToList(),
                columns = t.Columns.Select(c => new
                {
                    name = c.ColumnName?.Name,
                    data_type = c.DataType,
                    column_type = c.ColumnType,
                    is_hidden = c.IsHidden,
                    is_key = c.IsKey,
                    is_nullable = c.IsNullable,
                    is_row_number = c.IsRowNumber,
                    encoding = c.Encoding,
                    encoding_hint = c.EncodingHint,
                    cardinality = c.ColumnCardinality,
                    data_size = c.DataSize,
                    dictionary_size = c.DictionarySize,
                    hierarchies_size = c.HierarchiesSize,
                    total_size = c.TotalSize,
                    segment_entries = c.ColumnSegments.Count,
                    segment_rows_sum = c.ColumnSegments.Sum(s => s.SegmentRows),
                    segment_used_size_sum = c.ColumnSegments.Sum(s => s.UsedSize),
                    segment_partition_names = c.ColumnSegments.Select(s => s.Partition?.PartitionName?.Name).ToList(),
                    hierarchy_entries = c.ColumnHierarchies.Count,
                    expression = c.ColumnExpression?.Expression,
                    sort_by_column = c.SortByColumnName?.Name,
                }).ToList(),
                measures = t.Measures.Select(m => new
                {
                    name = m.MeasureName?.Name,
                    expression = m.MeasureExpression?.Expression,
                    format_string = m.FormatString,
                    format_string_expression = m.FormatStringExpression?.Expression,
                    display_folder = m.DisplayFolder?.Note,
                    description = m.Description?.Note,
                    data_type = m.DataType,
                    is_hidden = m.IsHidden,
                }).ToList(),
                user_hierarchies = t.UserHierarchies.Select(h => new
                {
                    name = h.HierarchyName?.Name,
                    is_hidden = h.IsHidden,
                    used_size = h.UsedSize,
                    levels = h.Levels.Select(l => l?.ColumnName?.Name).ToList(),
                }).ToList(),
                calculation_group = t.CalculationGroup == null ? null : new
                {
                    precedence = t.CalculationGroup.Precedence,
                    item_count = t.CalculationGroup.CalculationItems.Count,
                },
            }).ToList(),
            relationships = model.Relationships.Select(r => new
            {
                name = r.Name,
                from_table = r.FromColumn?.Table?.TableName?.Name,
                from_column = r.FromColumn?.ColumnName?.Name,
                to_table = r.ToColumn?.Table?.TableName?.Name,
                to_column = r.ToColumn?.ColumnName?.Name,
                from_cardinality = r.FromCardinalityType,
                to_cardinality = r.ToCardinalityType,
                cross_filter = r.CrossFilteringBehavior,
                is_active = r.IsActive,
                rely_on_ri = r.RelyOnReferentialIntegrity,
                used_size_from = r.UsedSizeFrom,
                used_size_to = r.UsedSizeTo,
                used_size = r.UsedSize,
            }).ToList(),
            roles = model.Roles.Select(r => new
            {
                name = r.RoleName?.Name,
                table_permissions = r.TablePermissions.Select(tp => new
                {
                    table = tp.Table?.TableName?.Name,
                    filter_expression = tp.FilterExpression?.Expression,
                }).ToList(),
            }).ToList(),
            functions = model.Functions.Select(f => new
            {
                name = f.FunctionName?.Name,
                expression = f.FunctionExpression?.Expression,
            }).ToList(),
        };
    }

    private static object SummarizeViewVpa(Dax.ViewVpaExport.Model view)
    {
        return new
        {
            tables = view.Tables.Select(t => new
            {
                table_name = t.TableName,
                rows_count = t.RowsCount,
                columns_size = t.ColumnsSize,
                relationships_size = t.RelationshipsSize,
                user_hierarchies_size = t.UserHierarchiesSize,
                table_size = t.TableSize,
            }).ToList(),
            columns = view.Columns.Select(c => new
            {
                table_name = c.TableName,
                column_name = c.ColumnName,
                full_column_name = c.FullColumnName,
                data_type = c.DataType,
                column_type = c.ColumnType,
                encoding = c.Encoding,
                encoding_hint = c.EncodingHint,
                cardinality = c.ColumnCardinality,
                data_size = c.DataSize,
                dictionary_size = c.DictionarySize,
                hierarchies_size = c.HierarchiesSize,
                total_size = c.TotalSize,
                is_row_number = c.IsRowNumber,
            }).ToList(),
            measures = view.Measures.Select(m => new
            {
                table_name = m.TableName,
                measure_name = m.MeasureName,
                measure_expression = m.MeasureExpression,
            }).ToList(),
            relationships = view.Relationships.Select(r => new
            {
                name = r.RelationshipName,
                from_table = r.FromTableName,
                from_full_column = r.FromFullColumnName,
                to_table = r.ToTableName,
                to_full_column = r.ToFullColumnName,
                used_size_from = r.UsedSizeFrom,
                used_size_to = r.UsedSizeTo,
                used_size = r.UsedSize,
            }).ToList(),
            user_hierarchies = view.UserHierarchies.Select(h => new
            {
                table_name = h.TableName,
                name = h.UserHierarchyName,
                used_size = h.UsedSize,
                levels = h.Levels,
            }).ToList(),
            table_permissions = view.TablePermissions.Select(tp => new
            {
                role_name = tp.RoleName,
                table_name = tp.TableName,
                filter_expression = tp.FilterExpression,
            }).ToList(),
            column_segments_count = view.ColumnsSegments.Count(),
            column_hierarchies_count = view.ColumnsHierarchies.Count(),
            calculation_groups_count = view.CalculationGroups.Count(),
            calculation_items_count = view.CalculationItems.Count(),
            functions_count = view.Functions.Count(),
        };
    }

    private static object SummarizeTomDatabase(TOM.Database database)
    {
        var model = database.Model;
        return new
        {
            name = database.Name,
            compatibility_level = database.CompatibilityLevel,
            compatibility_mode = database.CompatibilityMode.ToString(),
            culture = model?.Culture,
            default_mode = model?.DefaultMode.ToString(),
            tables = model == null ? new List<object>() : model.Tables.Select(t => (object)new
            {
                name = t.Name,
                is_hidden = t.IsHidden,
                is_private = t.IsPrivate,
                columns = t.Columns.Select(c => new
                {
                    name = c.Name,
                    type = c.Type.ToString(),
                    data_type = c.DataType.ToString(),
                }).ToList(),
                partitions = t.Partitions.Select(p => new
                {
                    name = p.Name,
                    source_type = p.SourceType.ToString(),
                    mode = p.Mode.ToString(),
                }).ToList(),
                measures = t.Measures.Select(m => new
                {
                    name = m.Name,
                    expression = m.Expression,
                }).ToList(),
                hierarchies = t.Hierarchies.Select(h => new
                {
                    name = h.Name,
                    levels = h.Levels.Select(l => l.Column?.Name).ToList(),
                }).ToList(),
                calculation_group_items = t.CalculationGroup?.CalculationItems.Select(ci => ci.Name).ToList() ?? new List<string>(),
            }).ToList(),
            relationships = model == null ? new List<object>() : model.Relationships.OfType<TOM.SingleColumnRelationship>().Select(r => (object)new
            {
                name = r.Name,
                from_table = r.FromTable?.Name,
                from_column = r.FromColumn?.Name,
                to_table = r.ToTable?.Name,
                to_column = r.ToColumn?.Name,
                is_active = r.IsActive,
            }).ToList(),
            roles = model == null ? new List<object>() : model.Roles.Select(r => (object)new
            {
                name = r.Name,
                model_permission = r.ModelPermission.ToString(),
                table_permissions = r.TablePermissions.Select(tp => new
                {
                    table = tp.Table?.Name,
                    filter_expression = tp.FilterExpression,
                    metadata_permission = tp.MetadataPermission.ToString(),
                    column_permissions = tp.ColumnPermissions.Select(cp => new
                    {
                        column = cp.Column?.Name,
                        metadata_permission = cp.MetadataPermission.ToString(),
                    }).ToList(),
                }).ToList(),
                member_count = r.Members.Count,
            }).ToList(),
        };
    }
}
