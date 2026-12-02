"""Submissions: idempotent by request number, server-side re-run of routing.

For paged (wizard) definitions the server independently reinterprets the page
route from the entry page using only the submitted answers, then accepts only
answers belonging to pages on that legal route.  It rejects:

* a forged jump (submitted visited path / current page that is not on the
  independently computed route), with ``route_mismatch``;
* answers for pages that the route never visits, with ``unvisited_values``;
* if the draft is bound to a different definition anchor than the latest
  published version, ``stale_version``.

Successful paged submissions return a ``pathWitness``: the agreed page sequence
plus the first-holding edge of each step.
"""
from __future__ import annotations

import hashlib
import json
import uuid

from fastapi import HTTPException

from ..core import engine as eng
from ..core import pages as pages_core
from ..db import get_pool
from . import drafts as drafts_svc
from . import forms as forms_svc


def _one(cur):
    cols = [d[0] for d in cur.description]
    row = cur.fetchone()
    return dict(zip(cols, row)) if row else None


def _payload_hash(version_id, draft_revision, answers, stash) -> str:
    payload = {
        "versionId": str(version_id),
        "draftRevision": draft_revision,
        "answers": answers,
        "stash": stash,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _empty_witness(pages: list, steps: list) -> dict:
    return {
        "entryPageId": pages[0] if pages else None,
        "pages": pages,
        "steps": steps,
        "submitPageId": pages[-1] if pages else None,
        "verified": True,
    }


def submit(draft_id, request_no, draft_revision, answers, stash, username, claimed_version_id=None,
           claimed_visited_path=None):
    draft = drafts_svc.get_draft(draft_id, evaluate=False)
    version = forms_svc.get_version_raw(draft["versionId"])
    definition = version["definition"]
    payload_hash = _payload_hash(draft["versionId"], draft_revision, answers, stash)

    # Idempotency check first: identical request returns original result.
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, payload_hash, version_id, answers, effective, created_at, route_witness FROM submission "
                "WHERE created_by=%s AND request_no=%s",
                (username, request_no),
            )
            existing = _one(cur)
    if existing:
        if existing["payload_hash"] != payload_hash:
            raise HTTPException(
                409,
                {
                    "code": "request_conflict",
                    "message": f"请求号 {request_no} 已用于不同内容的提交",
                },
            )
        return {
            "submissionId": str(existing["id"]),
            "idempotentReplay": True,
            "effective": existing["effective"],
            "versionRevision": version["revision"],
            "versionId": draft["versionId"],
            "pathWitness": existing.get("route_witness"),
        }

    if draft["revision"] != draft_revision:
        raise HTTPException(
            409,
            {
                "code": "draft_conflict",
                "message": "草稿修订号不匹配：草稿已被修改，请刷新",
                "currentRevision": draft["revision"],
            },
        )

    if claimed_version_id and claimed_version_id != draft["versionId"]:
        raise HTTPException(
            409,
            {
                "code": "stale_version",
                "message": "提交声明的表单版本与草稿绑定的版本不一致，请重新加载表单",
                "draftVersionId": draft["versionId"],
                "claimedVersionId": claimed_version_id,
            },
        )

    latest = forms_svc.latest_published_version(version["formId"])
    if latest and latest["id"] != draft["versionId"]:
        raise HTTPException(
            409,
            {
                "code": "stale_version",
                "message": f"该草稿绑定的是旧版（v{version['revision']}），当前已发布 v{latest['revision']}；请基于最新版继续填写后提交",
                "draftVersionId": draft["versionId"],
                "latestVersionId": latest["id"],
                "latestRevision": latest["revision"],
            },
        )

    # Content anchor guard: the draft must have started from this exact definition.
    anchor = eng.definition_hash(definition)
    if draft.get("contentAnchor") and draft["contentAnchor"] != anchor:
        raise HTTPException(
            409,
            {
                "code": "version_changed",
                "message": "草稿绑定的定义内容已变化，不能沿用旧填写；请基于最新发布版重新开始",
                "draftAnchor": draft["contentAnchor"],
                "currentAnchor": anchor,
            },
        )

    plan = forms_svc.get_plan(draft["versionId"])
    engine_used = "compiled" if plan else "interpreted"
    answers = answers or {}

    path_witness = None
    route = None
    if pages_core.has_pages(definition):
        # Independent server-side re-run of the route from the entry page.
        route = pages_core.resolve_route(definition, answers)
        if not pages_core.route_is_legal(route, definition.get("submitPageId") or ""):
            raise HTTPException(
                422,
                {
                    "code": "route_incomplete",
                    "message": "按提交答案无法从入口走出通向提交页的合法路径",
                    "route": route["pages"],
                },
            )
        # Forged jump: the client's claimed visited path must be exactly the
        # server's independently derived route.
        if claimed_visited_path is not None and list(claimed_visited_path) != list(route["pages"]):
            raise HTTPException(
                409,
                {
                    "code": "route_mismatch",
                    "message": "提交携带的已访路径与服务端重新计算的路由不一致（疑似伪造跳转）",
                    "claimed": list(claimed_visited_path),
                    "serverRoute": route["pages"],
                },
            )
        on_route = set(route["pages"])
        fields_by_id = {f["id"]: f for f in definition.get("fields") or []}
        unvisited = []
        active = {}
        for fid, val in answers.items():
            f = fields_by_id.get(fid)
            if f is None:
                continue
            if f.get("pageId") in on_route:
                active[fid] = val
            elif val is not None:
                unvisited.append(fid)
        if unvisited:
            raise HTTPException(
                409,
                {
                    "code": "unvisited_values",
                    "message": "提交携带了未访问页面（不在本次合法路径上）的答案",
                    "unvisitedFields": sorted(unvisited),
                    "serverRoute": route["pages"],
                },
            )
        # Re-run page evaluation over the active set only, restricted to the
        # pages on the legal route.
        result = pages_core.evaluate_route(definition, active, route)
        path_witness = {
            "entryPageId": definition.get("entryPageId") or route["pages"][0],
            "submitPageId": definition.get("submitPageId"),
            "pages": route["pages"],
            "steps": route["steps"],
            "verified": True,
        }
    else:
        result = eng.evaluate(definition, answers, plan=plan)

    if result["errors"]:
        raise HTTPException(
            422,
            {
                "code": "validation_failed",
                "message": "提交未通过服务端校验",
                "errors": result["errors"],
                "effective": eng.present_result(definition, result)["effective"],
                **({"pathWitness": path_witness} if path_witness else {}),
            },
        )

    effective_present = eng.present_result(definition, result)["effective"]
    stored = {}
    for fid in result["visible"]:
        val = result["effective"].get(fid)
        if val is None:
            continue
        stored[fid] = val

    sid = uuid.uuid4()
    visited_path = path_witness["pages"] if path_witness else None
    try:
        with get_pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO submission (id,form_id,version_id,version_revision,draft_id,draft_revision,request_no,"
                    "payload_hash,answers,effective,engine_used,created_by,content_anchor,visited_path,route_witness) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        str(sid),
                        version["formId"],
                        draft["versionId"],
                        version["revision"],
                        draft_id,
                        draft_revision,
                        request_no,
                        payload_hash,
                        json.dumps(stored, ensure_ascii=False, default=str),
                        json.dumps(effective_present, ensure_ascii=False),
                        engine_used,
                        username,
                        anchor,
                        json.dumps(visited_path) if visited_path is not None else None,
                        json.dumps(path_witness, ensure_ascii=False) if path_witness else None,
                    ),
                )
            conn.commit()
    except Exception as exc:  # unique race
        with get_pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, payload_hash, effective, route_witness FROM submission WHERE created_by=%s AND request_no=%s",
                    (username, request_no),
                )
                race = _one(cur)
        if race and str(exc).lower().find("unique") >= 0:
            if race["payload_hash"] != payload_hash:
                raise HTTPException(409, {"code": "request_conflict", "message": "并发请求号冲突且内容不同"})
            return {
                "submissionId": str(race["id"]),
                "idempotentReplay": True,
                "effective": race["effective"],
                "versionRevision": version["revision"],
                "pathWitness": race.get("route_witness"),
            }
        raise

    return {
        "submissionId": str(sid),
        "idempotentReplay": False,
        "effective": effective_present,
        "versionId": draft["versionId"],
        "versionRevision": version["revision"],
        "engineUsed": engine_used,
        "ignoredHidden": result["ignoredHidden"],
        "pathWitness": path_witness,
    }


def list_submissions(form_id):
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            q = (
                "SELECT s.id, s.form_id, f.name AS form_name, s.version_id, s.version_revision, s.request_no, "
                "s.engine_used, s.created_by, s.created_at, s.effective, s.visited_path "
                "FROM submission s JOIN form_definition f ON f.id = s.form_id "
            )
            if form_id:
                cur.execute(q + "WHERE s.form_id=%s ORDER BY s.created_at DESC", (form_id,))
            else:
                cur.execute(q + "ORDER BY s.created_at DESC")
            rows = cur.fetchall()
            cols = [d[0] for d in cur.description]
    out = []
    for r in rows:
        d = dict(zip(cols, r))
        d["id"] = str(d["id"])
        d["formId"] = str(d["form_id"])
        d["form_id"] = str(d["form_id"])
        d["versionId"] = str(d["version_id"])
        d["createdAt"] = str(d["created_at"])
        d["visitedPath"] = d.get("visited_path") or []
        out.append(d)
    return out


def get_submission(submission_id):
    try:
        uuid.UUID(submission_id)
    except ValueError:
        raise HTTPException(404, {"code": "not_found", "message": "提交不存在"})
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, form_id, version_id, version_revision, draft_id, draft_revision, request_no, payload_hash, "
                "answers, effective, engine_used, created_by, created_at, route_witness, visited_path FROM submission WHERE id=%s",
                (submission_id,),
            )
            row = _one(cur)
    if not row:
        raise HTTPException(404, {"code": "not_found", "message": "提交不存在"})
    row["id"] = str(row["id"])
    row["formId"] = str(row["form_id"])
    row["versionId"] = str(row["version_id"])
    row["draftId"] = str(row["draft_id"]) if row["draft_id"] else None
    row["createdAt"] = str(row["created_at"])
    row["pathWitness"] = row.get("route_witness")
    row["visitedPath"] = row.get("visited_path") or []
    version = forms_svc.get_version_raw(row["versionId"])
    from .drafts import _answers_to_input

    row["answers"] = _answers_to_input(version["definition"], row["answers"] or {})
    return row
