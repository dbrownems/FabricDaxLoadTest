using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using Xunit;

namespace FabricDaxLoadTest.Tests;

// LoadGen's queries-file parser on a Performance Analyzer export recorded
// in Power BI Desktop against an all-DirectQuery model (see tests/README.md).
public class PerformanceAnalyzerTests
{
    static readonly string DirectQueryExport = Path.Combine(
        AppContext.BaseDirectory, "fixtures", "performance-analyzer", "directquery.json");

    [Fact]
    public void DirectQueryExport_ReplaysOnlyTheDax()
    {
        var json = File.ReadAllText(DirectQueryExport);
        using var doc = JsonDocument.Parse(json.TrimStart('\uFEFF'));
        var sourceSql = doc.RootElement.GetProperty("events").EnumerateArray()
            .Where(e => e.GetProperty("name").GetString() == "Execute Direct Query")
            .Select(e => e.GetProperty("metrics").GetProperty("QueryText").GetString())
            .ToList();

        var (queries, _) = Parse(json);

        Assert.Equal(5, sourceSql.Count);
        Assert.Equal(3, queries.Length);
        Assert.All(queries, q => Assert.StartsWith("DEFINE", q.TrimStart()));
        Assert.Empty(queries.Intersect(sourceSql));
    }

    [Fact]
    public void DirectQueryExport_ReportsOnlyTheCachedVisual()
    {
        var (_, stderr) = Parse(File.ReadAllText(DirectQueryExport));

        Assert.Contains("1 visual(s)", stderr);
        Assert.Contains("Slicer [slicer]", stderr);
        Assert.DoesNotContain("[tableEx]", stderr);
    }

    [Fact]
    public void ExportWithOnlySourceSql_HasNoQueries()
    {
        const string json = """
            {"version": "1.1.0", "events": [{"id": "1", "name": "Execute Direct Query",
              "component": "AS", "start": "2026-12-18T20:21:12.383Z",
              "metrics": {"QueryText": "SELECT 1"}}]}
            """;

        var ex = Assert.Throws<InvalidOperationException>(() => Parse(json));

        Assert.Contains("no DAX query text", ex.Message);
    }

    // The parser reports cached visuals on stderr; capture it. Tests in a
    // class run sequentially, and no other test class writes to stderr.
    static (string[] Queries, string Stderr) Parse(string json)
    {
        var original = Console.Error;
        using var stderr = new StringWriter();
        Console.SetError(stderr);
        try
        {
            var queries = Program.ParseQueries(json);
            return (queries, stderr.ToString());
        }
        finally
        {
            Console.SetError(original);
        }
    }
}
