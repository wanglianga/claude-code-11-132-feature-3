"""Paged wizard layout: page graph, ordered conditional edges + unique default edge.

Design constraints (enforced at publish time):
* Pages form a DAG (no routing cycles).
* Every edge target is an existing page; every page is structurally reachable
  from the entry page and can reach the submit page.
* Exactly one default edge per non-submit page (``defaultTo``) plus any number
  of ordered conditional edges (``edges``).  Routing picks the **first**
  conditional edge whose condition holds under the current effective answers,
  otherwise the default.
* No script jumps: edges only carry a declarative condition.
* Each field belongs to exactly one page (``field.pageId``).
* A condition (routing edge or field display condition) may only read fields on
  pages that **must precede** its own page — i.e. pages that dominate it on all
  paths — or fields on the same page.  Comparing page numbers is NOT enough:
  a field on a sibling branch is reachable on some path without visiting the
  owner page, so using it would let unvisited branch values steer routing.

Two equivalent reroute organisations are provided:
* ``resolve_route`` (full): re-interprets the whole route from the entry page.
* ``resolve_route(..., previous=..., changed_field_ids=...)`` (incremental):
  reuses the stored visited path up to the earliest affected routing edge and
  recomputes the suffix only.  Both return the same legal page sequence.
"""
from __future__ import annotations

from .decimal_util import canonical_value
from .model import (
    MAX_CONDITION_NODES,
    _check_operand_types,
    _count_nodes,
    _refs,
    err,
    is_condition_shape_ok,
)
from . import engine as eng

PAGE_KEYS = {"id", "title", "order", "edges", "defaultTo", "message"}
EDGE_KEYS = {"id", "when", "to"}


# ------------------------------------------------------------------ structure


def has_pages(definition: dict) -> bool:
    return bool(definition.get("pages"))


def _layout(definition: dict):
    pages_list = list(definition.get("pages") or [])
    ordered = sorted(pages_list, key=lambda p: (p.get("order", 0), p.get("id", "")))
    pages = {p.get("id"): p for p in pages_list}
    entry = definition.get("entryPageId") or (ordered[0]["id"] if ordered else None)
    submit = definition.get("submitPageId")
    return pages, ordered, entry, submit


def page_field_map(definition: dict) -> dict[str, list[dict]]:
    m: dict[str, list[dict]] = {}
    for f in definition.get("fields") or []:
        m.setdefault(f.get("pageId"), []).append(f)
    for pid in m:
        m[pid].sort(key=lambda f: (f.get("position", 0), f.get("id", "")))
    return m


def _adjacency(pages: dict[str, dict]) -> dict[str, set[str]]:
    adj: dict[str, set[str]] = {pid: set() for pid in pages}
    for pid, p in pages.items():
        for e in p.get("edges") or []:
            if e.get("to") in pages:
                adj[pid].add(e["to"])
        d = p.get("defaultTo")
        if d in pages:
            adj[pid].add(d)
    return adj


def _reachable_from(adj: dict[str, set[str]], start: str) -> set[str]:
    seen = {start}
    stack = [start]
    while stack:
        n = stack.pop()
        for c in adj.get(n, ()):  # type: ignore[arg-type]
            if c not in seen:
                seen.add(c)
                stack.append(c)
    return seen


def _can_reach(adj: dict[str, set[str]], target: str) -> set[str]:
    rev: dict[str, set[str]] = {n: set() for n in adj}
    for n, cs in adj.items():
        for c in cs:
            rev.setdefault(c, set()).add(n)
    return _reachable_from(rev, target)


def _dominators(adj: dict[str, set[str]], entry: str) -> dict[str, set[str]]:
    """Classic iterative dominator sets (must-pass pages for every node)."""
    nodes = set(adj)
    dom: dict[str, set[str]] = {n: set(nodes) for n in nodes}
    dom[entry] = {entry}
    preds: dict[str, set[str]] = {n: set() for n in nodes}
    for n, cs in adj.items():
        for c in cs:
            preds.setdefault(c, set()).add(n)
    changed = True
    while changed:
        changed = False
        for n in nodes:
            if n == entry:
                continue
            ps = preds.get(n) or set()
            if ps:
                inter = set.intersection(*[dom[p] for p in ps])
                new = inter | {n}
            else:
                new = {n}
            if new != dom[n]:
                dom[n] = new
                changed = True
    return dom


def _find_cycles(adj: dict[str, set[str]]) -> list[list[str]]:
    color = {n: 0 for n in adj}
    stack: list[str] = []
    cycles: list[list[str]] = []

    def dfs(u):
        color[u] = 1
        stack.append(u)
        for v in sorted(adj.get(u, ())):  # type: ignore[arg-type]
            if color.get(v, 2) == 1:
                idx = stack.index(v)
                cycles.append(stack[idx:] + [v])
            elif color.get(v, 2) == 0:
                dfs(v)
        stack.pop()
        color[u] = 2

    for n in sorted(adj):
        if color[n] == 0:
            dfs(n)
    seen, uniq = set(), []
    for c in cycles:
        key = frozenset(c)
        if key not in seen:
            seen.add(key)
            uniq.append(c)
    return uniq


# ------------------------------------------------------------------ validation


def validate_layout(fields: list, definition: dict) -> list:
    errors: list = []
    if not has_pages(definition):
        return errors

    pages_list = definition.get("pages")
    if not isinstance(pages_list, list) or not pages_list:
        return [err("pages", "分页表单至少需要一个页面")]

    submit_hint = definition.get("submitPageId")
    page_ids: dict[str, dict] = {}
    for i, p in enumerate(pages_list):
        if not isinstance(p, dict):
            errors.append(err("page_shape", f"第 {i + 1} 个页面不是对象"))
            continue
        extra = set(p) - PAGE_KEYS
        if extra:
            errors.append(err("page_shape", f"页面包含不支持的属性 {sorted(extra)}（不支持脚本跳转）", pageId=p.get("id")))
        pid = p.get("id")
        if not isinstance(pid, str) or not pid.strip():
            errors.append(err("page_id", f"第 {i + 1} 个页面缺少 id"))
            continue
        if pid in page_ids:
            errors.append(err("page_dup", f"页面 id 重复: {pid}", pageId=pid))
        page_ids[pid] = p
        if not isinstance(p.get("title", ""), str):
            errors.append(err("page_title", f"页面 {pid} 的标题必须是字符串", pageId=pid))
        order = p.get("order")
        if order is not None and (not isinstance(order, int) or isinstance(order, bool) or order < 0):
            errors.append(err("page_order", f"页面 {pid} 的 order 必须是非负整数", pageId=pid))
        edges = p.get("edges", [])
        if not isinstance(edges, list):
            errors.append(err("page_edges", f"页面 {pid} 的 edges 必须是数组", pageId=pid))
            edges = []
        edge_ids = set()
        for j, e in enumerate(edges):
            if not isinstance(e, dict):
                errors.append(err("edge_shape", f"页面 {pid} 的第 {j + 1} 条边不是对象", pageId=pid))
                continue
            extra = set(e) - EDGE_KEYS
            if extra:
                errors.append(err("edge_shape", f"页面 {pid} 的边含不支持的属性 {sorted(extra)}（不支持脚本跳转）", pageId=pid))
            eid = e.get("id")
            if not isinstance(eid, str) or not eid.strip():
                errors.append(err("edge_id", f"页面 {pid} 的第 {j + 1} 条边缺少 id", pageId=pid))
            elif eid in edge_ids:
                errors.append(err("edge_dup", f"页面 {pid} 的边 id 重复: {eid}", pageId=pid))
            else:
                edge_ids.add(eid)
            if not isinstance(e.get("to"), str):
                errors.append(err("edge_to", f"页面 {pid} 的边缺少目标页面", pageId=pid))
            if e.get("when") is None or not is_condition_shape_ok(e.get("when")):
                errors.append(err("edge_condition", f"页面 {pid} 的条件边 {eid} 需要一个合法的非空条件", pageId=pid))
            elif _count_nodes(e.get("when")) > MAX_CONDITION_NODES:
                errors.append(err("edge_condition_size", f"页面 {pid} 的边 {eid} 条件过于复杂", pageId=pid))
        if not isinstance(p.get("defaultTo"), str):
            # The submit page has no outgoing edge; every other page needs a
            # unique default edge as its fallback.
            if pid != submit_hint:
                errors.append(err("page_default", f"页面 {pid} 缺少唯一的默认边 defaultTo", pageId=pid))

    pages, ordered, entry, submit = _layout(definition)
    if not ordered:
        return errors
    if entry not in page_ids:
        errors.append(err("entry_page", f"入口页面 {entry!r} 不存在"))
    if not submit or submit not in page_ids:
        errors.append(err("submit_page", f"提交页面 {submit!r} 不存在"))
        return errors

    # Referential integrity of edge targets.
    for pid, p in page_ids.items():
        for e in (p.get("edges") or []) if isinstance(p.get("edges"), list) else []:
            if isinstance(e, dict) and isinstance(e.get("to"), str) and e["to"] not in page_ids:
                errors.append(err("edge_target", f"页面 {pid} 的边指向未知页面 {e['to']}", pageId=pid, to=e["to"]))
        d = p.get("defaultTo")
        if isinstance(d, str) and d not in page_ids:
            errors.append(err("edge_target", f"页面 {pid} 的默认边指向未知页面 {d}", pageId=pid, to=d))

    if submit in page_ids:
        sp = page_ids[submit]
        if sp.get("edges") or sp.get("defaultTo"):
            errors.append(err("submit_has_edges", "提交页面不能再有出边", pageId=submit))

    adj = _adjacency(page_ids)
    for cyc in _find_cycles(adj):
        errors.append(err("route_cycle", "页面路由存在环: " + " → ".join(cyc), cycle=cyc))

    if entry in page_ids:
        reach = _reachable_from(adj, entry)
        for pid in sorted(page_ids):
            if pid not in reach:
                errors.append(err("page_unreachable", f"页面 {pid} 从入口无法到达", pageId=pid))
        can = _can_reach(adj, submit) if submit in page_ids else set()
        for pid in sorted(page_ids):
            if pid != submit and pid not in can:
                errors.append(err("page_dead_end", f"页面 {pid} 无法通向提交页", pageId=pid))

    # Field <-> page mapping.
    fields_by_id = {f.get("id"): f for f in fields if isinstance(f, dict)}
    referenced_pages: set[str] = set()
    for f in fields:
        if not isinstance(f, dict):
            continue
        fid = f.get("id")
        pid = f.get("pageId")
        if not isinstance(pid, str) or pid not in page_ids:
            errors.append(err("field_page", f"字段 {fid} 必须属于一个已定义的页面 pageId", fieldId=fid))
        else:
            referenced_pages.add(pid)
    for pid in sorted(page_ids):
        if pid == submit:
            if (page_field_map(definition).get(pid)):
                errors.append(err("submit_page_fields", "提交页面不应承载填写字段", pageId=pid))
            continue
        if pid not in referenced_pages:
            errors.append(err("empty_page", f"页面 {pid} 没有任何字段", pageId=pid))

    if errors:
        return errors

    dom = _dominators(adj, entry)

    # Routing edges may only read fields on dominating pages or the same page.
    for pid, p in page_ids.items():
        for e in (p.get("edges") or []) if isinstance(p.get("edges"), list) else []:
            if not isinstance(e, dict) or not is_condition_shape_ok(e.get("when")) or e.get("when") is None:
                continue
            refs: set[str] = set()
            _refs(e.get("when"), refs)
            for ref in refs:
                rf = fields_by_id.get(ref)
                if rf is None:
                    errors.append(err("unknown_ref", f"页面 {pid} 的边引用了未知字段 {ref}", pageId=pid, refId=ref))
                    continue
                q = rf.get("pageId")
                if q != pid and q not in dom.get(pid, set()):
                    errors.append(
                        err(
                            "edge_ref_not_mustpass",
                            f"页面 {pid} 的路由条件引用了字段 {ref}（位于页面 {q}），但页面 {q} 并非每次到达 {pid} 前的必经页面",
                            pageId=pid,
                            refId=ref,
                            refPage=q,
                        )
                    )
                _check_operand_types(e.get("when"), ref, rf, pid, errors)

    # Field display conditions follow the same must-pass rule.
    for f in fields:
        if not isinstance(f, dict) or not is_condition_shape_ok(f.get("condition")):
            continue
        fid = f.get("id")
        owner_page = f.get("pageId")
        refs = set()
        _refs(f.get("condition"), refs)
        for ref in refs:
            if ref == fid:
                continue  # self-ref already reported by base validation
            rf = fields_by_id.get(ref)
            if rf is None:
                continue
            q = rf.get("pageId")
            if q != owner_page and q not in dom.get(owner_page, set()):
                errors.append(
                    err(
                        "field_ref_not_mustpass",
                        f"字段 {fid} 的显示条件引用了字段 {ref}（位于页面 {q}），但页面 {q} 并非每次到达 {owner_page} 前的必经页面",
                        fieldId=fid,
                        refId=ref,
                        refPage=q,
                    )
                )
    return errors


# --------------------------------------------------------------------- routing


def _page_effective(definition, fields_by_id, order, acc_eff, answers, page_fids) -> dict:
    """Compute effective values for one page's fields, mutating acc_eff in place.

    Fields are processed in the global topological order so same-page
    dependencies resolve exactly like the shared engine.  Only answers of
    already-visited pages participate because they are the only ones present in
    ``answers`` (the caller passes the active answer set).
    """
    out: dict = {}
    page_set = set(page_fids)
    for fid in order:
        if fid not in page_set:
            continue
        f = fields_by_id[fid]
        if f.get("condition") is None:
            vis = True
        else:
            vis = eng.eval_condition_interpreted(f.get("condition"), acc_eff, fields_by_id)
        if vis:
            ok, val, _c, _m = canonical_value(f, answers.get(fid))
            acc_eff[fid] = val if ok else None
        else:
            acc_eff[fid] = None
        out[fid] = acc_eff[fid]
    return out


def evaluate_route(definition: dict, answers: dict, route: dict) -> dict:
    """Validate answers against a resolved route, page by page.

    Unlike the flat-engine ``evaluate`` (which sees every field as visible
    unless its display condition hides it), a paged form only validates fields
    on pages the route actually visits.  Only values on the legal route count,
    the required check is per visited page, and off-route values are ignored
    (never validated, never submitted).  Result mirrors the flat engine shape so
    the same presentation helpers apply.
    """
    pfm = page_field_map(definition)
    fields_by_id = {f.get("id"): f for f in definition.get("fields") or []}
    from .model import compute_graph

    order = compute_graph(definition.get("fields") or [])["order"]
    answers = answers or {}
    on_route = set(route.get("pages") or [])
    all_visited = [fid for pid in (route.get("pages") or []) for f in pfm.get(pid, []) for fid in [f["id"]]]

    visible: list[str] = []
    effective: dict = {}
    errors: list = []
    for pid in route.get("pages") or []:
        fids = [f["id"] for f in pfm.get(pid, [])]
        vals = _page_effective(definition, fields_by_id, order, effective, answers, fids)
        for fid in fids:
            f = fields_by_id[fid]
            if fid not in vals:
                continue
            visible.append(fid)
            if vals[fid] is not None:
                # Type errors are surfaced by the flat engine; here we only need
                # to keep the canonical value for presentation.
                effective[fid] = vals[fid]
            if vals[fid] is None and f.get("required"):
                errors.append(
                    {
                        "fieldId": fid,
                        "code": "required",
                        "message": f"“{f.get('label', fid)}”为必填，当前显示且未填写",
                    }
                )

    # Type/precision errors on active, visible answers (reuse flat canonicalisation).
    for fid in all_visited:
        if fid not in answers:
            continue
        f = fields_by_id.get(fid)
        if not f:
            continue
        ok, val, code, msg = canonical_value(f, answers[fid])
        if not ok:
            if not any(e["fieldId"] == fid and e["code"] == code for e in errors):
                errors.append({"fieldId": fid, "code": code, "message": msg})
            effective.pop(fid, None)
        elif fid in visible:
            effective[fid] = val

    errors.sort(key=lambda e: (fields_by_id[e["fieldId"]].get("position", 0), e["fieldId"], e["code"]))
    visible = [fid for fid in order if fid in set(visible)]
    effective = {fid: effective.get(fid) for fid in visible}
    ignored_hidden = sorted(
        [fid for fid in answers if fields_by_id.get(fid) and fid not in set(visible)],
        key=lambda fid: (fields_by_id[fid].get("position", 0), fid),
    )
    ignored_unknown = sorted([fid for fid in answers if fid not in fields_by_id])
    return {
        "visible": visible,
        "effective": effective,
        "errors": errors,
        "ignoredHidden": ignored_hidden,
        "ignoredUnknown": ignored_unknown,
        "order": order,
        "pages": route.get("pages") or [],
    }


def _choose_edge(page: dict, acc_eff, fields_by_id):
    for e in page.get("edges") or []:
        if eng.eval_condition_interpreted(e.get("when"), acc_eff, fields_by_id):
            return e.get("id"), e.get("to")
    return "default", page.get("defaultTo")


def resolve_route(definition: dict, answers: dict, previous: dict | None = None, changed_field_ids=None) -> dict:
    """Resolve the legal page sequence from the entry page to the submit page.

    ``pageValues`` holds canonical effective values per visited page (used by the
    incremental variant and by landing-page selection).  Only answers belonging
    to visited pages are ever read.
    """
    pages, _ordered, entry, submit = _layout(definition)
    pfm = page_field_map(definition)
    fields_by_id = {f.get("id"): f for f in definition.get("fields") or []}
    from .model import compute_graph

    order = compute_graph(definition.get("fields") or [])["order"]
    answers = answers or {}
    incremental = previous is not None and changed_field_ids is not None

    visited: list[str] = []
    page_values: dict[str, dict] = {}
    acc_eff: dict = {}
    steps: list[dict] = []
    reuse = 0
    start_index = 0
    prev_pages = list(previous.get("pages") or []) if previous else []

    if incremental:
        changed = set(changed_field_ids or [])
        dirty_idx = None
        for i, pid in enumerate(prev_pages):
            if any(f.get("id") in changed for f in pfm.get(pid, [])):
                dirty_idx = i
                break
        if dirty_idx is None:
            # Nothing on the stored path changed: the whole prefix is still valid.
            if prev_pages:
                return {
                    "pages": list(prev_pages),
                    "steps": list(previous.get("steps") or []),
                    "pageValues": {k: dict(v) for k, v in (previous.get("pageValues") or {}).items()},
                    "stats": {
                        "mode": "incremental",
                        "edgesEvaluated": 0,
                        "reusedEdges": max(len(prev_pages) - 1, 0),
                        "reevaluatedEdges": 0,
                        "divergedAt": None,
                    },
                }
            dirty_idx = 0
        start_index = dirty_idx
        # Edges strictly before the dirty page's own exit edge keep their
        # decisions.  The dirty page's exit edge is always recomputed (it may
        # read that page's just-edited fields).  The reuse count is therefore
        # ``max(dirty_idx - 1, 0)`` prefix edges; the recomputed suffix starts at
        # the dirty page itself.
        reuse = max(start_index - 1, 0)
        visited = prev_pages[:start_index]
        for pid in visited:
            vals = dict((previous.get("pageValues") or {}).get(pid, {}))
            page_values[pid] = vals
            acc_eff.update(vals)
        steps = list((previous.get("steps") or [])[:reuse])
        if visited:
            cur = prev_pages[start_index]
        else:
            cur = entry
    else:
        cur = entry

    evaluated = 0
    guard = 0
    while True:
        guard += 1
        if guard > len(pages) + 5:
            break
        if cur is None or cur not in pages:
            break
        if cur in visited:
            # A cycle would have been rejected at publish; stop defensively.
            break
        visited.append(cur)
        vals = _page_effective(
            definition, fields_by_id, order, acc_eff, answers, [f["id"] for f in pfm.get(cur, [])]
        )
        page_values[cur] = vals
        if cur == submit:
            break
        via, to = _choose_edge(pages[cur], acc_eff, fields_by_id)
        evaluated += 1
        steps.append({"page": cur, "to": to, "via": via})
        if to is None:
            break
        cur = to

    total_edges = max(len(visited) - 1, 0)
    if incremental and not any(page_values.get(p) for p in visited[:-1] if p != submit):
        # The caller supplied only the visited page list (no cached page values),
        # so earlier pages have no values to validate against.  Re-derive them
        # from the same answers without changing the routing decisions; stats
        # still describe the incremental reuse/recompute split.
        recomputed = _walk_full(definition, answers, pfm, fields_by_id, order)
        page_values = recomputed["pageValues"]
    return {
        "pages": visited,
        "steps": steps,
        "pageValues": page_values,
        "stats": {
            "mode": "incremental" if incremental else "full",
            "edgesEvaluated": evaluated,
            "reusedEdges": reuse if incremental else 0,
            "reevaluatedEdges": evaluated,
            "divergedAt": start_index if incremental else None,
        },
    }


def _walk_full(definition, answers, pfm, fields_by_id, order) -> dict:
    """Pure full walk ignoring any previous path (values only)."""
    pages, _ordered, entry, submit = _layout(definition)
    values: dict[str, dict] = {}
    acc: dict = {}
    cur = entry
    visited = []
    guard = 0
    while cur in pages and cur not in visited and guard < len(pages) + 5:
        guard += 1
        visited.append(cur)
        values[cur] = _page_effective(definition, fields_by_id, order, acc, answers, [f["id"] for f in pfm.get(cur, [])])
        if cur == submit:
            break
        _via, cur = _choose_edge(pages[cur], acc, fields_by_id)
    return {"pages": visited, "pageValues": values}


def route_is_legal(route: dict, submit: str) -> bool:
    pages = route.get("pages") or []
    return bool(pages) and pages[-1] == submit and len(pages) == len(set(pages))


def present_route(definition: dict, route: dict) -> dict:
    """Convert canonical decimal minor values to display strings for the API."""
    from .decimal_util import format_minor

    fields_by_id = {f.get("id"): f for f in definition.get("fields") or []}
    pv = {}
    for pid, vals in (route.get("pageValues") or {}).items():
        out = {}
        for fid, val in vals.items():
            f = fields_by_id.get(fid)
            if f and f.get("type") == "decimal" and val is not None:
                out[fid] = format_minor(val, f.get("scale", 0))
            else:
                out[fid] = val
        pv[pid] = out
    return {
        "pages": route.get("pages") or [],
        "steps": route.get("steps") or [],
        "pageValues": pv,
        "stats": route.get("stats") or {},
    }


def active_answers(definition: dict, answers: dict, route: dict) -> tuple[dict, dict]:
    """Split answers into (active, stashed) by page membership of the route.

    Values belonging to pages that were dropped from the route never take part
    in evaluation or submission; the caller may persist them as a local stash.
    """
    on_route = set(route.get("pages") or [])
    active, stashed = {}, {}
    for fid, val in (answers or {}).items():
        f = next((x for x in definition.get("fields") or [] if x.get("id") == fid), None)
        if f is None:
            # Unknown field: keep it out of active answers.
            stashed[fid] = val
            continue
        if f.get("pageId") in on_route:
            active[fid] = val
        else:
            stashed[fid] = val
    return active, stashed


def page_errors(definition: dict, fields_by_id: dict, values: dict, page_fids: list[str]) -> list[dict]:
    errs = []
    for fid in page_fids:
        f = fields_by_id.get(fid)
        if not f:
            continue
        v = values.get(fid)
        if v is None and f.get("required"):
            errs.append({"fieldId": fid, "code": "required", "message": f"“{f.get('label', fid)}”为必填，当前显示且未填写"})
    return errs


def landing_page(definition: dict, route: dict, current_page: str | None) -> tuple[str, str]:
    """Where to place the filler after a reroute.

    Returns (pageId, reason).  If the current page is still on the legal route it
    is kept (back navigation / same page edits).  Otherwise the filler lands on
    the earliest page that now needs refilling rather than forcing the old page
    number.
    """
    pages = route.get("pages") or []
    _, _ordered, _entry, submit = _layout(definition)
    if current_page in pages:
        return current_page, "kept"
    pfm = page_field_map(definition)
    fields_by_id = {f.get("id"): f for f in definition.get("fields") or []}
    for pid in pages:
        if pid == submit:
            continue
        if page_errors(definition, fields_by_id, route.get("pageValues", {}).get(pid, {}), [f["id"] for f in pfm.get(pid, [])]):
            return pid, "earliest_refill"
    # No page needs refilling: resume at the page after the last valid one.
    if pages:
        return pages[-1], "submit"
    return submit or "", "submit"
