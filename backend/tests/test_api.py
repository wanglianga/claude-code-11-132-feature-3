"""End-to-end API tests for conditional form semantics."""
import json
import os
import sys
import uuid

os.environ["FORMS_SCHEMA"] = "forms_test"

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core import engine as eng  # noqa: E402
from app.core import pages as pages_core  # noqa: E402
from app.core.model import validate_definitions  # noqa: E402
from app.core.seed import (  # noqa: E402
    HOUSEHOLD_FORM_ID,
    TWENTY_FORM_ID,
    WIZARD_FORM_ID,
    reject_template_definition,
    sample_definition,
    twenty_page_definition,
    wizard_definition,
)
from app import main as appmain  # noqa: E402
from app import db as appdb  # noqa: E402

os.environ.setdefault("FORMS_SCHEMA", "forms_test")


@pytest.fixture(scope="session")
def client():
    appdb.close_pool()
    # Fresh isolated schema for each test session.
    import psycopg

    with psycopg.connect(appdb.DATABASE_URL, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {appdb.FORMS_SCHEMA} CASCADE")
    with TestClient(appmain.app) as c:
        yield c


@pytest.fixture(scope="session")
def house_version(client):
    detail = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()
    return detail["versions"][0]["id"]


def make_draft(client, version_id, answers):
    r = client.post(
        "/api/drafts",
        json={"versionId": version_id, "answers": answers},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_health(client):
    assert client.get("/api/health").json()["ok"] is True


def test_sample_published_with_plan(client, house_version):
    v = client.get(f"/api/versions/{house_version}").json()
    assert v["evalMode"] == "compiled"
    assert v["planStatus"] == "ready"
    assert v["revision"] == 1


def test_engine_equal_interpreted_and_compiled():
    d = sample_definition()
    plan = eng.compile_plan(d)
    ok, detail = eng.verify_plan(d, plan, probes=eng.make_probes(d, 500))
    assert ok, detail


def test_device_carry_then_no_hides_device_no(client, house_version):
    # Fill device first, then change "carry" to false: device_no becomes hidden.
    d = make_draft(client, house_version, {"carry_device": True, "device_no": "D-9", "device_kind": "walker"})
    ev = d["evaluation"]
    assert "device_no" in ev["visible"]
    # Now save with carry=false, keeping device_no in answers -> hidden, ignored.
    r = client.put(
        f"/api/drafts/{d['id']}",
        json={
            "expectedRevision": 0,
            "answers": {"carry_device": False, "device_no": "D-9", "device_kind": "walker", "emergency_contact": "13800000000"},
        },
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["evaluation"]["ignoredHidden"] == ["device_no", "device_kind"]
    assert "device_no" not in saved["evaluation"]["effective"]


def test_submit_strips_hidden_device_no(client, house_version):
    d = make_draft(
        client,
        house_version,
        {"carry_device": False, "device_no": "D-9", "emergency_contact": "13800000000"},
    )
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={
            "requestNo": "REQ-" + str(uuid.uuid4()),
            "draftRevision": 0,
            "answers": {"carry_device": False, "device_no": "D-9", "emergency_contact": "13800000000"},
        },
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "device_no" not in body["effective"]
    assert body["effective"]["carry_device"] is False


def test_required_errors_reported(client, house_version):
    d = make_draft(client, house_version, {"carry_device": True})
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0, "answers": {"carry_device": True}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 422
    err = r.json()["detail"]["errors"]
    ids = {e["fieldId"] for e in err}
    assert {"device_no", "device_kind"} <= ids


def test_decimal_zero_vs_empty_and_precision(client, house_version):
    # quantity 0 hides subsidy even if subsidy provided
    r = client.post(
        f"/api/versions/{house_version}/evaluate",
        json={"answers": {"carry_device": True, "device_no": "x", "device_kind": "other", "quantity": "0", "subsidy_amount": "0.10"}},
        headers={"X-User": "clerk"},
    )
    ev = r.json()
    assert "subsidy_amount" not in ev["visible"]
    assert "subsidy_amount" in ev["ignoredHidden"]
    # quantity empty -> subsidy hidden too
    r2 = client.post(
        f"/api/versions/{house_version}/evaluate",
        json={"answers": {"carry_device": True, "device_no": "x", "device_kind": "other", "subsidy_amount": "0.10"}},
        headers={"X-User": "clerk"},
    )
    assert "subsidy_amount" not in r2.json()["visible"]
    # 0.001 rejected (scale 2)
    r3 = client.post(
        f"/api/versions/{house_version}/evaluate",
        json={"answers": {"carry_device": True, "device_no": "x", "device_kind": "other", "quantity": "1", "subsidy_amount": "0.001"}},
        headers={"X-User": "clerk"},
    )
    errs = r3.json()["errors"]
    assert any(e["fieldId"] == "subsidy_amount" and e["code"] == "decimal_precision" for e in errs)


def test_boolean_false_vs_unanswered(client, house_version):
    # false carry -> device fields hidden, emergency visible; unanswered carry -> device hidden & required
    r = client.post(
        f"/api/versions/{house_version}/evaluate",
        json={"answers": {"carry_device": False, "contact_note": "", "emergency_contact": "E"}},
        headers={"X-User": "clerk"},
    )
    ev = r.json()
    assert "device_no" in ev["ignoredHidden"] or "device_no" not in ev["visible"]
    # carrry false is NOT empty anyway; needs_delivery hidden (requires carry=true)
    assert "needs_delivery" not in ev["visible"]
    # emergency_contact condition: not(carry==true) AND isEmpty(contact_note) -> contact "" is not empty
    assert "emergency_contact" not in ev["visible"] or ev["effective"]["emergency_contact"] == "E"


def test_idempotent_request_returns_same(client, house_version):
    answers = {"carry_device": True, "device_no": "D-1", "device_kind": "wheelchair", "quantity": "2", "needs_delivery": True}
    d = make_draft(client, house_version, answers)
    req = "REQ-" + str(uuid.uuid4())
    body = {"requestNo": req, "draftRevision": 0, "answers": answers}
    r1 = client.post(f"/api/drafts/{d['id']}/submit", json=body, headers={"X-User": "clerk"})
    assert r1.status_code == 200, r1.text
    r2 = client.post(f"/api/drafts/{d['id']}/submit", json=body, headers={"X-User": "clerk"})
    assert r2.status_code == 200
    assert r2.json()["idempotentReplay"] is True
    assert r2.json()["submissionId"] == r1.json()["submissionId"]
    # same request number, different content -> conflict
    body2 = {"requestNo": req, "draftRevision": 0, "answers": {**answers, "device_no": "D-2"}}
    r3 = client.post(f"/api/drafts/{d['id']}/submit", json=body2, headers={"X-User": "clerk"})
    assert r3.status_code == 409
    assert r3.json()["detail"]["code"] in ("request_conflict", "draft_conflict")


def test_concurrent_save_conflict(client, house_version):
    d = make_draft(client, house_version, {"carry_device": True})
    r_a = client.put(f"/api/drafts/{d['id']}", json={"expectedRevision": 0, "answers": {"carry_device": True}}, headers={"X-User": "clerk"})
    assert r_a.status_code == 200
    r_b = client.put(f"/api/drafts/{d['id']}", json={"expectedRevision": 0, "answers": {"carry_device": False}}, headers={"X-User": "clerk"})
    assert r_b.status_code == 409
    assert r_b.json()["detail"]["code"] == "draft_conflict"


def test_cycle_and_unknown_ref_block_publish(client):
    bad = {
        "schemaVersion": 1,
        "fields": [
            {"id": "a", "label": "A", "type": "text", "position": 0, "required": False,
             "condition": {"kind": "isEmpty", "fieldId": "b"}},
            {"id": "b", "label": "B", "type": "text", "position": 1, "required": False,
             "condition": {"kind": "isEmpty", "fieldId": "a"}},
        ],
    }
    r = client.post("/api/forms", json={"name": "循环", "definition": bad}, headers={"X-User": "admin"})
    assert r.status_code == 422
    codes = {e["code"] for e in r.json()["detail"]["errors"]}
    assert "cycle" in codes

    unknown = {
        "schemaVersion": 1,
        "fields": [
            {"id": "a", "label": "A", "type": "text", "position": 0, "required": False,
             "condition": {"kind": "equals", "fieldId": "ghost", "operand": "x"}},
        ],
    }
    r2 = client.post("/api/forms", json={"name": "未知", "definition": unknown}, headers={"X-User": "admin"})
    assert r2.status_code == 422
    assert "unknown_ref" in {e["code"] for e in r2.json()["detail"]["errors"]}


def test_publish_creates_immutable_version(client):
    form = client.get("/api/forms").json()
    vid = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()["versions"][0]["id"]
    before = client.get(f"/api/versions/{vid}").json()["definition"]
    # existing submissions keep old version even after editing draft definition
    d = make_draft(client, vid, {"carry_device": True, "device_no": "OLD", "device_kind": "other"})
    # mutate the live definition (add a new field) via draft save
    live = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()["definition"]
    mutated = json.loads(json.dumps(live))
    mutated["fields"].append({"id": "new_note", "label": "新增", "type": "text", "position": 90, "required": False, "condition": None})
    r = client.put(f"/api/forms/{HOUSEHOLD_FORM_ID}/draft", json={"definition": mutated}, headers={"X-User": "admin"})
    assert r.status_code == 200
    # version unchanged
    after = client.get(f"/api/versions/{vid}").json()["definition"]
    assert after == before
    pub = client.post(f"/api/forms/{HOUSEHOLD_FORM_ID}/publish", headers={"X-User": "admin"})
    assert pub.status_code == 200, pub.text
    assert pub.json()["revision"] == 2
    # old draft still bound to old version
    dget = client.get(f"/api/drafts/{d['id']}").json()
    assert dget["versionId"] == vid


def test_hidden_value_forgery_rejected(client):
    # Client tries to sneak a hidden device_no on carry=false; server drops it.
    latest = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()["versions"][0]["id"]
    d = make_draft(client, latest, {"carry_device": False, "emergency_contact": "139"})
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0,
              "answers": {"carry_device": False, "device_no": "FORGED", "emergency_contact": "139"}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 200
    eff = r.json()["effective"]
    assert "device_no" not in eff
    assert "device_no" in r.json()["ignoredHidden"]


def test_bench_runs(client):
    latest = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()["versions"][0]["id"]
    r = client.post(f"/api/versions/{latest}/bench", json={"fills": 100}, headers={"X-User": "admin"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["branches"] == 20
    assert b["consistent"] is True


def test_hidden_ref_reads_empty_and_empty_distinct():
    defn = {
        "schemaVersion": 1,
        "fields": [
            {"id": "a", "label": "A", "position": 0, "type": "boolean", "required": False, "condition": None},
            {"id": "b", "label": "B", "position": 1, "type": "text", "required": False,
             "condition": {"kind": "equals", "fieldId": "a", "operand": True}},
            {"id": "c", "label": "C", "position": 2, "type": "text", "required": False,
             "condition": {"kind": "equals", "fieldId": "b", "operand": "x"}},
            {"id": "d", "label": "D", "position": 3, "type": "text", "required": False,
             "condition": {"kind": "isEmpty", "fieldId": "b"}},
        ],
    }
    r = eng.evaluate(defn, {"a": False, "b": "x"})
    assert "b" not in r["visible"]
    assert "c" not in r["visible"]
    assert "d" in r["visible"]


def test_stale_version_submission_rejected(client):
    tmp = client.post(
        "/api/forms",
        json={
            "name": "临时旧版",
            "definition": {
                "schemaVersion": 1,
                "fields": [
                    {"id": "flag", "label": "开关", "position": 0, "type": "boolean", "required": True, "condition": None}
                ],
            },
        },
        headers={"X-User": "admin"},
    )
    assert tmp.status_code == 201, tmp.text
    fid = tmp.json()["id"]
    v1 = client.post(f"/api/forms/{fid}/publish", headers={"X-User": "admin"}).json()
    d = make_draft(client, v1["id"], {"flag": False})
    current = client.get(f"/api/forms/{fid}").json()
    defn = current["definition"]
    defn["fields"].append({"id": "extra", "label": "新增", "position": 1, "type": "text", "required": False, "condition": None})
    client.put(f"/api/forms/{fid}/draft", json={"definition": defn}, headers={"X-User": "admin"})
    v2 = client.post(f"/api/forms/{fid}/publish", headers={"X-User": "admin"}).json()
    assert v2["revision"] == 2
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0, "versionId": v1["id"],
              "answers": {"flag": False}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "stale_version"


def test_plan_rebuild_verifies_against_interpretation(client, house_version):
    r = client.post(f"/api/versions/{house_version}/plan/rebuild", headers={"X-User": "admin"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["verifiedProbes"] > 0


def test_backend_matches_shared_parity_fixtures():
    import pathlib

    path = pathlib.Path(__file__).resolve().parents[2] / "shared" / "parity-fixtures.json"
    if not path.exists():
        pytest.skip("run backend/scripts/gen_parity.py first")
    fx = json.loads(path.read_text(encoding="utf-8"))
    defs = fx["definitions"]
    for i, case in enumerate(fx["cases"]):
        r = eng.evaluate(defs[case["definition"]], case["answers"])
        presented = eng.present_result(defs[case["definition"]], r)
        assert r["visible"] == case["visible"], i
        assert presented["effective"] == case["effective"], i
        assert [{"fieldId": e["fieldId"], "code": e["code"]} for e in r["errors"]] == case["errors"], i
        assert r["ignoredHidden"] == case["ignoredHidden"], i


# --------------------------------------------------------------- paged wizard


def _person_answers():
    return {"applicant_type": "person", "person_name": "N", "person_id": "I"}


def _org_answers():
    return {"applicant_type": "org", "org_name": "O", "org_code": "C", "handler_name": "H", "handler_phone": "P"}


def test_wizard_and_twenty_samples_seeded(client):
    forms = client.get("/api/forms").json()["forms"]
    ids = {str(f["id"]) for f in forms}
    assert str(WIZARD_FORM_ID) in ids
    assert str(TWENTY_FORM_ID) in ids
    w = client.get(f"/api/forms/{WIZARD_FORM_ID}").json()
    assert w["paged"] is True
    assert w["validationErrors"] == []
    assert [p["id"] for p in w["layout"]["pages"]] == ["p_intro", "p_person", "p_org", "p_handler", "p_confirm", "p_submit"]


def test_route_person_skips_handler_org_visits_it(client, house_version):
    v = client.get(f"/api/forms/{WIZARD_FORM_ID}").json()["versions"][0]["id"]
    rp = client.post(f"/api/versions/{v}/route", json={"answers": _person_answers(), "mode": "full"}, headers={"X-User": "clerk"}).json()
    assert rp["pages"] == ["p_intro", "p_person", "p_confirm", "p_submit"]
    assert "p_handler" not in rp["pages"]
    ro = client.post(f"/api/versions/{v}/route", json={"answers": _org_answers(), "mode": "full"}, headers={"X-User": "clerk"}).json()
    assert ro["pages"] == ["p_intro", "p_org", "p_handler", "p_confirm", "p_submit"]


def test_incremental_and_full_reroute_agree(client):
    v = client.get(f"/api/forms/{WIZARD_FORM_ID}").json()["versions"][0]["id"]
    prev = client.post(f"/api/versions/{v}/route", json={"answers": _org_answers(), "mode": "full"}, headers={"X-User": "clerk"}).json()["pages"]
    inc = client.post(
        f"/api/versions/{v}/route",
        json={"answers": _person_answers(), "mode": "incremental", "previousPath": prev, "changedFieldIds": ["applicant_type"], "currentPage": "p_org"},
        headers={"X-User": "clerk"},
    ).json()
    full = client.post(f"/api/versions/{v}/route", json={"answers": _person_answers(), "mode": "full"}, headers={"X-User": "clerk"}).json()
    assert inc["pages"] == full["pages"]
    assert inc["stats"]["mode"] == "incremental"


def test_org_to_person_drops_handler_answers_and_submits_person_only(client):
    v = client.get(f"/api/forms/{WIZARD_FORM_ID}").json()["versions"][0]["id"]
    mixed = {**_person_answers(), "handler_name": "H", "handler_phone": "P"}
    d = client.post("/api/drafts", json={"versionId": v, "answers": mixed}, headers={"X-User": "clerk"}).json()
    # The handler answers are off-route -> stashed locally, not active.
    assert "handler_name" in d["stash"]
    assert d["route"]["pages"] == ["p_intro", "p_person", "p_confirm", "p_submit"]
    # Submit the dirty answers directly -> rejected as unvisited values.
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0, "answers": mixed, "stash": {}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "unvisited_values"
    # Clean submit succeeds with a path witness.
    r2 = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={
            "requestNo": "REQ-" + str(uuid.uuid4()),
            "draftRevision": 0,
            "answers": _person_answers(),
            "stash": {},
            "visitedPath": ["p_intro", "p_person", "p_confirm", "p_submit"],
        },
        headers={"X-User": "clerk"},
    )
    assert r2.status_code == 200, r2.text
    body = r2.json()
    assert body["pathWitness"]["pages"] == ["p_intro", "p_person", "p_confirm", "p_submit"]
    assert "handler_name" not in body["effective"]


def test_forged_visited_path_rejected(client):
    v = client.get(f"/api/forms/{WIZARD_FORM_ID}").json()["versions"][0]["id"]
    d = client.post("/api/drafts", json={"versionId": v, "answers": _person_answers()}, headers={"X-User": "clerk"}).json()
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={
            "requestNo": "REQ-" + str(uuid.uuid4()),
            "draftRevision": 0,
            "answers": _person_answers(),
            "stash": {},
            "visitedPath": ["p_intro", "p_confirm", "p_submit"],
        },
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "route_mismatch"
    assert detail["serverRoute"] == ["p_intro", "p_person", "p_confirm", "p_submit"]


def test_submitted_draft_is_frozen(client):
    v = client.get(f"/api/forms/{WIZARD_FORM_ID}").json()["versions"][0]["id"]
    d = client.post("/api/drafts", json={"versionId": v, "answers": _person_answers()}, headers={"X-User": "clerk"}).json()
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0, "answers": _person_answers(), "stash": {}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 200, r.text
    r2 = client.put(f"/api/drafts/{d['id']}", json={"expectedRevision": 0, "answers": _person_answers(), "stash": {}}, headers={"X-User": "clerk"})
    assert r2.status_code == 409
    assert r2.json()["detail"]["code"] == "already_submitted"
    r3 = client.get(f"/api/drafts/{d['id']}/restore", headers={"X-User": "clerk"})
    assert r3.status_code == 409
    assert r3.json()["detail"]["code"] == "already_submitted"


def test_publish_rejects_field_reading_sibling_branch():
    d = reject_template_definition()
    errs = validate_definitions(d["fields"], d)
    codes = {e["code"] for e in errs}
    assert "field_ref_not_mustpass" in codes
    assert "edge_ref_not_mustpass" in codes
    bad = next(e for e in errs if e["code"] == "field_ref_not_mustpass")
    assert bad["refPage"] == "q_a"


def test_publish_rejects_route_cycle_and_dead_end():
    cyc = {
        "schemaVersion": 1,
        "entryPageId": "a",
        "submitPageId": "s",
        "pages": [
            {"id": "a", "title": "A", "order": 0,
             "edges": [{"id": "back", "when": {"kind": "equals", "fieldId": "f", "operand": True}, "to": "a"}],
             "defaultTo": "b"},
            {"id": "b", "title": "B", "order": 1, "edges": [], "defaultTo": "s"},
            {"id": "s", "title": "S", "order": 2, "edges": [], "defaultTo": None},
        ],
        "fields": [{"id": "f", "label": "F", "position": 0, "pageId": "a", "type": "boolean", "required": True, "condition": None}],
    }
    codes = {e["code"] for e in validate_definitions(cyc["fields"], cyc)}
    assert "route_cycle" in codes

    dead = {
        "schemaVersion": 1,
        "entryPageId": "a",
        "submitPageId": "s",
        "pages": [
            {"id": "a", "title": "A", "order": 0, "edges": [], "defaultTo": "b"},
            {"id": "b", "title": "B", "order": 1, "edges": [], "defaultTo": "b"},  # dead end, self-loop
            {"id": "s", "title": "S", "order": 2, "edges": [], "defaultTo": None},
        ],
        "fields": [
            {"id": "fa", "label": "FA", "position": 0, "pageId": "a", "type": "text", "required": False, "condition": None},
            {"id": "fb", "label": "FB", "position": 1, "pageId": "b", "type": "text", "required": False, "condition": None},
        ],
    }
    codes2 = {e["code"] for e in validate_definitions(dead["fields"], dead)}
    assert "route_cycle" in codes2 or "page_dead_end" in codes2


def test_twenty_page_edit_two_versus_last_scope():
    tw = twenty_page_definition()
    filler = {f["id"]: "x" for f in tw["fields"] if f["id"].endswith("_v")}
    base = dict(filler, p2_mode="full", p18_shortcut=False)
    start = pages_core.resolve_route(tw, base)
    last = pages_core.resolve_route(tw, dict(base, p18_shortcut=True), previous=start, changed_field_ids=["p18_shortcut"])
    early = pages_core.resolve_route(tw, dict(base, p2_mode="skip"), previous=start, changed_field_ids=["p2_mode"])
    # Both agree with a fresh full reroute.
    assert last["pages"] == pages_core.resolve_route(tw, dict(base, p18_shortcut=True))["pages"]
    assert early["pages"] == pages_core.resolve_route(tw, dict(base, p2_mode="skip"))["pages"]
    # Editing the last page reuses more of the prefix than editing page 2.
    assert last["stats"]["reusedEdges"] > early["stats"]["reusedEdges"]
    assert "w19" not in last["pages"]
    assert "w03" not in early["pages"]


def test_route_parity_fixtures_match_backend():
    import pathlib

    path = pathlib.Path(__file__).resolve().parents[2] / "shared" / "parity-fixtures.json"
    if not path.exists():
        pytest.skip("run backend/scripts/gen_parity.py first")
    fx = json.loads(path.read_text(encoding="utf-8"))
    defs = fx["routeDefinitions"]
    for i, case in enumerate(fx["routeCases"]):
        r = pages_core.resolve_route(defs[case["definition"]], case["answers"])
        assert r["pages"] == case["pages"], i


def test_landing_moves_to_earliest_refill_when_current_page_removed():
    tw = twenty_page_definition()
    base = {f["id"]: "x" for f in tw["fields"] if f["id"].endswith("_v")}
    base["p2_mode"] = "skip"
    base["p18_shortcut"] = False
    # Drop early answers so a refill is genuinely required.
    for k in ("p4_v", "p5_v"):
        base.pop(k, None)
    route = pages_core.resolve_route(tw, base)
    assert "w03" not in route["pages"]
    # Filler was on w03 (now off-route) -> lands on the earliest page needing refill.
    page, reason = pages_core.landing_page(tw, route, "w03")
    assert page == "w04"
    assert reason == "earliest_refill"
    # If the current page is still on the route, it is kept.
    kept, why = pages_core.landing_page(tw, route, "w05")
    assert kept == "w05" and why == "kept"


def test_route_edges_reject_script_keys():
    bad = wizard_definition()
    bad["pages"][0]["edges"][0]["script"] = "goto('p_submit')"
    codes = {e["code"] for e in validate_definitions(bad["fields"], bad)}
    assert "edge_shape" in codes


def test_field_must_belong_to_page():
    bad = wizard_definition()
    del bad["fields"][0]["pageId"]
    codes = {e["code"] for e in validate_definitions(bad["fields"], bad)}
    assert "field_page" in codes


def test_paged_submit_reports_required_only_on_route(client):
    v = client.get(f"/api/forms/{WIZARD_FORM_ID}").json()["versions"][0]["id"]
    d = client.post("/api/drafts", json={"versionId": v, "answers": {"applicant_type": "person"}}, headers={"X-User": "clerk"}).json()
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0,
              "answers": {"applicant_type": "person"}, "stash": {}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 422
    ids = {e["fieldId"] for e in r.json()["detail"]["errors"]}
    # Only person-page required fields (org/handler pages are off-route).
    assert ids == {"person_name", "person_id"}
