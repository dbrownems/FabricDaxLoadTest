"""Live DirectQuery check: run LoadGen against a real DirectQuery model.

Skipped unless these environment variables are set (see tests/README.md):

  FDLT_LIVE_WORKSPACE   workspace display name
  FDLT_LIVE_DQ_DATASET  all-DirectQuery copy of the LoadTestsOverview model in
                        that workspace; the DAX in
                        fixtures/performance-analyzer/directquery.json runs on it
  PBI_TOKEN             access token for https://analysis.windows.net/powerbi/api

Build LoadGen first (dotnet build src/LoadGen -c Release), or point
FDLT_LOADGEN_DLL at LoadGen.dll.
"""
import json
import os
import shutil
from pathlib import Path

import pandas as pd
import pytest

from fdlt_runtime.queries import normalize_queries_with_visuals
from fdlt_runtime.runner import RunConfig, run_load_test

REPO = Path(__file__).resolve().parents[2]
DQ_EXPORT = REPO / "tests" / "fixtures" / "performance-analyzer" / "directquery.json"
LOADGEN_DLL = Path(os.environ.get(
    "FDLT_LOADGEN_DLL", REPO / "src" / "LoadGen" / "bin" / "Release" / "net8.0" / "LoadGen.dll"))

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        not all(os.environ.get(v) for v in
                ("FDLT_LIVE_WORKSPACE", "FDLT_LIVE_DQ_DATASET", "PBI_TOKEN")),
        reason="set FDLT_LIVE_WORKSPACE, FDLT_LIVE_DQ_DATASET and PBI_TOKEN"),
]


def _query_seq(activity_id: str) -> int:
    # Last 4 bytes of the ActivityID LoadGen stamps on each query.
    return int(activity_id.replace("-", "")[24:32], 16)


def test_directquery_run_captures_complete_engine_metrics(tmp_path):
    assert LOADGEN_DLL.exists(), f"build LoadGen first: {LOADGEN_DLL}"
    queries, _ = normalize_queries_with_visuals(DQ_EXPORT.read_text(encoding="utf-8"))
    cfg = RunConfig(
        target_workspace=os.environ["FDLT_LIVE_WORKSPACE"],
        target_dataset=os.environ["FDLT_LIVE_DQ_DATASET"],
        duration_seconds=30, concurrent_users=2, user_ramp_time_sec=2,
        pause_between_iterations_ms=1000, queries=queries, users=[{}],
        token=os.environ["PBI_TOKEN"])

    rr = run_load_test(cfg, dotnet=shutil.which("dotnet") or "dotnet",
                       loadgen_dll=str(LOADGEN_DLL), log_folder=str(tmp_path))

    assert rr.returncode == 0, rr.error_envelope or rr.stderr_tail[-20:]
    executions = pd.read_csv(rr.csv_path)
    errors = executions.loc[executions["Outcome"] != "Success", "ErrorMessage"]
    assert len(executions) > 0
    assert errors.empty, errors.unique()[:3]

    trace = pd.read_csv(rr.trace_csv_path)
    metrics = trace[trace["EventClass"] == "ExecutionMetrics"]
    documents = [json.loads(t) for t in metrics["TextData"]]   # fails if truncated
    assert documents
    assert any("directQueryTotalTimeMs" in d for d in documents)
    assert (trace["EventClass"] == "DirectQueryEnd").any()
    assert {_query_seq(a) for a in metrics["ActivityId"]} <= set(executions["QuerySeq"])
