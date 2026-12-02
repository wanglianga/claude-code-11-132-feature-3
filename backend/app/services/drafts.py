"""Draft lifecycle: bound to an immutable version, optimistic saves.

Paged (wizard) drafts additionally keep:
* ``contentAnchor`` — the definition hash of the version they started under, so
  a published revision change is detected and we never silently migrate an
  in-flight fill to a new version.
* ``visitedPath`` / ``currentPage`` — the legal page sequence and where the
  filler sits, so restore can validate the draft against the still-current
  definition before letting it continue.
"""
from __future__ import annotations

import json
import uuid

from fastapi import HTTPException

from ..core import engine as eng
from ..core import pages as pages_core
from ..db import get_pool
from . import forms as forms_svc


def _one(cur):
    cols = [d[0] for d in cur.description]
    row = cur.fetchone()
    return dict(zip(cols, row)) if row else None


def _draft_out(row: dict, version: dict) -> dict:
    definition = version["definition"]
    return {
        "id": str(row["id"]),
        "formId": str(row["form_id"]),
        "versionId": str(row["version_id"]),
        "versionRevision": version["revision"],
        "answers": _answers_to_input(definition, row["answers"] or {}),
        "stash": row["stash"] or {},
        "revision": row["revision"],
        "createdBy": row["created_by"],
        "createdAt": str(row["created_at"]),
        "updatedAt": str(row["updated_at"]),
        "paged": pages_core.has_pages(definition),
        "contentAnchor": row.get("content_anchor") or eng.definition_hash(definition),
        "visitedPath": row.get("visited_path") or [],
        "currentPage": row.get("current_page"),
        "routeWitness": row.get("route_witness"),
    }


def _version_for_draft(version_id: str) -> dict:
    version = forms_svc.get_version_raw(version_id)
    version["definition"] = version["definition"]
    return version


def _route_for(definition: dict, answers: dict, previous=None, changed=None) -> dict:
    return pages_core.resolve_route(definition, answers, previous=previous, changed_field_ids=changed)


def create_draft(version_id, answers, stash, username):
    version = forms_svc.get_version_raw(version_id)
    definition = version["definition"]
    did = uuid.uuid4()
    anchor = eng.definition_hash(definition)
    paged = pages_core.has_pages(definition)
    answers = answers or {}
    visited_path = None
    current_page = None
    witness = None
    evaluation = None
    if paged:
        # Never allow a freshly created draft to start mid-route: any supplied
        # answers are validated against the definition (stale/hidden/unknown
        # ones are kept out of the active set by the fill session) but the route
        # is always interpreted from the entry page.
        answers, dropped = _drop_offroute(definition, answers)
        route = _route_for(definition, answers)
        visited_path = route["pages"]
        current_page = pages_core.landing_page(definition, route, None)[0]
        witness = pages_core.present_route(definition, route)
        stash = dict(stash or {})
        for k, v in dropped.items():
            stash.setdefault(k, v)
    stored = _canonical_answers(definition, answers)
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO draft (id, form_id, version_id, answers, stash, revision, created_by, "
                "content_anchor, visited_path, current_page, route_witness) "
                "VALUES (%s,%s,%s,%s,%s,0,%s,%s,%s,%s,%s)",
                (
                    str(did),
                    version["formId"],
                    version["id"],
                    json.dumps(stored, ensure_ascii=False, default=str),
                    json.dumps(stash, ensure_ascii=False, default=str),
                    username,
                    anchor,
                    json.dumps(visited_path) if visited_path is not None else None,
                    current_page,
                    json.dumps(witness, ensure_ascii=False) if witness else None,
                ),
            )
            cur.execute(
                "SELECT id, form_id, version_id, answers, stash, revision, created_by, created_at, updated_at, "
                "content_anchor, visited_path, current_page, route_witness FROM draft WHERE id=%s",
                (str(did),),
            )
            row = _one(cur)
        conn.commit()
    out = _draft_out(row, version)
    if evaluation is None:
        result = eng.evaluate(definition, answers, plan=None)
        out["evaluation"] = eng.present_result(definition, result)
    if paged:
        out["route"] = witness
    return out


def _drop_offroute(definition: dict, answers: dict):
    """Return (active, dropped) where dropped are answers not on the legal route."""
    route = _route_for(definition, answers)
    return pages_core.active_answers(definition, answers, route)


def _canonical_answers(definition: dict, answers: dict) -> dict:
    """Store logical values. Decimals stored as minor-unit ints."""
    from ..core.decimal_util import canonical_value

    fields_by_id = {f["id"]: f for f in definition.get("fields") or []}
    stored = {}
    for fid, raw in answers.items():
        f = fields_by_id.get(fid)
        if not f:
            stored[fid] = raw
            continue
        ok, val, _code, _msg = canonical_value(f, raw)
        if ok:
            stored[fid] = val
        else:
            stored[fid] = raw
    return stored


def _answers_to_input(definition: dict, stored: dict) -> dict:
    """Convert stored canonical answers back to input literals for evaluation."""
    from ..core.decimal_util import format_minor

    fields_by_id = {f["id"]: f for f in definition.get("fields") or []}
    out = {}
    for fid, val in stored.items():
        f = fields_by_id.get(fid)
        if f and f.get("type") == "decimal" and isinstance(val, int) and not isinstance(val, bool):
            out[fid] = format_minor(val, f["scale"])
        else:
            out[fid] = val
    return out


def get_draft(draft_id: str, evaluate: bool = True) -> dict:
    try:
        uuid.UUID(draft_id)
    except ValueError:
        raise HTTPException(404, {"code": "not_found", "message": "草稿不存在"})
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, form_id, version_id, answers, stash, revision, created_by, created_at, updated_at, "
                "content_anchor, visited_path, current_page, route_witness FROM draft WHERE id=%s",
                (draft_id,),
            )
            row = _one(cur)
    if not row:
        raise HTTPException(404, {"code": "not_found", "message": "草稿不存在"})
    version = forms_svc.get_version_raw(str(row["version_id"]))
    definition = version["definition"]
    out = _draft_out(row, version)

    # Version / anchor check: a draft bound to a definition that no longer
    # matches the latest published version is still readable, but restoring it
    # for continued filling is refused (no auto-migration).
    latest = forms_svc.latest_published_version(str(version["formId"]))
    out["latestVersionId"] = latest["id"] if latest else None
    out["latestRevision"] = latest["revision"] if latest else None
    out["definitionHash"] = eng.definition_hash(definition)

    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, form_id, version_id, answers, created_by, created_at FROM submission "
                "WHERE draft_id=%s AND created_by=%s LIMIT 1",
                (draft_id, out["createdBy"]),
            )
            submitted_row = _one(cur)
    out["submitted"] = submitted_row is not None
    if submitted_row:
        out["submissionId"] = str(submitted_row["id"])

    if evaluate:
        answers_input = _answers_to_input(definition, row["answers"])
        if out["paged"]:
            route = _route_for(definition, answers_input)
            out["route"] = pages_core.present_route(definition, route)
            result = pages_core.evaluate_route(definition, answers_input, route)
            out["evaluation"] = eng.present_result(definition, result)
        else:
            plan = forms_svc.get_plan(str(row["version_id"]))
            result = eng.evaluate(definition, answers_input, plan=plan)
            out["evaluation"] = eng.present_result(definition, result)
    return out


def restore_draft(draft_id: str) -> dict:
    """Restore a paged draft for continued filling.

    Requires the draft to still bind the latest published version and its content
    anchor to match that version.  The stored visited path is re-checked against
    the current definition; the draft is not auto-migrated to a newer version.
    """
    draft = get_draft(draft_id, evaluate=False)
    version = forms_svc.get_version_raw(draft["versionId"])
    definition = version["definition"]
    if not pages_core.has_pages(definition):
        raise HTTPException(400, {"code": "not_paged", "message": "该草稿不是分页向导"})
    if draft.get("submitted") or draft.get("submissionId"):
        raise HTTPException(
            409,
            {
                "code": "already_submitted",
                "message": "该草稿已正式提交，不能继续填写",
                "submissionId": draft.get("submissionId"),
            },
        )
    latest_hash = eng.definition_hash(definition)
    if draft["contentAnchor"] != latest_hash:
        raise HTTPException(
            409,
            {
                "code": "version_changed",
                "message": "草稿绑定的定义内容已变化，无法自动迁移到新版本；请基于最新发布版重新开始",
                "draftVersionId": draft["versionId"],
                "draftAnchor": draft["contentAnchor"],
                "currentAnchor": latest_hash,
            },
        )
    # A newer published version means this draft is stale; restoring it for
    # continued filling would silently carry an old definition forward.  Keep
    # the binding (no auto-migration) and tell the filler to restart.
    latest = forms_svc.latest_published_version(version["formId"])
    if latest and latest["id"] != draft["versionId"]:
        raise HTTPException(
            409,
            {
                "code": "stale_version",
                "message": f"该草稿绑定旧版 v{version['revision']}，当前已发布 v{latest['revision']}；本次填写不会自动迁移，请基于最新版重新开始",
                "draftVersionId": draft["versionId"],
                "latestVersionId": latest["id"],
                "latestRevision": latest["revision"],
            },
        )
    answers = _answers_to_input(definition, draft["answers"] or {})
    stored_path = draft["visitedPath"] or []
    route = _route_for(definition, answers)
    active, dropped = pages_core.active_answers(definition, answers, route)
    stash = dict(draft["stash"] or {})
    for k, v in dropped.items():
        stash.setdefault(k, v)
    landed, reason = pages_core.landing_page(definition, route, draft["currentPage"])
    route["landing"] = {"page": landed, "reason": reason}
    route["pathChanged"] = stored_path != route["pages"]

    # Persist the reconciled route/stash and drop values that left the path.
    stored = _canonical_answers(definition, active)
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE draft SET answers=%s, stash=%s, visited_path=%s, current_page=%s, route_witness=%s, "
                "updated_at=now() WHERE id=%s",
                (
                    json.dumps(stored, ensure_ascii=False, default=str),
                    json.dumps(stash, ensure_ascii=False, default=str),
                    json.dumps(route["pages"]),
                    landed,
                    json.dumps(pages_core.present_route(definition, route), ensure_ascii=False),
                    draft_id,
                ),
            )
        conn.commit()
    out = get_draft(draft_id, evaluate=True)
    out["route"] = pages_core.present_route(definition, route)
    out["landing"] = {"page": landed, "reason": reason}
    out["pathChanged"] = stored_path != route["pages"]
    out["stash"] = stash
    return out


def save_draft(draft_id, expected_revision, answers, stash, current_page_hint=None):
    current = get_draft(draft_id, evaluate=False)
    if current.get("submitted") or current.get("submissionId"):
        raise HTTPException(
            409,
            {
                "code": "already_submitted",
                "message": "该草稿已正式提交，不能继续修改；如需新的申请请重新开始填写",
                "submissionId": current.get("submissionId"),
            },
        )
    if current["revision"] != expected_revision:
        raise HTTPException(
            409,
            {
                "code": "draft_conflict",
                "message": "草稿已在别处保存（并发写冲突），请刷新后再试",
                "currentRevision": current["revision"],
            },
        )
    version = forms_svc.get_version_raw(current["versionId"])
    definition = version["definition"]
    answers = answers or {}
    visited_path = None
    current_page = current.get("currentPage")
    route_out = None
    if current["paged"]:
        previous = None
        if current.get("visitedPath"):
            previous = {"pages": current["visitedPath"], "steps": [], "pageValues": {}}
        active, dropped = pages_core.active_answers(definition, answers, _route_for(definition, answers))
        # Avoid double work: active answers already exclude off-route values.
        merged_stash = dict(stash or {})
        for k, v in dropped.items():
            merged_stash.setdefault(k, v)
        stash = merged_stash
        route = _route_for(definition, active)
        visited_path = route["pages"]
        hinted = current_page_hint if current_page_hint in route["pages"] else current_page
        current_page, _reason = pages_core.landing_page(definition, route, hinted)
        route_out = pages_core.present_route(definition, route)
        answers = active
    stored = _canonical_answers(definition, answers)
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE draft SET answers=%s, stash=%s, revision=revision+1, updated_at=now(), "
                "visited_path=%s, current_page=%s, route_witness=%s "
                "WHERE id=%s AND revision=%s",
                (
                    json.dumps(stored, ensure_ascii=False, default=str),
                    json.dumps(stash or {}, ensure_ascii=False, default=str),
                    json.dumps(visited_path) if visited_path is not None else None,
                    current_page,
                    json.dumps(route_out, ensure_ascii=False) if route_out else None,
                    draft_id,
                    expected_revision,
                ),
            )
            updated = cur.rowcount
        conn.commit()
    if updated == 0:
        raise HTTPException(409, {"code": "draft_conflict", "message": "并发保存冲突，请刷新后再试"})
    out = get_draft(draft_id)
    if route_out is not None:
        out["route"] = route_out
    return out
