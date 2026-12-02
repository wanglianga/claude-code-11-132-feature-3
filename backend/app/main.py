"""FastAPI application for the conditional registration form platform."""
from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import Any

from . import auth, db
from .core import engine as eng
from .core import pages as pages_core
from .core.model import compute_graph, validate_definitions
from .core.seed import HOUSEHOLD_FORM_ID, TWENTY_FORM_ID, WIZARD_FORM_ID, sample_definition
from .services import forms as forms_svc
from .services import drafts as drafts_svc
from .services import submissions as subs_svc
from .services import bench as bench_svc
from .spa import mount_spa
from . import openapi as openapi_doc

ENGINE_LABEL = "interpreted+compiled-verified"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.get_pool()
    forms_svc.bootstrap_sample()
    yield
    db.close_pool()


app = FastAPI(title="条件登记表平台 API", version="1.0.0", lifespan=lifespan)
openapi_doc.install(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class DefinitionBody(BaseModel):
    name: str = Field(default="未命名登记表", max_length=120)
    description: str = Field(default="", max_length=2000)
    definition: dict[str, Any]


class SaveDraftBody(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    definition: dict[str, Any]


class ValidateBody(BaseModel):
    definition: dict[str, Any]


class AnswersBody(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)


class CreateDraftBody(BaseModel):
    versionId: str
    answers: dict[str, Any] = Field(default_factory=dict)
    stash: dict[str, Any] = Field(default_factory=dict)


class SaveDraftStateBody(BaseModel):
    expectedRevision: int
    answers: dict[str, Any] = Field(default_factory=dict)
    stash: dict[str, Any] = Field(default_factory=dict)
    currentPage: str | None = None


class SubmitBody(BaseModel):
    requestNo: str = Field(min_length=1, max_length=64)
    draftRevision: int
    versionId: str | None = None
    answers: dict[str, Any] = Field(default_factory=dict)
    stash: dict[str, Any] = Field(default_factory=dict)
    # Client's claimed legal page sequence (optional): the server independently
    # recomputes the route and rejects any mismatch as a forged jump.
    visitedPath: list[str] | None = None


class RouteBody(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)
    previousPath: list[str] | None = None
    changedFieldIds: list[str] | None = None
    currentPage: str | None = None
    mode: str = Field(default="auto")  # "auto" | "full" | "incremental"


class BenchBody(BaseModel):
    fills: int = Field(default=2000, ge=10, le=20000)


@app.get("/api/health")
def health():
    with db.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    return {"ok": True}


@app.get("/api/accounts")
def accounts():
    return {
        "accounts": [
            {"username": k, "displayName": v["name"], "role": v["role"], "password": v["password"]}
            for k, v in auth.ACCOUNTS.items()
        ]
    }


@app.get("/api/me")
def me(user=Depends(auth.current_user)):
    return user


@app.get("/api/meta")
def meta():
    return {
        "agency": "虚构示例登记处（非真实政务系统）",
        "noticeNo": "XJ-2026-0001",
        "engine": ENGINE_LABEL,
        "sampleFormId": str(HOUSEHOLD_FORM_ID),
        "wizardFormId": str(WIZARD_FORM_ID),
        "twentyPageFormId": str(TWENTY_FORM_ID),
    }


# --------------------------------------------------------------------- forms


@app.get("/api/forms")
def list_forms(user=Depends(auth.current_user)):
    return {"forms": forms_svc.list_forms()}


@app.post("/api/forms", status_code=201)
def create_form(body: DefinitionBody, user=Depends(auth.current_user)):
    if user["role"] != "designer":
        raise HTTPException(403, {"code": "role", "message": "仅设计者可创建登记表"})
    errors = validate_definitions(body.definition.get("fields") or [], body.definition)
    if errors:
        raise HTTPException(422, {"code": "invalid_definition", "errors": errors})
    return forms_svc.create_form(body.name, body.description, body.definition, user["username"])


@app.get("/api/forms/{form_id}")
def get_form(form_id: str, user=Depends(auth.current_user)):
    return forms_svc.get_form(form_id)


@app.put("/api/forms/{form_id}/draft")
def save_form_draft(form_id: str, body: SaveDraftBody, user=Depends(auth.current_user)):
    if user["role"] != "designer":
        raise HTTPException(403, {"code": "role", "message": "仅设计者可编辑登记表"})
    errors = validate_definitions(body.definition.get("fields") or [], body.definition)
    if errors:
        raise HTTPException(422, {"code": "invalid_definition", "errors": errors})
    return forms_svc.save_draft(form_id, body.name, body.description, body.definition, user["username"])


@app.post("/api/forms/{form_id}/validate")
def validate_form(form_id: str, body: ValidateBody, user=Depends(auth.current_user)):
    fields = body.definition.get("fields") or []
    errors = validate_definitions(fields, body.definition)
    graph = compute_graph(fields) if fields and not errors else {"deps": {}, "order": []}
    return {"errors": errors, "graph": graph}


@app.post("/api/forms/{form_id}/publish")
def publish_form(form_id: str, user=Depends(auth.current_user)):
    if user["role"] != "designer":
        raise HTTPException(403, {"code": "role", "message": "仅设计者可发布登记表"})
    return forms_svc.publish(form_id, user["username"])


@app.get("/api/forms/{form_id}/versions")
def list_versions(form_id: str, user=Depends(auth.current_user)):
    return {"versions": forms_svc.list_versions(form_id)}


@app.get("/api/versions/{version_id}")
def get_version(version_id: str, user=Depends(auth.current_user)):
    return forms_svc.get_version(version_id)


@app.post("/api/versions/{version_id}/plan/rebuild")
def rebuild_plan(version_id: str, user=Depends(auth.current_user)):
    return forms_svc.rebuild_plan(version_id, user["username"])


@app.post("/api/versions/{version_id}/evaluate")
def evaluate_version(version_id: str, body: AnswersBody, user=Depends(auth.current_user)):
    """Server-side review: returns the effective set for arbitrary answers."""
    version = forms_svc.get_version_raw(version_id)
    plan = forms_svc.get_plan(version_id)
    result = eng.evaluate(version["definition"], body.answers, plan=plan)
    return eng.present_result(version["definition"], result)


@app.post("/api/versions/{version_id}/route")
def route_version(version_id: str, body: RouteBody, user=Depends(auth.current_user)):
    """Reinterpret the page route from the entry page.

    ``mode="full"`` always re-walks the whole route; ``mode="incremental"`` (with
    ``previousPath`` + ``changedFieldIds``) reuses the stored prefix up to the
    earliest affected edge and recomputes only the suffix.  Both return the same
    legal page sequence.
    """
    version = forms_svc.get_version_raw(version_id)
    definition = version["definition"]
    if not pages_core.has_pages(definition):
        raise HTTPException(400, {"code": "not_paged", "message": "该版本不是分页向导"})
    previous = None
    changed = None
    if body.mode == "incremental" and body.previousPath is not None:
        previous = {"pages": body.previousPath, "steps": [], "pageValues": {}}
        changed = body.changedFieldIds or []
    route = pages_core.resolve_route(definition, body.answers, previous=previous, changed_field_ids=changed)
    landing, reason = pages_core.landing_page(definition, route, body.currentPage)
    active, dropped = pages_core.active_answers(definition, body.answers, route)
    out = pages_core.present_route(definition, route)
    out["landing"] = {"page": landing, "reason": reason}
    out["droppedAnswers"] = sorted(dropped)
    out["stash"] = dropped
    # Also report the page-level effective set, which is exactly what submit will see.
    result = pages_core.evaluate_route(definition, active, route)
    out["evaluation"] = eng.present_result(definition, result)
    return out


@app.post("/api/forms/{form_id}/route")
def route_form(form_id: str, body: RouteBody, user=Depends(auth.current_user)):
    """Design-time route preview against the live (possibly unpublished) definition."""
    form = forms_svc.get_form_raw(form_id)
    definition = form.get("definition") or {}
    if not pages_core.has_pages(definition):
        raise HTTPException(400, {"code": "not_paged", "message": "该登记表不是分页向导"})
    previous = None
    changed = None
    if body.mode == "incremental" and body.previousPath is not None:
        previous = {"pages": body.previousPath, "steps": [], "pageValues": {}}
        changed = body.changedFieldIds or []
    route = pages_core.resolve_route(definition, body.answers, previous=previous, changed_field_ids=changed)
    landing, reason = pages_core.landing_page(definition, route, body.currentPage)
    out = pages_core.present_route(definition, route)
    out["landing"] = {"page": landing, "reason": reason}
    return out


@app.get("/api/drafts/{draft_id}/restore")
def restore_draft(draft_id: str, user=Depends(auth.current_user)):
    """Restore a paged draft: re-check the visited path against the current
    definition and land on the earliest page that needs refilling."""
    return drafts_svc.restore_draft(draft_id)


@app.post("/api/forms/{form_id}/preview")
def preview_form(form_id: str, body: AnswersBody, user=Depends(auth.current_user)):
    """Design preview evaluates the live draft definition with interpreted semantics."""
    form = forms_svc.get_form_raw(form_id)
    if not form.get("definition"):
        raise HTTPException(404, {"code": "no_definition", "message": "登记表尚无定义"})
    result = eng.evaluate(form["definition"], body.answers, plan=None)
    return eng.present_result(form["definition"], result)


# --------------------------------------------------------------------- drafts


@app.post("/api/drafts", status_code=201)
def create_draft(body: CreateDraftBody, user=Depends(auth.current_user)):
    return drafts_svc.create_draft(body.versionId, body.answers, body.stash, user["username"])


@app.get("/api/drafts/{draft_id}")
def get_draft(draft_id: str, user=Depends(auth.current_user)):
    return drafts_svc.get_draft(draft_id)


@app.put("/api/drafts/{draft_id}")
def save_draft(draft_id: str, body: SaveDraftStateBody, user=Depends(auth.current_user)):
    return drafts_svc.save_draft(draft_id, body.expectedRevision, body.answers, body.stash, body.currentPage)


# ---------------------------------------------------------------- submissions


@app.post("/api/drafts/{draft_id}/submit")
def submit_draft(draft_id: str, body: SubmitBody, user=Depends(auth.current_user)):
    return subs_svc.submit(
        draft_id,
        body.requestNo,
        body.draftRevision,
        body.answers,
        body.stash,
        user["username"],
        body.versionId,
        body.visitedPath,
    )


@app.get("/api/submissions")
def list_submissions(form_id: str | None = Query(default=None), user=Depends(auth.current_user)):
    return {"submissions": subs_svc.list_submissions(form_id)}


@app.get("/api/submissions/{submission_id}")
def get_submission(submission_id: str, user=Depends(auth.current_user)):
    return subs_svc.get_submission(submission_id)


# ------------------------------------------------------------------- bench


@app.post("/api/versions/{version_id}/bench")
def bench(version_id: str, body: BenchBody, user=Depends(auth.current_user)):
    return bench_svc.run_bench(version_id, body.fills)


@app.get("/api/bench")
def bench_history(user=Depends(auth.current_user)):
    return {"runs": bench_svc.list_runs()}


# Optionally serve the built frontend so a single container exposes UI + API.
mount_spa(app)
