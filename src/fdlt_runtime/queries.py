"""Query and user scenario loading.

Resolution order for a given ``queries_file`` / ``users_file``:

  1. ``"abfss://..."`` — OneLake URL (read via the caller-supplied
     ``read_abfss`` callback; the notebook's reader copies the file to the
     driver with ``notebookutils.fs.cp``). The ``https://...dfs.fabric...``
     form is **not** supported — notebookutils can't authenticate
     against it (returns HTTP 401). If passed, the
     resolver raises ``ValueError`` with the abfss equivalent.
  2. An absolute path — read from the driver's local filesystem.
     ``"/lakehouse/default/Files/<name>"`` is the notebook's attached
     (default) lakehouse, which Fabric mounts at ``/lakehouse/default``.
  3. A plain file name (``"name.json"`` / ``"name.jsonl"``, or the
     ``"builtin/name.json"`` form) — load ``builtin/<name>`` from the
     kernel CWD (the Fabric notebook Resources panel is mounted there).
  4. ``None`` — auto-discover: if exactly one ``*.json`` or ``*.jsonl``
     file is present under ``builtin/`` (not counting the file named by
     ``users_file``), use it. Auto-discovery applies to **queries
     only**; users must always be named explicitly.
  5. None of the above and ``queries_file`` / ``users_file`` is empty
     → caller falls back to its inline default.

A non-empty ``queries_file`` / ``users_file`` that fails to resolve
raises ``FileNotFoundError`` (saying where it looked) rather than
silently falling through to inline, so a typo'd path or a
not-yet-uploaded file is loud.

Supported queries shapes:

  * ``.json`` — Power BI Performance Analyzer export (only the DAX of
    "Execute DAX Query" events is used), object array, or plain string
    array. See :func:`normalize_queries_with_visuals`.
  * ``.jsonl`` — Profiler / SSAS trace export with one event per line:
    ``{"eventClass":"QueryEnd","cols":{"TextData":"<dax>"}}``. Only
    ``QueryEnd`` events contribute; other event classes are ignored.
    See :func:`normalize_queries_jsonl`.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Iterable, NoReturn

ReadAbfss = Callable[[str], str]

# Schemes we delegate to the `read_abfss` callback (in the notebook, a
# reader built on notebookutils.fs.cp). Only abfss:// is accepted because
# that's the only OneLake URL form notebookutils authenticates against.
# The https://...dfs.fabric... form returns HTTP 401 because Hadoop's
# HttpsFileSystem just does an unauthenticated GET. We accept https in
# the resolver so we can raise a crisp error with the abfss equivalent,
# instead of letting py4j surface a stack-traced 401 from the JVM.
_REMOTE_PREFIXES = ("abfss://", "https://", "http://")


def _is_remote_url(s: str) -> bool:
    return s.startswith(_REMOTE_PREFIXES)


def _https_to_abfss_hint(url: str) -> str:
    """Best-effort https://onelake → abfss:// conversion for an error msg.

    Input:  https://<host>.dfs.fabric.microsoft.com/<workspace>/<item>/<path>
    Output: abfss://<workspace>@<host>.dfs.fabric.microsoft.com/<item>/<path>

    Returns an empty string if the URL doesn't fit the OneLake DFS shape.
    """
    try:
        from urllib.parse import urlparse
        u = urlparse(url)
        host = u.netloc
        if not host.endswith(".dfs.fabric.microsoft.com"):
            return ""
        parts = u.path.lstrip("/").split("/", 2)
        if len(parts) < 3:
            return ""
        workspace, item, rest = parts
        return f"abfss://{workspace}@{host}/{item}/{rest}"
    except Exception:
        return ""


def _read_text(path: str, read_abfss: ReadAbfss | None) -> str:
    if path.startswith(("https://", "http://")):
        hint = _https_to_abfss_hint(path)
        msg = (
            f"OneLake URL {path!r} uses the https:// form, which "
            "notebookutils cannot authenticate against (returns "
            "HTTP 401). Use the abfss:// form instead."
        )
        if hint:
            msg += f"\n  Try: QUERIES_FILE = {hint!r}"
        raise ValueError(msg)
    if path.startswith("abfss://"):
        if read_abfss is None:
            raise RuntimeError(
                f"abfss:// URL {path!r} supplied but no `read_abfss` reader "
                "provided. Pass a function that returns the file's full text "
                "(e.g. copy it locally with notebookutils.fs.cp, then read "
                "it; notebookutils.fs.head truncates large files) into "
                "load_queries / load_users."
            )
        return read_abfss(path)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def normalize_queries(raw_json: str) -> list[str]:
    """Parse a queries JSON blob into a flat list of DAX strings.

    Thin wrapper around :func:`normalize_queries_with_visuals` that drops
    the per-query visual metadata. See that function for the recognised
    shapes and Performance-Analyzer caching warning.
    """
    queries, _visuals = normalize_queries_with_visuals(raw_json)
    return queries


# Performance Analyzer export events (format documented in Microsoft's
# powerbi-desktop-samples repo, "Performance Analyzer" folder).
_PA_VISUAL = "Visual Container Lifecycle"   # one visual update
_PA_QUERY = "Query"                         # the visual's query (child of the visual)
_PA_DAX = "Execute DAX Query"               # metrics.QueryText is the DAX
_PA_DIRECT_QUERY = "Execute Direct Query"   # metrics.QueryText is DirectQuery source SQL


def _pa_query_text(ev: dict) -> str | None:
    """The DAX an export event carries, or None.

    Only "Execute DAX Query" events carry DAX (in ``metrics.QueryText``).
    "Execute Direct Query" and the other AS events of a DirectQuery model
    carry the SQL sent to the source, which the model generates again
    when the DAX runs, so it must not be replayed. A top-level ``query``
    is accepted for hand-written event lists.
    """
    name = ev.get("name")
    if name == _PA_DIRECT_QUERY or ev.get("component") == "AS":
        return None
    if name == _PA_DAX:
        m = ev.get("metrics")
        q = (m.get("QueryText") or m.get("queryText")) if isinstance(m, dict) else None
    else:
        q = ev.get("query") or ev.get("QueryText") or ev.get("queryText")
    return q if isinstance(q, str) and q.strip() else None


def _pa_visual_of(ev: dict, by_id: dict[str, dict]) -> dict | None:
    """Nearest "Visual Container Lifecycle" ancestor of ``ev``, via parentId.

    A DAX query's chain is Execute DAX Query > Execute Semantic Query >
    Query > Visual Container Lifecycle. Events from several visuals can
    interleave in the file, so file order can't be used to pair them.
    """
    seen: set[str] = set()
    parent_id = ev.get("parentId")
    while isinstance(parent_id, str) and parent_id not in seen and parent_id in by_id:
        seen.add(parent_id)
        parent = by_id[parent_id]
        if parent.get("name") == _PA_VISUAL:
            return parent
        parent_id = parent.get("parentId")
    return None


def _pa_visual_info(visual: dict | None) -> dict[str, str] | None:
    m = (visual or {}).get("metrics")
    if not isinstance(m, dict):
        return None
    vid = m.get("visualId") or m.get("VisualId")
    if not isinstance(vid, str) or not vid:
        return None
    return {
        "visualId": vid,
        "visualTitle": str(m.get("visualTitle") or m.get("VisualTitle") or ""),
        "visualType": str(m.get("visualType") or m.get("VisualType") or ""),
    }


def _pa_visual_key_label(visual: dict) -> tuple[str, str]:
    info = _pa_visual_info(visual)
    m = visual.get("metrics") if isinstance(visual.get("metrics"), dict) else {}
    label = (f"{m.get('visualTitle') or m.get('VisualTitle') or '(untitled)'} "
             f"[{m.get('visualType') or m.get('VisualType') or '?'}]")
    return (info["visualId"] if info else visual["id"]), label


def _parse_performance_analyzer(
    events: list,
) -> tuple[list[str], list[dict[str, str] | None], list[str]]:
    """Return ``(queries, visuals, cached)`` for an export's ``events``.

    ``cached`` labels the visuals whose query ran but that have no DAX in
    the export — Power BI served them from its visual cache.
    """
    evs = [e for e in events if isinstance(e, dict)]
    by_id = {e["id"]: e for e in evs if isinstance(e.get("id"), str)}
    queries: list[str] = []
    visuals: list[dict[str, str] | None] = []
    queried: dict[str, str] = {}   # visual key -> label, in file order
    with_dax: set[str] = set()
    for ev in evs:
        visual = _pa_visual_of(ev, by_id)
        vkey, vlabel = _pa_visual_key_label(visual) if visual is not None else (None, "")
        if vkey is not None and ev.get("name") == _PA_QUERY:
            queried.setdefault(vkey, vlabel)
        q = _pa_query_text(ev)
        if q is None:
            continue
        queries.append(q)
        visuals.append(_pa_visual_info(visual))
        if vkey is not None:
            with_dax.add(vkey)
    cached = [label for k, label in queried.items() if k not in with_dax]
    return queries, visuals, cached


def _warn_cached_visuals(cached: list[str]) -> None:
    import sys

    shown = ", ".join(cached[:5])
    extra = "" if len(cached) <= 5 else f" (+{len(cached) - 5} more)"
    print(
        f"\u26a0  {len(cached)} visual(s) ran a query but the export has no DAX "
        f"for them — they were likely served from cache: {shown}{extra}.\n"
        "   To capture DAX for every visual, in Power BI Desktop:\n"
        "     1. Home > Transform data > Data source settings > "
        "Clear permissions, OR restart Desktop to drop the visual cache.\n"
        "     2. View > Performance Analyzer > Start recording.\n"
        "     3. Performance Analyzer pane > 'Refresh visuals' "
        "(NOT page-level refresh — page refresh re-uses cached results).\n"
        "     4. Stop recording > Export.\n"
        "   In the Fabric/Power BI service, hard-reload the report tab "
        "(Ctrl+F5) before clicking Refresh visuals so the browser-side "
        "visual cache is dropped too.",
        file=sys.stderr,
    )


def normalize_queries_with_visuals(
    raw_json: str,
) -> tuple[list[str], list[dict[str, str] | None]]:
    """Parse a queries JSON blob into ``(queries, visuals)``.

    ``queries`` is a flat list of DAX strings. ``visuals`` is a parallel
    list (same length, same order) of per-query visual metadata dicts
    with keys ``visualId``, ``visualTitle``, ``visualType``, or ``None``
    when the source has no visual binding (inline arrays etc.).

    Accepted shapes:

      * Power BI *Performance Analyzer* export
        (``{"version": ..., "events": [...]}``). DAX text is pulled from
        ``metrics.QueryText`` of ``"Execute DAX Query"`` events, and each
        query is bound to its ``"Visual Container Lifecycle"`` ancestor
        through the events' ``parentId`` links. ``"Execute Direct Query"``
        events (DirectQuery models recorded in Desktop) hold source SQL,
        not DAX, and are skipped. Visuals whose query ran but has no DAX
        in the export were served from cache; a stderr warning explains
        how to re-capture without caching. Hand-written event lists with
        a top-level ``query`` field are also accepted, without visuals.
      * Object array: ``[{"query": "..."}, ...]`` or
        ``[{"Query": "..."}, ...]``
      * String array: ``["EVALUATE ...", ...]``

    Tolerates a leading UTF-8 BOM (Power BI Desktop writes one).
    """
    obj = json.loads(raw_json.lstrip("\ufeff"))
    if isinstance(obj, dict) and isinstance(obj.get("events"), list):
        events = obj["events"]
        queries, visuals, cached = _parse_performance_analyzer(events)
        if cached:
            _warn_cached_visuals(cached)
        if not queries:
            dax_events = sum(1 for e in events
                             if isinstance(e, dict) and e.get("name") == _PA_DAX)
            raise ValueError(
                "Performance Analyzer export contains no DAX query text "
                f"({len(events)} events, {dax_events} 'Execute DAX Query' "
                "events, but none had metrics.QueryText). Re-record the trace from "
                "Power BI Desktop (View > Performance Analyzer > Start recording > "
                "Refresh visuals > Export), or in the Fabric/Service portal click "
                "'Refresh visuals' after starting the recording. Some browser/portal "
                "modes capture only timings and omit the DAX text."
            )
        return queries, visuals
    if isinstance(obj, list):
        out2: list[str] = []
        for q in obj:
            if isinstance(q, str):
                out2.append(q)
            elif isinstance(q, dict):
                v = q.get("query") or q.get("Query")
                if isinstance(v, str):
                    out2.append(v)
        if not out2:
            raise ValueError(
                f"Queries JSON array is empty or contains no recognizable query "
                f"strings ({len(obj)} entries). Expected list of DAX strings or "
                "objects with a 'query'/'Query' field."
            )
        return out2, [None] * len(out2)
    raise ValueError("Unrecognized queries.json shape (expected list or {events: [...]})")


def normalize_queries_jsonl(raw_text: str) -> tuple[list[str], list[dict[str, str] | None]]:
    """Parse a Profiler / SSAS trace JSONL export into ``(queries, visuals)``.

    Each non-blank line must be a JSON object of the shape::

        {"eventClass": "QueryEnd", "cols": {"TextData": "<dax>"}}

    Only events whose ``eventClass`` is ``"QueryEnd"`` (case-insensitive)
    contribute a query. Other event classes (``QueryBegin``,
    ``VertiPaqSEQueryEnd``, ``ExecutionMetrics``, etc.) are silently
    ignored — they may share the same ``TextData`` as the matching
    ``QueryEnd`` and would produce duplicates. ``cols.TextData`` is
    accepted case-insensitively (``textData`` works too).

    Trace JSONL files don't carry per-query visual metadata, so the
    returned visuals list is all ``None`` (parallel to ``queries``).

    Tolerates a leading UTF-8 BOM, blank lines, and trailing whitespace.
    """
    queries: list[str] = []
    end_event_count = 0
    bad_lines = 0
    for raw_line in raw_text.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            bad_lines += 1
            continue
        if not isinstance(ev, dict):
            continue
        ec = ev.get("eventClass") or ev.get("EventClass") or ev.get("event_class")
        if not isinstance(ec, str) or ec.strip().lower() != "queryend":
            continue
        end_event_count += 1
        cols = ev.get("cols") or ev.get("Cols") or {}
        text = None
        if isinstance(cols, dict):
            for k in ("TextData", "textData", "text_data"):
                v = cols.get(k)
                if isinstance(v, str) and v.strip():
                    text = v
                    break
        if text is None:
            # Some exports flatten cols into the top-level event.
            for k in ("TextData", "textData", "text_data"):
                v = ev.get(k)
                if isinstance(v, str) and v.strip():
                    text = v
                    break
        if text is not None:
            queries.append(text)
    if not queries:
        raise ValueError(
            "Trace JSONL file contains no QueryEnd events with TextData "
            f"({end_event_count} QueryEnd event(s) seen, "
            f"{bad_lines} unparseable line(s)). Expected one JSON object "
            "per line of the form "
            '{"eventClass":"QueryEnd","cols":{"TextData":"<DAX>"}}.'
        )
    return queries, [None] * len(queries)


def normalize_users(raw_json: str) -> list[dict[str, str]]:
    """Parse a users JSON blob into a list of impersonation dicts.

    Returns dicts with keys ``effectiveUserName``, ``customData``, ``roles``
    (always all three; missing values default to ``""``). ``roles`` is a
    comma-separated string when multiple roles apply (matching the AS
    connection-string ``Roles=R1,R2`` wire format).

    Accepted shapes:

      * Object array: ``[{"effectiveUserName": "...", "customData": "...",
        "roles": "..." | ["..."]}, ...]`` (case-insensitive keys).
      * String array: ``["alice@contoso.com", ...]`` -> each entry maps to
        ``effectiveUserName`` (no customData/roles).

    See ``docs/impersonation.md`` for combination semantics.
    """
    obj = json.loads(raw_json.lstrip("\ufeff"))
    if not isinstance(obj, list):
        raise ValueError("users.json must be a JSON array")

    def _ci_get(d: dict, *keys: str) -> str:
        lc = {k.lower(): v for k, v in d.items()}
        for k in keys:
            v = lc.get(k.lower())
            if isinstance(v, str):
                return v
        return ""

    out: list[dict[str, str]] = []
    for u in obj:
        if isinstance(u, str):
            s = u.strip()
            if s:
                out.append({"effectiveUserName": s, "customData": "", "roles": ""})
            continue
        if not isinstance(u, dict):
            continue
        eun = _ci_get(u, "effectiveUserName").strip()
        cd = _ci_get(u, "customData")
        roles_val = u.get("roles") or u.get("Roles") or ""
        if isinstance(roles_val, list):
            roles = ",".join(str(r) for r in roles_val if isinstance(r, str) and r)
        else:
            roles = str(roles_val)
        # Skip entirely-empty entries unless string shorthand asked for one.
        if eun or cd or roles:
            out.append({"effectiveUserName": eun, "customData": cd, "roles": roles})
        elif not u:
            # An empty {} is intentional: a slot with no impersonation.
            out.append({"effectiveUserName": "", "customData": "", "roles": ""})
    return out


# The notebook's Resources panel, relative to the kernel CWD.
_RESOURCES_DIR = "builtin"
# Where Fabric mounts the notebook's attached (default) lakehouse.
_DEFAULT_LAKEHOUSE_MOUNT = "/lakehouse/default"

_WHERE_FILES_ARE_LOADED_FROM = (
    "Where files are loaded from:\n"
    "  'name.json'                          -> the notebook's Resources panel (builtin/name.json)\n"
    "  '/lakehouse/default/Files/name.json' -> the notebook's attached (default) lakehouse\n"
    "  'abfss://...'                        -> any OneLake path"
)


def _resolve_local_path(path: str) -> tuple[str | None, str]:
    in_default_lh = (path == _DEFAULT_LAKEHOUSE_MOUNT
                     or path.startswith(_DEFAULT_LAKEHOUSE_MOUNT + "/"))
    if os.path.isfile(path):
        where = "attached lakehouse" if in_default_lh else "local path"
        return path, f"{where}: {path}"
    if in_default_lh and not os.path.isdir(_DEFAULT_LAKEHOUSE_MOUNT):
        return None, (
            f"no lakehouse is attached to this notebook ({_DEFAULT_LAKEHOUSE_MOUNT} "
            "is not mounted). Add the lakehouse that holds the file in the "
            "notebook's Lakehouse explorer (left sidebar) and make it the "
            "default, or use an abfss:// URL.")
    if in_default_lh:
        return None, (
            "file not found in the notebook's attached lakehouse. Upload it "
            "under Files/ in the Lakehouse explorer; the path should look like "
            f"'{_DEFAULT_LAKEHOUSE_MOUNT}/Files/<name>'.")
    return None, "local path does not exist on the Spark driver."


def _resolve_resource(name: str | None, *, allow_auto_discover: bool,
                      exclude: str | None = None) -> tuple[str | None, str]:
    """Map a ``QUERIES_FILE`` / ``USERS_FILE`` value to a readable path.

    Returns ``(path, label)``. When ``path`` is None and ``name`` was a
    non-empty string, ``label`` explains why it didn't resolve.
    ``exclude`` is a resolved path that auto-discovery must skip.
    """
    if isinstance(name, str) and _is_remote_url(name.strip()):
        name = name.strip()
        return name, f"OneLake: {name}"
    if isinstance(name, str) and name.strip():
        name = name.strip()
        if name.startswith("/") or os.path.isabs(name):
            return _resolve_local_path(name)
        # A plain file name lives on the Resources panel. Accept the
        # "builtin/<name>" form too (what "Copy relative path" yields).
        p = name if name.startswith(f"{_RESOURCES_DIR}/") else f"{_RESOURCES_DIR}/{name}"
        if os.path.isfile(p):
            return p, f"notebook Resources: {p}"
        return None, (
            f"file not found on the notebook's Resources panel (looked for {p}). "
            "Upload it to Resources (left sidebar), or, if it lives in the "
            "notebook's attached lakehouse, use the full mount path, e.g. "
            f"'{_DEFAULT_LAKEHOUSE_MOUNT}/Files/{os.path.basename(name)}'.")
    if allow_auto_discover and os.path.isdir(_RESOURCES_DIR):
        skip = os.path.normpath(exclude) if exclude else None
        candidates = sorted(
            f for f in os.listdir(_RESOURCES_DIR)
            if f.lower().endswith((".json", ".jsonl"))
            and os.path.normpath(f"{_RESOURCES_DIR}/{f}") != skip
        )
        if len(candidates) == 1:
            p = f"{_RESOURCES_DIR}/{candidates[0]}"
            return p, f"notebook Resources: {p} (auto-discovered)"
        if candidates:
            return None, (
                f"{len(candidates)} .json/.jsonl files on the notebook's Resources "
                f"panel ({', '.join(candidates)}); set QUERIES_FILE to pick one")
    return None, "(no resource)"


def _raise_unresolved(kind: str, name: str, reason: str) -> NoReturn:
    raise FileNotFoundError(
        f"{kind.upper()}_FILE = {name!r}: {reason}\n{_WHERE_FILES_ARE_LOADED_FROM}"
    )


def load_queries(
    queries_file: str | None,
    queries_inline: Iterable[str],
    *,
    read_abfss: ReadAbfss | None = None,
    users_file: str | None = None,
) -> tuple[list[str], list[dict[str, str] | None], str]:
    """Resolve and load the Load Test Scenario query list.

    Returns ``(queries, visuals, source_label)``. ``visuals`` is a
    parallel list (same length, same order as ``queries``) of per-query
    visual metadata dicts (``visualId``/``visualTitle``/``visualType``)
    or ``None`` when the source has no visual binding.
    ``source_label`` is a short human-readable description suitable for
    printing in the notebook.

    ``users_file`` (the ``USERS_FILE`` value) is never auto-discovered
    as the queries file, so a ``users.json`` can sit on the Resources
    panel next to the scenario file.

    Raises ``FileNotFoundError`` when ``queries_file`` is a non-empty
    string that doesn't resolve to a readable path — the inline fallback
    only kicks in when no ``queries_file`` was supplied.
    """
    users_path = (_resolve_resource(users_file, allow_auto_discover=False)[0]
                  if users_file else None)
    p, src = _resolve_resource(queries_file, allow_auto_discover=True, exclude=users_path)
    if p is not None:
        text = _read_text(p, read_abfss)
        try:
            if p.lower().endswith(".jsonl"):
                queries, visuals = normalize_queries_jsonl(text)
            else:
                queries, visuals = normalize_queries_with_visuals(text)
        except ValueError as ex:
            if src.endswith("(auto-discovered)"):
                name = p[len(_RESOURCES_DIR) + 1:]
                fix = ("remove it from Resources or set QUERIES_FILE"
                       if users_file else f"set USERS_FILE = '{name}'")
                raise ValueError(
                    f"{ex}\nQUERIES_FILE = None picked {p}, the only .json/.jsonl "
                    "on the notebook's Resources panel. If that's a users "
                    f"file, {fix}.") from ex
            raise
        return queries, visuals, src
    if isinstance(queries_file, str) and queries_file.strip():
        _raise_unresolved("queries", queries_file, src)
    qs = [str(q) for q in queries_inline]
    label = ("(QUERIES_INLINE fallback)" if src == "(no resource)"
             else f"(QUERIES_INLINE fallback: {src})")
    return qs, [None] * len(qs), label


def load_users(
    users_file: str | None,
    users_inline: Iterable[dict[str, Any]],
    *,
    read_abfss: ReadAbfss | None = None,
) -> tuple[list[dict[str, str]], str]:
    """Resolve and load the virtual-user (impersonation) list.

    Returns ``(users, source_label)``. ``users_file`` follows the same
    resolution rules as ``queries_file`` (see module docstring) except
    that it is never auto-discovered. Raises ``FileNotFoundError`` when
    a non-empty ``users_file`` doesn't resolve. The list is never empty:
    an empty file / inline list yields one slot with no impersonation.
    """
    anonymous = {"effectiveUserName": "", "customData": "", "roles": ""}
    p, src = _resolve_resource(users_file, allow_auto_discover=False)
    if p is not None:
        users = normalize_users(_read_text(p, read_abfss))
    elif isinstance(users_file, str) and users_file.strip():
        _raise_unresolved("users", users_file, src)
    else:
        inline = list(users_inline)
        if not inline:
            return [anonymous], "(default anonymous user)"
        users, src = normalize_users(json.dumps(inline)), "(USERS_INLINE)"
    if not users:
        return [anonymous], f"{src} (no users listed: no impersonation)"
    return users, src
