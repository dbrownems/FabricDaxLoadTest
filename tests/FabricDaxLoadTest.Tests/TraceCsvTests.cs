using System;
using System.IO;
using System.Text.Json;
using FabricDaxLoadTest.Tracing;
using Microsoft.VisualBasic.FileIO;
using Xunit;

namespace FabricDaxLoadTest.Tests;

public class TraceCsvTests
{
    // A real ExecutionMetrics document from a DirectQuery query (as it
    // appears in the trace CSV): longer than the 500-character cap that
    // used to cut it into invalid JSON.
    const string DirectQueryExecutionMetrics =
        "{ \t\"timeStart\": \"2026-12-18T20:36:30.775Z\", \t\"timeEnd\": \"2026-12-18T20:36:46.848Z\", " +
        " \t\"durationMs\": 16072, \t\"datasourceConnectionThrottleTimeMs\": 0, " +
        "\t\"directQueryConnectionTimeMs\": 9851, \t\"directQueryIterationTimeMs\": 0, " +
        "\t\"directQueryTotalTimeMs\": 6284, \t\"externalQueryExecutionTimeMs\": 6019, " +
        "\t\"mEngineCpuTimeMs\": 563, \t\"managedTaskCpuTimeMs\": 63, \t\"queryProcessingCpuTimeMs\": 250, " +
        "\t\"totalCpuTimeMs\": 922, \t\"executionDelayMs\": 0,  \t\"approximatePeakMemConsumptionKB\": 104468, " +
        "\t\"mEnginePeakMemoryKB\": 101676,  \t\"directQueryTimeoutMs\": 3589000, " +
        "\t\"tabularConnectionTimeoutMs\": 3600000,  \t\"commandType\": \"Statement\", \t\"queryDialect\": 3, " +
        "\t\"queryResultRows\": 1, \t\"directQueryRequestCount\": 1, \t\"directQueryTotalRows\": 1 }";

    [Fact]
    public void LongTextData_IsWrittenInFull()
    {
        Assert.True(DirectQueryExecutionMetrics.Length > 500);
        var ev = new AsTraceEvent(
            UtcTimestamp: new DateTime(2026, 12, 18, 20, 36, 46, DateTimeKind.Utc),
            EventClass: "ExecutionMetrics", DurationMs: 0, CpuMs: 0,
            TextData: DirectQueryExecutionMetrics, UserName: null, DatabaseName: "LoadTests",
            ApplicationName: "FabricDaxLoadTest/run-1", SessionId: null,
            RequestId: "96D99974-0000-0000-0000-000000000000",
            ActivityID: "D506A386-644B-DD27-F701-26E500000001");

        var row = QueryRunner.FormatTraceCsvRow("run-1", ev);

        using var parser = new TextFieldParser(new StringReader(row)) { HasFieldsEnclosedInQuotes = true };
        parser.SetDelimiters(",");
        var fields = parser.ReadFields();
        Assert.NotNull(fields);
        Assert.Equal(12, fields.Length);
        Assert.Equal(DirectQueryExecutionMetrics, fields[11]);
        using var metrics = JsonDocument.Parse(fields[11]);
        Assert.Equal(922, metrics.RootElement.GetProperty("totalCpuTimeMs").GetInt32());
    }
}
