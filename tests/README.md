# Tests

| What | Framework | Run |
|---|---|---|
| `fdlt_runtime` (Python) | pytest | `pip install pytest pandas requests` then `pytest` from the repo root |
| LoadGen and QueryRunner (.NET) | xUnit | `dotnet test tests/FabricDaxLoadTest.Tests` |
| Live DirectQuery run | pytest, marked `live` | `pytest -m live` with the variables below set |

`pandas` and `requests` are needed only because importing `fdlt_runtime`
imports them. CI (`.github/workflows/ci.yml`) runs both suites on every
pull request; the live test skips itself there.

## Fixtures

`fixtures/` holds real input files, used by both the Python and the .NET
tests so the two query parsers are checked against the same data.

### `performance-analyzer/directquery.json`

A Performance Analyzer export (format 1.1.0) recorded in Power BI Desktop
from `Reports/LoadTestsOverview`, with every table in DirectQuery mode over
a lakehouse SQL analytics endpoint. It has 4 visuals:

- 3 visuals ran DAX: 3 *Execute DAX Query* events, plus 5 *Execute Direct
  Query* events holding the SQL sent to the source.
- 1 slicer was served from cache: it has a *Query* event but no DAX.

The tests check that only the 3 DAX queries are replayed, that each is tied
to the right visual whatever the event order, and that only the slicer is
reported as cached.

To record a new export: open the report in Power BI Desktop (it must host
the model — the service's exports have no *Execute Direct Query* events),
then *View → Performance Analyzer → Start recording → Refresh visuals →
Stop → Export*. Check the file for user names, server names and IDs before
committing it.

## Live DirectQuery test

`live/test_directquery_live.py` runs LoadGen for 30 seconds against a real
DirectQuery model with the DAX from `directquery.json`. It checks that every
query succeeds, that each `ExecutionMetrics` trace event holds complete
JSON with DirectQuery timings, that `DirectQueryEnd` events were captured,
and that the trace rows map back to executions.

It needs an all-DirectQuery copy of the `LoadTestsOverview` semantic model
in a Fabric workspace: publish `Reports/LoadTestsOverview` with its
`ServerName` and `DatabaseName` parameters set to a lakehouse SQL endpoint
that has load-test tables (every table is already in DirectQuery mode).
Then build LoadGen and run:

```pwsh
dotnet build src/LoadGen -c Release
$env:FDLT_LIVE_WORKSPACE  = "<workspace name>"
$env:FDLT_LIVE_DQ_DATASET = "<model name>"
$env:PBI_TOKEN = az account get-access-token --resource https://analysis.windows.net/powerbi/api --query accessToken -o tsv
pytest -m live
```

Set `FDLT_LOADGEN_DLL` to use a `LoadGen.dll` other than
`src/LoadGen/bin/Release/net8.0/LoadGen.dll`.
