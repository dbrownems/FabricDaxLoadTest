# LoadGen CLI reference

The `LoadGen` .NET binary is what the notebook spawns as a subprocess and
what you run directly for local tests. Same code path either way; the
notebook just wires JSONL progress on stdout.

```pwsh
dotnet path/to/LoadGen.dll --xmla <endpoint> --dataset <name> \
  --queries-file queries.json --users-file users.json [options]
```

To check one user's identity and roles without running a load test, use
[`LoadGen probe`](#probe--check-a-users-identity-and-roles).

## Required arguments

| Arg              | Description                                                                                            |
| ---------------- | ------------------------------------------------------------------------------------------------------ |
| `--xmla`         | XMLA endpoint URI, e.g. `powerbi://api.powerbi.com/v1.0/myorg/<workspace>` (workspace **display name**, hyphenated form). |
| `--dataset`      | Semantic-model display name (case-sensitive).                                                          |
| `--queries-file` | Path to a queries file. See [Queries file format](#queries-file-format).                              |
| `--users-file`   | Path to `users.json`. See [docs/impersonation.md](impersonation.md).                                   |

## Queries file format

`--queries-file` accepts three JSON shapes (the same shapes the notebook's
Python layer normalizes, so a file that works in one works in the other):

- **Power BI Desktop *Performance Analyzer* export** —
  `{"version": ..., "events": [...]}`. DAX text is pulled from
  `metrics.QueryText` on `"Execute DAX Query"` events. This is the file you
  get from *View → Performance Analyzer → Start recording → Refresh visuals
  → Export*. A leading UTF-8 BOM (which Desktop writes) is tolerated. For
  DirectQuery models recorded in Desktop, the export also has
  `"Execute Direct Query"` events whose `QueryText` is the SQL sent to the
  source; they're skipped, because the model generates that SQL again
  when the DAX runs.
- **Object array** — `[{"query": "EVALUATE ..."}, ...]` (the `Query` key,
  capitalized, also works).
- **String array** — `["EVALUATE ...", "EVALUATE ...", ...]`.

If a visual in a Performance Analyzer export ran a query but the export has
no DAX for it (the visual was served from cache), a warning listing those
visuals is printed to stderr — re-record with the visual cache dropped to
capture their DAX. If **no** DAX is found at all, the run aborts with exit
code 1 and a message explaining how to re-capture.

## Authentication

The bearer token is read from (in order): `--token` flag → `--token-file` →
`$PBI_TOKEN` env var. For tokens that the XMLA endpoint accepts, see
[docs/impersonation.md § token acquisition](impersonation.md#token-acquisition-gotcha-local-cli).
Empty token works only for local SSAS / Power BI Desktop integrated auth.

LoadGen redacts the token (and any `Password=` fragment) from error
envelopes and, in `--json-progress` mode, from the log lines it echoes to
stderr. The default console mode echoes log lines unredacted, and the
run's `.log` file and the `ErrorMessage` column of the executions CSV
are written as-is — treat them as sensitive.

## Workload shape

These are the knobs that control how hard the test pushes the engine.
The model is **closed-loop**: each virtual user issues a query, waits for
the response, then issues the next. There is no fixed-rate firing.

| Arg                   | Default | What it does                                                                                            |
| --------------------- | ------- | ------------------------------------------------------------------------------------------------------- |
| `--users`             | 100     | Number of concurrent virtual users. Each user owns its own ADOMD connection pool and DAX iteration loop. |
| `--duration`          | 60      | Total run time in seconds, counted from the start of the run — trace setup, warm-up and `--ramp-time` are included. When it elapses, users stop issuing new queries; in-flight queries finish, so the tail can run a few seconds longer. |
| `--concurrent-queries-per-user` | 1 | In-flight DAX queries per user. Each user has this many ADOMD connections and a **rolling drain** over the iteration's query list — when any connection finishes, the next pending query is dispatched on the freed connection. This matches Power BI Desktop, which fires up to 6 visual queries concurrently and dispatches the next as each finishes (not in batched all-finish-then-fire-next-batch rounds). `1` = strictly serial per user. |
| `--ramp-time`         | 30      | Seconds over which to stagger the start of all users (linearly). `0` = all start together (cold-cache hammer).        |
| `--pause-iterations`  | 10000ms | Sleep between iterations (one full pass through the query list). Applied per-user once all queries in the iteration have completed. ~10s approximates human dwell time between page interactions; lower it to stress the engine, raise it to model heavier think time. |
| `--pause-queries`     | 0ms     | Sleep on a connection after each individual query completes, before that connection picks up the next pending query. |

### How a "user" iterates

With `--concurrent-queries-per-user=N`, each virtual user runs N
worker tasks sharing one queue per iteration:

```
for iter in 0..∞:
  enqueue all queries
  N workers (each holds 1 ADOMD connection) run in parallel:
    while queue not empty:
      q = dequeue();  fire(q);  wait_response();  sleep(pause-queries)
  await all N workers   ← end of iteration
  sleep(pause-iterations)
  exit if duration elapsed
```

So **a slow query never blocks a fast worker** — the fast worker just
picks up the next pending query and keeps going. The end-of-iteration
barrier exists only so `pause-iterations` think-time is honored once
per pass through the query list.

### Choosing values

- **Capacity planning** ("how many users can this thing serve?"): set
  `--concurrent-queries-per-user=1`, ramp slowly (`--ramp-time` ≈ duration/2),
  pick realistic `--pause-iterations` matching real user think time. Sweep
  `--users`.
- **Cold-cache hit-rate measurement**: set `--ramp-time=0` so all users
  pile in at once.
- **Power-BI-Desktop-like load** (one user opening a report with many
  visuals): keep `--users` low (1-3) and set
  `--concurrent-queries-per-user=6` to match Desktop's per-report
  parallelism cap.

## Other options

| Arg                       | Default       | What it does                                                                  |
| ------------------------- | ------------- | ----------------------------------------------------------------------------- |
| `--replica`               | (default)     | `readonly` to target the read-replica scale-out path, or empty for primary.   |
| `--log-dir`               | `./logs`      | Directory for the executions CSV (and trace CSV when tracing is enabled).     |
| `--log-file`              | auto          | Name of the executions CSV; the `.log` and `.trace.csv` files share its base name. Auto: `LoadTest.<yyyyMMdd-HHmmss>.csv` (UTC). |
| `--skip-results`          | false         | Issue `EXECUTE` but discard the resultset rows. Reduces client-side cost when measuring engine-side throughput. |
| `--error-policy`          | `Continue`    | `Continue` (record errors, keep running — recommended) or `Abort` (a per-query error stops that user and fails the run; other users keep running until the duration ends). A failed reconnect fails the run under either policy. |
| `--no-trace`              | (tracing on)  | Disable XMLA trace subscription. By default LoadGen subscribes to the model's trace, captures `CommandBegin` / `CommandEnd` / `Error` / `DirectQueryBegin` / `DirectQueryEnd` / `ExecutionMetrics` events for the run (see [tracing.md](tracing.md)), and writes `<log-file>.trace.csv`. Disable if the principal lacks trace permission or the dataset blocks it. |
| `--json-progress`         | false         | Emit JSONL envelopes on stdout (used by the notebook) and route human-readable output to stderr. Use when piping into another process. |
| `--token`                 | –             | Bearer token (else `--token-file` or `$PBI_TOKEN`).                           |

## Output files

For a run with `--log-dir=./logs --log-file=run.csv`:

- `./logs/run.csv` — one row per query execution. The notebook loads it
  into the `QueryExecutions` Delta table, adding engine metrics from the
  trace.
- `./logs/run.trace.csv` — one row per captured trace event (when tracing
  is enabled). The notebook loads it into `TraceEvents`.
- `./logs/run.log` — the run's text log.
- `./logs/result.json` — the full run summary (`--json-progress` mode only).

The CSVs are written in both modes; with `--json-progress` the JSONL
envelopes carry summary stats but the raw per-query rows live in the CSVs.

## Scheduling model — what's NOT supported

LoadGen does not replay recorded session timings. The Power BI Desktop
*Performance Analyzer* JSON shape (see
[Queries file format](#queries-file-format)) **is** accepted as a
queries-file, but only the DAX text is extracted — the `start` / duration
fields are ignored. Queries are then fired by the closed-loop scheduler
above, not at their original recorded pace. This is intentional: replaying
one user's exact timing measures "can the engine keep up with one historical
user?" (almost always yes), not "how many concurrent users can this engine
support?", which is the question load testing should answer.

## `probe` — check a user's identity and roles

`LoadGen probe` connects as one entry of a users file — with the same
connection string a load-test user gets — runs a test query, and prints
what the model sees. The notebook runs it for the first user before every
load test.

```pwsh
dotnet path/to/LoadGen.dll probe --xmla <endpoint> --dataset <name> \
  --users-file users.json [--user-index 0] [options]
```

| Arg              | Default      | What it does                                                                   |
| ---------------- | ------------ | ------------------------------------------------------------------------------ |
| `--xmla`         | *(required)* | XMLA endpoint, as for a load test.                                             |
| `--dataset`      | *(required)* | Semantic-model display name.                                                   |
| `--users-file`   | –            | `users.json` to take the identity from. Omit to connect without impersonation. |
| `--user-index`   | 0            | Zero-based entry of `--users-file` to connect as.                              |
| `--replica`      | (default)    | `readonly` to probe the read-replica scale-out path.                           |
| `--token` / `--token-file` | –  | Same as for a load test (else `$PBI_TOKEN`); `--no-auth` for local SSAS.       |
| `--json`         | false        | Print one JSON envelope (`"type":"probe"`) on stdout instead of text.          |

```text
Model               : My Semantic Model @ powerbi://api.powerbi.com/v1.0/myorg/MyWorkspace
Users file [0]      : EffectiveUserName=user1@contoso.com  CustomData=(not set)  Roles=(not set)
Connected in        : 1184 ms
USERPRINCIPALNAME() : user1@contoso.com
CUSTOMDATA()        : (blank)
Active roles        : Sales East
Model roles         : Sales East, Sales West, USA  (3)
```

`Active roles` is the `ROLES` column of `$SYSTEM.DBSCHEMA_CATALOGS` on the
impersonated connection; `*` means the connection has admin rights on the
model, so RLS isn't applied. `Model roles` is `$SYSTEM.TMSCHEMA_ROLES`, read
on a connection without impersonation, and needs write/admin permission on
the model. See
[Checking a user before the run](impersonation.md#checking-a-user-before-the-run).

Exit code is 0 when the user connected and the test query ran, and 1
otherwise (bad arguments, or the connection was rejected — the engine's
error is printed).

## Exit codes

| Code | Meaning                                                                |
| ---- | ---------------------------------------------------------------------- |
| 0    | Run completed (errors per `--error-policy`).                           |
| 1    | Bad arguments, file not found, parse error, or fatal exception.        |
| 130  | `--json-progress` mode only: SIGINT / Ctrl-C — graceful drain completed. In the default console mode, Ctrl-C terminates the process immediately. |
