"""Scenario parsing for DirectQuery models.

directquery.json is a Performance Analyzer export recorded in Power BI
Desktop against an all-DirectQuery model; see tests/README.md.
"""
import json
from pathlib import Path

import pytest

from fdlt_runtime.queries import normalize_queries_jsonl, normalize_queries_with_visuals

DQ_EXPORT = Path(__file__).parent / "fixtures" / "performance-analyzer" / "directquery.json"


def _raw() -> str:
    return DQ_EXPORT.read_text(encoding="utf-8")


def _pairs(raw: str) -> set[tuple[str, str]]:
    queries, visuals = normalize_queries_with_visuals(raw)
    return {(q, v["visualId"]) for q, v in zip(queries, visuals, strict=True)}


def test_directquery_export_replays_only_the_dax():
    raw = _raw()
    events = json.loads(raw.lstrip("\ufeff"))["events"]
    source_sql = [e["metrics"]["QueryText"] for e in events if e["name"] == "Execute Direct Query"]

    queries, _ = normalize_queries_with_visuals(raw)

    assert len(source_sql) == 5
    assert len(queries) == 3
    assert all(q.lstrip().startswith("DEFINE") for q in queries)
    assert not set(queries) & set(source_sql)


def test_directquery_export_binds_each_query_to_its_visual():
    _, visuals = normalize_queries_with_visuals(_raw())

    assert [(v["visualTitle"], v["visualType"]) for v in visuals] == [
        ("Engine CPU (s) by QueryHash", "barChart"),
        ("Table", "tableEx"),
        ("Table", "tableEx"),
    ]
    assert len({v["visualId"] for v in visuals}) == 3


def test_visual_binding_does_not_depend_on_event_order():
    raw = _raw()
    doc = json.loads(raw.lstrip("\ufeff"))
    doc["events"].reverse()

    assert _pairs(json.dumps(doc)) == _pairs(raw)


def test_only_the_cached_visual_is_reported(capsys):
    normalize_queries_with_visuals(_raw())

    err = capsys.readouterr().err
    assert "1 visual(s)" in err
    assert "Slicer [slicer]" in err
    assert "[tableEx]" not in err


def test_export_with_only_source_sql_has_no_queries():
    raw = json.dumps({"version": "1.1.0", "events": [{
        "id": "1", "name": "Execute Direct Query", "component": "AS",
        "start": "2026-12-18T20:21:12.383Z", "metrics": {"QueryText": "SELECT 1"},
    }]})

    with pytest.raises(ValueError, match="no DAX query text"):
        normalize_queries_with_visuals(raw)


def test_hand_written_event_list_with_top_level_query_still_loads():
    raw = json.dumps({"events": [{"name": "Query End", "query": 'EVALUATE ROW("x", 1)'}]})

    assert normalize_queries_with_visuals(raw) == (['EVALUATE ROW("x", 1)'], [None])


def test_jsonl_trace_ignores_directquery_events():
    lines = [
        {"eventClass": "QueryBegin", "cols": {"TextData": 'EVALUATE ROW("x", 1)'}},
        {"eventClass": "DirectQueryBegin", "cols": {"TextData": "SELECT 1"}},
        {"eventClass": "DirectQueryEnd", "cols": {"TextData": "SELECT 1"}},
        {"eventClass": "QueryEnd", "cols": {"TextData": 'EVALUATE ROW("x", 1)'}},
    ]

    queries, _ = normalize_queries_jsonl("\n".join(json.dumps(x) for x in lines))

    assert queries == ['EVALUATE ROW("x", 1)']
