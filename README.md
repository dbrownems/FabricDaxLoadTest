# FabricDaxLoadTest

<img width="155" height="158" alt="image" src="https://github.com/user-attachments/assets/f03a0c4f-30d0-4f41-b97a-98c435d59fe1" />

A load testing tool for Microsoft Fabric and Power BI semantic models. Simulates concurrent users executing DAX queries against the **XMLA endpoint** using ADOMD.NET, then lands per-query telemetry in Delta tables for analysis in Power BI.

Designed to run **inside a Fabric PySpark notebook** — no separate VM, no `dotnet build` required for end users. Import a single `.ipynb`, edit cell 1, and **Run All**. An optional deploy script and lakehouse-backed Delta tables are available when you want cross-run history.

> **New here?** Read [**docs/load-testing-overview.md**](docs/load-testing-overview.md)
> first — it explains *what* a load test in this tool is, *why* you'd
> run one, *how to read the four charts* in cell 4, and *how to translate
> the results into capacity impact* via the Capacity Metrics App. The
> rest of this README and the docs in `docs/` are reference material.

## Quick start

The minimal end-to-end flow, assuming you already have a Power BI semantic model you want to load-test:

1. **Capture a workload** with [**Performance Analyzer**](https://learn.microsoft.com/en-us/power-bi/create-reports/performance-analyzer) — available **in both the Fabric portal and Power BI Desktop** (so no Windows device or local `.pbix` is required). Open the report → *View → Performance Analyzer → Start recording → interact with the report (apply slicers, switch pages, refresh visuals) → Export*. This produces a `.json` file describing the exact DAX queries the report fired.
2. **Import the notebook.** Download [`LoadTest-Main.ipynb`](https://github.com/dbrownems/FabricDaxLoadTest/releases/latest) from the latest GitHub release, then in your Fabric workspace: **+ New item → Import notebook → From this computer**.
3. **Run.** Open the imported `LoadTest-Main` notebook:
   - Upload the Performance Analyzer `.json` onto the notebook's **Resources** panel (left sidebar).
   - In cell 1, set `TARGET_DATASET` to the semantic model you want to hit (or leave `None` if the workspace has exactly one model). Defaults are 25 users for 60 s — see [`docs/loadgen-main.md`](docs/loadgen-main.md) to tune the load shape.
   - **Run All**.

Cell 4 plots query duration / QPS / users / engine CPU for this Run, read straight from the per-run CSV on the Spark driver — **no lakehouse required**.

> **Want to capture results across runs?** Set `LAKEHOUSE_NAME` in cell 1 to opt in to writing 6 Delta tables (`LoadTests`, `LoadTestRuns`, `Queries`, `QueryVisuals`, `QueryExecutions`, `TraceEvents`) keyed so multiple runs land side-by-side and can be queried as a Direct Lake source for cross-run dashboards. Without it, the forensic artifacts (CSVs, `*.log`, `*.trace.csv`) live only on the driver and disappear at session end. The optional [`scripts/Deploy-LoadTests.ps1`](#setup) provisions a `LoadTests` lakehouse for you; set `LAKEHOUSE_NAME = "LoadTests"` to use it.

> **One Load Test per workspace is the common case.** Edit `LoadTest-Main` directly. If you later need *additional* Load Tests (e.g. a baseline vs. a what-if scenario), **Save As** in the portal to a new name like `LoadTest-<descriptive name>`.

## Concepts

Three nouns thread through the code, the notebook, and the Delta tables:

- **Load Test** — a *named, reusable test configuration* (e.g. `"Main"` or `"DIAD 5u baseline"`). One notebook = one Load Test. Identity lives in the `LoadTests` Delta table, keyed by `LoadTestId` (`lt-<workspace>-<notebook>`, built from the workspace and notebook names). Its `Name` is the notebook's name.
- **Run** — *one execution* of a Load Test. Every Run-All of the notebook mints a fresh `RunId` (`run-yyyyMMdd-HHmmss`, UTC) and appends a row to `LoadTestRuns`. Re-running is purely additive — prior Runs are preserved untouched, so you can compare a baseline against a regression Run side-by-side.
- **Scenario** — the *DAX workload* a Run executes: the list of queries (+ optional impersonated users for RLS). Provided per-Run via a `.json` attached to the notebook's *Resources* panel (typically a Power BI Desktop **Performance Analyzer** export), or inline in cell 1. Each unique query is upserted into the global `Queries` dim (keyed by `QueryHash`, with `QueryShapeHash` and `QueryText`); a `ScenarioHash` on the Run summarizes the whole workload — so you can tell at a glance whether two Runs of the same Load Test executed the same queries.

## Components

| Piece | What it is |
|---|---|
| `QueryRunner.dll` | .NET 8 library: orchestrates concurrent users, opens ADOMD.NET connections, runs DAX, writes per-query telemetry CSV. |
| `LoadGen.dll` | Thin .NET CLI wrapper over `QueryRunner`. Run as `dotnet LoadGen.dll …` (Linux Spark host inside the notebook, or anywhere `dotnet` is installed locally). Bundled inside the `fdlt_runtime` wheel — no separate download. |
| `fdlt_runtime` (Python wheel) | **The single deploy artifact.** Bundles `LoadGen.dll` + ADOMD assemblies under `fdlt_runtime/loadgen/` and exposes Python orchestration (`bootstrap`, `run`, `persist`, `analyze`). The notebook is a thin shim that pip-installs the wheel named by `WHEEL_URL` (cell 1); see [Updating later](#option-b--manual-setup) for upgrades. |
| `notebooks/LoadTest-Main.ipynb` | Deployed as **`LoadTest-Main`**. Drop a queries `.json` onto Resources → edit cell 1 → Run All. |
| `scripts/Deploy-LoadTests.ps1` | One-shot deploy: creates the folder + lakehouse, generates the runner notebook with `WHEEL_URL` (cell 1) pointing at a release wheel (or, with `-LocalWheel`, builds the wheel from your checkout and uploads it to the lakehouse), and deploys the notebook — replacing an existing `LoadTest-Main`. |

## Status

- ✅ Notebook-driven DAX load tests against any Fabric/PBI semantic model via XMLA.
- ✅ Delta tables (`LoadTests`, `LoadTestRuns`, `Queries`, `QueryVisuals`, `QueryExecutions`, `TraceEvents`) written from the notebook for Power BI Direct Lake reporting — see [`docs/data-dictionary.md`](docs/data-dictionary.md) for every column. The last two are keyed by `(Source, SourceId)` so a future Trace Capture workflow lands rows in the same physical tables (`Source="LoadTestRun"` for these rows, `Source="TraceCapture"` for capture-originated rows). `QueryVisuals` is populated from the Performance Analyzer JSON (each Execute DAX Query is linked to its visual through the export's `parentId` chain) so dashboards can break down query duration/CPU by visual title and type.
- ✅ **Coordinated AS-trace capture** — engine `CpuMs` + `DurationMs` back-filled onto every execution row via per-query `ActivityID` correlation.
- ✅ Schema-enabled lakehouse support (auto-detected) + multi-workspace BYO-lakehouse.
- 🚧 Monitor mode against an external model + load-test-from-trace extractor — planned, not yet implemented.

---

## Setup

You need a Fabric workspace on capacity that can host a Lakehouse + Notebooks, and an account with **Member** or **Admin** access to that workspace. The semantic model you want to load-test must be reachable via its XMLA endpoint, and your account needs **Build** permission on the model.

The tool deploys a single self-contained bundle into a workspace folder:

```
<your-workspace>/
└── LoadTests/                         ← workspace folder
    ├── LoadTests (Lakehouse)
    │   ├── Files/
    │   │   └── fdlt_runtime-<ver>-py3-none-any.whl   ← only with -LocalWheel (pip-installed by cell 2)
    │   └── Tables[/dbo]/              ← /dbo/ added when lakehouse is schema-enabled
    │       ├── LoadTests
    │       ├── LoadTestRuns
    │       ├── Queries              ← global dim: QueryHash → (QueryShapeHash, QueryText)
    │       ├── QueryVisuals         ← (QueryHash, VisualId) → VisualTitle, VisualType
    │       ├── QueryExecutions      ← keyed (Source, SourceId); QueryHash → Queries
    │       └── TraceEvents          ← keyed (Source, SourceId)
    └── LoadTest-Main (Notebook)     ← edit cell 1 + drop a queries .json on Resources + Run All
```

Everything (lakehouse, notebooks, files) lives inside the `LoadTests` workspace folder. The notebook ships with `LAKEHOUSE_NAME = None` (no persistence); set it to `"LoadTests"` to write the Delta tables to the deployed lakehouse — do that in a Save-As copy, because a redeploy replaces `LoadTest-Main`. `LAKEHOUSE_WORKSPACE_NAME` defaults to the current workspace, and no UI lakehouse-attach step is required. Per-run forensic artifacts (raw executions CSV, trace CSV, `result.json`, `*.log`) are written to the Spark driver's local disk under `/tmp/fdlt-run-<id>/` — cell 3 prints the path. With `LAKEHOUSE_NAME` set, the `*.log` and `*.trace.csv` files are also copied to `Files/run-logs/<RunId>/` in that lakehouse.

### Option A — Scripted (recommended)

Prerequisites:

- [Azure CLI (`az`)](https://learn.microsoft.com/cli/azure/install-azure-cli) — `az login` to a tenant where your account has the workspace permissions above.
- [Fabric CLI (`fab`)](https://learn.microsoft.com/fabric/cli/install) — `fab auth login` (used for fast OneLake file uploads).
- [GitHub CLI (`gh`)](https://cli.github.com/) — reads the release to deploy (default mode).
- Python 3 with `nbformat` — the script regenerates the notebook.
- With `-LocalWheel` only: the [.NET 8 SDK](https://dotnet.microsoft.com/download/dotnet/8.0) and Python `build` + `setuptools-scm`.
- PowerShell 7+ (`pwsh`).
- A clone of this repo.

```pwsh
git clone https://github.com/dbrownems/FabricDaxLoadTest.git
cd FabricDaxLoadTest

az login
fab auth login

pwsh ./scripts/Deploy-LoadTests.ps1 -Workspace "<your-workspace-display-name>" -Verbose
```

The script is idempotent and safe to re-run. By default it deploys the latest GitHub release (or `-Tag vX.Y.Z`): it creates the `LoadTests` folder and lakehouse if needed, generates `LoadTest-Main` with `WHEEL_URL` (cell 1) pointing at that release's wheel, and deploys it. **An existing `LoadTest-Main` is replaced, including any edits to its cell 1** — keep your settings in Save-As copies (`LoadTest-<name>`), which the deploy never touches. With `-LocalWheel` it instead `dotnet publish`es LoadGen, builds the `fdlt_runtime` wheel from your checkout, uploads it to the lakehouse's `Files/`, and points `WHEEL_URL` at that `abfss://` path.

Useful flags:

| Flag | Effect |
|---|---|
| `-Tag vX.Y.Z` | Deploy that release instead of the latest. |
| `-LocalWheel` | Build and upload the wheel from your checkout (development). |
| `-SkipPublish` | With `-LocalWheel`: skip `dotnet publish`; reuse the existing publish output and just rebuild + re-upload the wheel. |
| `-SkipNotebookUpdate` | Leave an existing `LoadTest-Main` untouched (its `WHEEL_URL` isn't updated). Use it to keep edits you've made to `LoadTest-Main` itself. |

### Option B — Manual setup

For users who can't run the deploy script (no local CLIs, restricted network, no .NET SDK on their machine, etc.). Pre-built artifacts are attached to every [GitHub Release](https://github.com/dbrownems/FabricDaxLoadTest/releases) — no compilation required.

1. **Download `LoadTest-Main.ipynb`** from the [latest release](https://github.com/dbrownems/FabricDaxLoadTest/releases/latest). Its `WHEEL_URL` (cell 1) is pre-baked to the matching `fdlt_runtime-<ver>-py3-none-any.whl` on the same release, so the notebook is the only file you need.

2. **Import the notebook** into your Fabric workspace (portal → **Import → Notebook → From this computer**).

3. **Point it at any lakehouse you have write access to** — edit cell 1's `LAKEHOUSE_NAME` (and `LAKEHOUSE_WORKSPACE_NAME` if it lives in a different workspace). The Delta tables auto-create on first run; no lakehouse-side prep required.

4. **Upload your queries `.json`** onto the notebook's **Resources** panel (or set `QUERIES_FILE` in cell 1 to an `abfss://…/Files/…` path on the lakehouse).

5. **Run All.** Cell 2 `pip install`s the wheel from the GitHub release on first run; subsequent runs reuse the kernel-installed copy.

> **Network restrictions?** If your Spark driver can't reach `github.com`, download the `.whl` separately, upload it to the lakehouse's `Files/` via the explorer, and change `WHEEL_URL` in cell 1 to the `abfss://…/Files/<wheel-filename>` path before Run-All.

> **Updating later.** Each release's notebook is tested with that release's wheel. Pointing `WHEEL_URL` (cell 1) at a newer release — or at the `v*.*.*` wildcard, which always fetches the latest — usually works, but it is a convenience, not a guarantee: **a newer wheel may need the matching notebook** (for example when a `run()` keyword changes). To upgrade reliably, import the new release's `LoadTest-Main.ipynb` and copy your cell-1 settings into it. Pin `WHEEL_URL` to a specific release for reproducible runs.

---

## Running a load test

The deployed `LoadTest-Main` notebook is meant to be **edited and run directly**. The notebook has just four code cells: **(1)** configuration, **(2)** bootstrap, **(3)** run + persist, **(4)** charts.

1. Open `LoadTest-Main` in the workspace. (Or, if you need *additional* Load Tests in the same workspace, **File → Save As** → rename to `LoadTest-<descriptive name>` and keep it in the `LoadTests` folder.)
2. **Set up the Scenario.** Two options:
   - **Drop a queries `.json` onto the notebook's *Resources* panel** (left sidebar). If exactly one `.json` is attached, the notebook picks it up automatically. Power BI Desktop's *Performance Analyzer* exports work verbatim; plain DAX-string lists also work — see [Scenario formats](#scenario-formats).
   - **Or edit `QUERIES_INLINE` in cell 1** with the DAX you want to drive. The notebook ships with a 3-query model-agnostic warm-up Scenario that's only useful for smoke-testing the pipeline.
3. **Edit cell 1.** Cell 1 ships with one-line comments — full reference in [`docs/loadgen-main.md`](docs/loadgen-main.md). The defaults are sensible; you typically only need to override a few:

   ```python
   TARGET_DATASET   = None            # None → the only model in TARGET_WORKSPACE
                                      #   (error if 0 or >1; specify by name otherwise)
   TARGET_WORKSPACE = None            # None → current workspace

   DURATION_SECONDS   = 60
   CONCURRENT_USERS   = 25
   USER_RAMP_TIME_SEC = 15

   LAKEHOUSE_NAME     = None          # None → no persistence; charts read local CSV.
                                      #   Set to a lakehouse name to write 6 Delta
                                      #   tables for cross-run analysis.
   ```

   See [`docs/loadgen-main.md`](docs/loadgen-main.md) for every other parameter (load-shape advanced knobs, RLS users, BYO lakehouse, schema override, log folder, runtime wheel, etc.).
4. **Run All.** Cell 3 prints a live status line every second while LoadGen runs; press **Interrupt Kernel** (■) to cancel — the subprocess receives SIGINT and drains cleanly. When the run completes, cell 3 writes the Run into the six Delta tables. Every Run-All mints a fresh `RunId`, so prior Runs are preserved untouched. Re-executing **only cell 3** (after a completed run) is also safe — it deletes and rewrites just that one `RunId`'s fact rows.
5. **Cell 4** plots query duration / QPS / users / engine CPU for the Run that just completed, straight from the per-run CSV. See [**Reading the charts**](docs/loadgen-main.md#reading-the-charts-cell-4) for what each panel means and how to interpret it.

After the Run, the Delta tables are queryable as a Direct Lake source — point a semantic model + Power BI report at them for cross-Run analysis.

### Schema-enabled lakehouses (and BYO lakehouses)

Both flat (`Tables/<TableName>`) and schema-enabled (`Tables/<schema>/<TableName>`) lakehouse layouts are supported. Cell 2 auto-detects via the Fabric `properties.defaultSchema` field — schema-enabled lakehouses write to `Tables/dbo/`, flat lakehouses write to `Tables/`. To override, set `LAKEHOUSE_SCHEMA` in cell 1:

```python
LAKEHOUSE_SCHEMA = None    # auto-detect (default)
LAKEHOUSE_SCHEMA = "dbo"   # force schema-enabled writes to Tables/dbo/
LAKEHOUSE_SCHEMA = ""      # force flat writes to Tables/
LAKEHOUSE_SCHEMA = "loadtests"  # any other schema name works too
```

If you point the notebook at a BYO lakehouse (by changing `LAKEHOUSE_NAME` in cell 1), make sure `WHEEL_URL` (cell 1) points at a wheel that lakehouse can reach (either a GitHub release HTTPS URL, or an `abfss://…/Files/<wheel>.whl` URL on a lakehouse you've manually populated). The deploy script only uploads a wheel (with `-LocalWheel`) to the auto-managed `LoadTests` lakehouse.

### Editing the Scenario

The runner loads queries from one of these sources, in order:

1. `QUERIES_FILE = None` (default) **and** exactly one `*.json` or `*.jsonl` is attached to the notebook's **Resources** panel, not counting the file named by `USERS_FILE` — that file is auto-discovered. With several candidates nothing is picked (the `Queries` line lists them); set `QUERIES_FILE`.
2. `QUERIES_FILE = "name.json"` / `"name.jsonl"` (a plain file name) — loads `builtin/<name>` from the notebook's **Resources** panel.
3. `QUERIES_FILE = "/lakehouse/default/Files/name.json"` — loads from **Files/** of the notebook's attached (default) lakehouse — the lakehouse pinned in the notebook's Lakehouse explorer, which need not be `LAKEHOUSE_NAME`.
4. `QUERIES_FILE = "abfss://…"` — point at any OneLake file directly (cross-lakehouse / cross-workspace escape hatch). The notebook copies it to the driver with `notebookutils.fs.cp` and reads it. The `https://…dfs.fabric…` form is **not** supported (raises a clear error with the abfss equivalent) — notebookutils can't authenticate https URLs (HTTP 401).
5. Otherwise → `QUERIES_INLINE` in cell 1 (the 3-query model-agnostic warm-up the notebook ships with).

A non-empty `QUERIES_FILE` that doesn't resolve raises `FileNotFoundError` (saying where it looked) rather than silently falling through to `QUERIES_INLINE`, so a typo'd path or an un-uploaded file fails loud.

Per-Run Scenarios travel with the notebook in Resources, so every Load Test is reproducible without coupling to shared state.

#### Scenario formats

The notebook accepts any of these shapes for `queries.json`:

- **[Performance Analyzer](https://learn.microsoft.com/en-us/power-bi/create-reports/performance-analyzer) export** (canonical) — available in both the Fabric portal and Power BI Desktop. Abbreviated, an export looks like this:

  ```json
  { "version": "1.1.0",
    "events": [
      { "id": "v1", "name": "Visual Container Lifecycle", "start": "…",
        "metrics": { "visualId": "9eb7…", "visualTitle": "Engine CPU (s) by QueryHash", "visualType": "barChart" } },
      { "id": "q1", "parentId": "v1", "name": "Query", "start": "…" },
      { "id": "s1", "parentId": "q1", "name": "Execute Semantic Query", "component": "DSE", "start": "…" },
      { "id": "d1", "parentId": "s1", "name": "Execute DAX Query", "component": "DSE", "start": "…",
        "metrics": { "QueryText": "DEFINE … EVALUATE …", "RowCount": 7 } },
      { "id": "e1", "parentId": "d1", "name": "Execute Query", "component": "AS", "start": "…" },
      { "id": "x1", "parentId": "e1", "name": "Execute Direct Query", "component": "AS", "start": "…",
        "metrics": { "QueryText": "SELECT …" } }
    ]
  }
  ```

  Only the DAX of *Execute DAX Query* events is replayed; each query is tied to its visual through the `parentId` chain. *Execute Direct Query* events — present when Power BI Desktop hosts a DirectQuery model — hold the SQL sent to the source and are skipped, because the model generates that SQL again.

  Open the report → *View → Performance Analyzer → Start recording → interact with report → Export*. Drop the file straight onto Resources.

- **Object array** (one entry per query):

  ```json
  [
    { "query": "EVALUATE ROW(\"x\", 1)" },
    { "query": "EVALUATE INFO.TABLES()" }
  ]
  ```

- **String array** (when you don't need any per-query metadata):

  ```json
  [ "EVALUATE ROW(\"x\", 1)", "EVALUATE INFO.TABLES()" ]
  ```

- **Profiler / SSAS trace JSONL export** (one event per line) — drop a `.jsonl` file in Resources. Only `QueryEnd` events contribute (other event classes like `QueryBegin`, `VertiPaqSEQueryEnd`, `ExecutionMetrics` are ignored to avoid duplicates). Per-query visual metadata is unavailable in this shape.

  ```jsonl
  {"eventClass":"QueryEnd","cols":{"TextData":"EVALUATE TOPN(100, Sales)"}}
  {"eventClass":"QueryEnd","cols":{"TextData":"EVALUATE INFO.MEASURES()"}}
  ```

#### User list formats

`USERS_FILE` or `USERS_INLINE` (cell 1) drives RLS / impersonation. With `USERS_FILE = None` (default) and no inline users, all virtual users share the notebook's interactive token (no impersonation).

`USERS_FILE` is **never** auto-discovered, so name it explicitly; the file it names is skipped by `QUERIES_FILE` auto-discovery, so `users.json` can sit next to your queries `.json` on Resources. Where the file has to be depends on the value:

| `USERS_FILE` value | Put the file in |
|---|---|
| `"users.json"` (plain file name) | the notebook's **Resources** panel (left sidebar) — loaded as `builtin/users.json` |
| `"/lakehouse/default/Files/users.json"` | **Files/** of the notebook's attached (default) lakehouse — the one pinned in the notebook's Lakehouse explorer, not necessarily `LAKEHOUSE_NAME` |
| `"abfss://…"` | any OneLake path |

```json
[
  "alice@contoso.com",
  { "effectiveUserName": "bob@contoso.com", "roles": ["Sales East"] },
  { "customData": "USA" }
]
```

Each entry can be a string (sets `EffectiveUserName=` only) or an object with any of `effectiveUserName` / `customData` / `roles`. Roles can be a string or an array. See [docs/impersonation.md](docs/impersonation.md) for the full schema, combination semantics, model permissions, and a token-acquisition gotcha when running locally.

Before LoadGen starts, cell 3 prints where the users came from and the pool size, then runs a test query as the **first** user and shows its `USERPRINCIPALNAME()`, `CUSTOMDATA()`, configured roles, the roles in effect for that connection, and the roles defined in the model — see [Checking a user before the run](docs/impersonation.md#checking-a-user-before-the-run).

---

## Local CLI

The same `LoadGen` binary that runs in the notebook also runs locally — useful for ad-hoc tests against PBI in your tenant without involving a workspace lakehouse. See [docs/loadgen-cli.md](docs/loadgen-cli.md) for the full switch reference.

```bash
git clone https://github.com/dbrownems/FabricDaxLoadTest.git
cd FabricDaxLoadTest
dotnet build -c Release

dotnet run --project src/LoadGen -c Release -- \
  --xmla    "powerbi://api.powerbi.com/v1.0/myorg/MyWorkspace" \
  --dataset "My Semantic Model" \
  --queries-file samples/queries.json \
  --users-file   samples/users.json \
  --users 50 --duration 120 --ramp-time 30 \
  --token-file   samples/token.txt
```

Acquire a bearer token (audience `https://analysis.windows.net/powerbi/api`) into `samples/token.txt`. From an `az`-logged-in shell:

```pwsh
az account get-access-token --resource "https://analysis.windows.net/powerbi/api" --query accessToken -o tsv | Set-Content samples\token.txt
```

### CLI options

| Option | Default | Description |
|---|---|---|
| `--xmla` | *(required)* | XMLA endpoint URL |
| `--dataset` | *(required)* | Semantic model name |
| `--queries-file` | *(required)* | Path to queries.json |
| `--users-file` | *(required)* | Path to users.json (use `[]` to skip impersonation) |
| `--duration` | 60 | Test duration in seconds |
| `--users` | 100 | Concurrent simulated users |
| `--ramp-time` | 30 | Seconds to ramp from 0 → `--users` |
| `--concurrent-queries-per-user` | 1 | In-flight queries per user (rolling drain) |
| `--pause-iterations` | 10000 | Pause between iterations (ms) |
| `--pause-queries` | 0 | Pause after each query (ms) |
| `--replica` | `""` | `readonly` to target the scale-out read replica |
| `--skip-results` | false | Drain rows without parsing them client-side |
| `--log-dir` | `./logs` | Directory for telemetry CSV |
| `--token-file` | — | File containing a PBI bearer token |
| `--token` | — | Inline bearer token (avoid; prefer `--token-file`) |

The token must be scoped for `https://analysis.windows.net/powerbi/api`.

To see what the model applies for one entry of your users file before a run — `USERPRINCIPALNAME()`, `CUSTOMDATA()`, the roles in effect, and the model's roles — use the `probe` subcommand ([details](docs/loadgen-cli.md#probe--check-a-users-identity-and-roles)):

```bash
dotnet run --project src/LoadGen -c Release -- probe \
  --xmla    "powerbi://api.powerbi.com/v1.0/myorg/MyWorkspace" \
  --dataset "My Semantic Model" \
  --users-file samples/users.json --user-index 0 \
  --token-file samples/token.txt
```

---

## Output

### Per-run CSV

One row per query, written to the Spark driver's local `/tmp/fdlt-run-<id>/LoadTest.<users>u.<timestamp>.csv`. Cell 3 prints the path; the file lives for the kernel's lifetime so you can `sftp`/`!cat`/`%fs` it for forensics. Local-CLI runs write to `--log-dir`.

```
RunId,UserIndex,UserEmail,QueryIndex,Iteration,QuerySeq,StartUtc,EndUtc,
StartTimeMs,DurationMs,Outcome,RowCount,ErrorMessage,ActiveUsersAtStart
```

The CSV is the input to the Delta-table write — once `QueryExecutions` is populated, the CSV is no longer needed for analytics.

### Delta tables

The notebook MERGEs Run metadata into four small dimensions (`LoadTests`, `LoadTestRuns`, `Queries`, `QueryVisuals`) and bulk-loads the two fact tables (`QueryExecutions`, `TraceEvents`). Writes happen in parallel via a ThreadPool (one Spark job per table).

| Table | Grain | Notes |
|---|---|---|
| `LoadTests` | one row per Load Test (`LoadTestId = lt-<workspace>-<notebook>`) | Identity + provenance: `Name`, `WorkspaceId`/`WorkspaceName`, `NotebookId`/`NotebookName`, `TargetWorkspace`/`TargetDataset`. |
| `LoadTestRuns` | one row per Run (`RunId = run-yyyyMMdd-HHmmss`) | Run-level rollups (`P50/P95/P99/MeanMs`, `Status`, `AbortReason`, `ScenarioHash`) + config snapshot (`UserCount`, `DurationSec`, …) + target (`TargetWorkspace`, `TargetDataset`, `XmlaEndpoint`). |
| `Queries` | one row per unique DAX query (`QueryHash` PK) | Global query dim: `QueryShapeHash` (literals stripped), `QueryText`, `FirstSeenAtUtc`. Insert-only — existing rows preserved on re-runs. Joined M:1 from `QueryExecutions.QueryHash`. |
| `QueryVisuals` | one row per `(QueryHash, VisualId)` | Maps DAX queries back to the Power BI visual that fired them, parsed from the Performance Analyzer JSON: `VisualTitle`, `VisualType`. Upserted per Run (visual title/type changes propagate). Joined M:1 to `Queries.QueryHash`. |
| `QueryExecutions` | one row per query execution, keyed `(Source, SourceId, …)` | Generic across data origins. For load-test rows: `Source="LoadTestRun"`, `SourceId=<RunId>`. `QueryHash` joins to `Queries`. Idempotent on `(Source, SourceId)`: re-running cell 3 deletes and rewrites just that Run's rows. Trace columns (`EngineDurationMs`, `EngineCpuMs`, `SECpuMs`, `FECpuMs`, …) back-filled via `ActivityID` correlation. |
| `TraceEvents` | one row per AS trace event, keyed `(Source, SourceId, …)` | Raw `CommandBegin` / `CommandEnd` / `Error` / `DirectQueryBegin` / `DirectQueryEnd` / `ExecutionMetrics` events for forensic drill-down (see [`docs/tracing.md`](docs/tracing.md)). Same `(Source, SourceId)` scheme as `QueryExecutions`. Best-effort — empty when tracing fails or is disabled. |

All fact tables share the `(Source, SourceId)` natural key so future
data origins (e.g. a Trace Capture workflow) graft into the same star
without schema changes.

---

## How it scales

Three engineering details worth calling out:

1. **ThreadPool pre-warm.** Without intervention, the Spark driver's .NET ThreadPool starts at `MinThreads = <core-count>` and grows the worker pool at ~1 thread/sec. With 100 sync-blocking ADOMD.NET drivers, ramp would otherwise serialize to ~100 seconds. `QueryRunner` raises `ThreadPool.SetMinThreads` up front to `max(users × concurrent-queries-per-user + 32, 64)`, so workers are eager-allocated and ramp follows the configured `--ramp-time`.

2. **Pre-warm connection.** The first connection to a cold model pays the engine cold-start (50–100 s on a cold capacity). `QueryRunner` opens one warmup connection on the main thread before launching user tasks, so per-user `Open()` times reflect socket cost only — clean numbers for capacity planning.

3. **Out-of-process orchestration.** The notebook launches `dotnet LoadGen.dll` as a subprocess and parses NDJSON envelopes from its stdout. This avoids fighting with sempy over CLR initialization in the Spark driver and keeps the kernel responsive (Ctrl+C reliably cancels, status updates render in real time).

---

## Building from source

```pwsh
dotnet build -c Release                                       # build everything
dotnet publish src/LoadGen -c Release -r linux-x64 `
  -p:SelfContained=false -p:UseAppHost=false                  # what Deploy-LoadTests.ps1 does
```

Re-running `scripts/Deploy-LoadTests.ps1 -LocalWheel` will pick up the new bits, rebuild the wheel, upload it to `Files/`, and redeploy `LoadTest-Main` with `WHEEL_URL` (cell 1) pointing at it.

To regenerate the notebooks from `scripts/build_notebooks.py`:

```pwsh
python scripts/build_notebooks.py
```

Always commit the regenerated `notebooks/*.ipynb` so non-builders can deploy from a fresh clone.

### Running tests

```pwsh
dotnet test tests/FabricDaxLoadTest.Tests        # LoadGen + QueryRunner (xUnit)
pip install pytest pandas requests
pytest                                           # fdlt_runtime; live tests skip themselves
```

CI runs both on every pull request. The live DirectQuery test runs LoadGen against a real model when you set a few environment variables — see [`tests/README.md`](tests/README.md).

### Cutting a release

Releases are produced by `.github/workflows/release.yml` on any version tag push:

```pwsh
git tag v0.2.0
git push origin v0.2.0
```

The workflow runs `dotnet publish` + `python scripts/build_notebooks.py` on a clean Ubuntu runner, stages the LoadGen binaries into the wheel source tree, builds the `fdlt_runtime` wheel with the binaries embedded, and creates a GitHub Release with the wheel + the regenerated notebook attached. The artifacts are what end-users download under [Option B — Manual setup](#option-b--manual-setup).

## Why another load test tool?

Pure-Python REST-based tools (e.g. the [Fabric Toolbox `FabricLoadTestTool`](https://github.com/microsoft/fabric-toolbox/tree/main/tools/FabricLoadTestTool)) have a few inherent limits this tool was built to lift:

- **Real XMLA wire path.** Each simulated user is a real ADOMD.NET connection — same TCP/TLS handshake, model attach, and session lifetime as Power BI Desktop, Excel, and Tabular Editor. REST tools only exercise the REST gateway path.
- **Real thread parallelism, not notebook fan-out.** N users = N native threads in one .NET process. No `notebookutils.notebooks.runMultiple` per-user spin-up, no GIL, no Spark notebook concurrency cap. A 25-user / 60-second test on a starter pool drove 6,336 queries (≈105 qps from one driver pod) in smoke testing.
- **Coordinated engine-trace capture.** An XMLA trace runs alongside the load test and stamps every command with a per-query `ActivityID`. After the run, `QueryExecutions` has `ClientDurationMs`, `EngineDurationMs`, `EngineCpuMs`, SE/FE CPU split, peak memory, etc. on the same row — no post-hoc log correlation. The raw trace lands in `TraceEvents` for forensics.
- **First-class RLS impersonation.** `EffectiveUsername` / `Roles` per simulated user via a `users.json` on the Resources panel or in the notebook's attached lakehouse, with a pre-run test query that shows the identity and roles the model actually applies.

## License

[MIT](LICENSE).
