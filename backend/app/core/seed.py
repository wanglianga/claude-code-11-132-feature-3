"""Fictional registration samples (flat + paged wizard)."""
import uuid

HOUSEHOLD_FORM_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
WIZARD_FORM_ID = uuid.UUID("00000000-0000-4000-8000-000000000002")
TWENTY_FORM_ID = uuid.UUID("00000000-0000-4000-8000-000000000020")

HOUSEHOLD_FIELDS = [
    {
        "id": "carry_device",
        "label": "是否携带设备",
        "position": 0,
        "type": "boolean",
        "required": True,
        "condition": None,
    },
    {
        "id": "device_no",
        "label": "设备编号",
        "position": 1,
        "type": "text",
        "required": True,
        "condition": {"kind": "equals", "fieldId": "carry_device", "operand": True},
    },
    {
        "id": "device_kind",
        "label": "设备类别",
        "position": 2,
        "type": "single_select",
        "required": True,
        "condition": {"kind": "equals", "fieldId": "carry_device", "operand": True},
        "options": [
            {"value": "wheelchair", "label": "轮椅"},
            {"value": "walker", "label": "助行器"},
            {"value": "other", "label": "其他"},
        ],
    },
    {
        "id": "quantity",
        "label": "设备数量",
        "position": 3,
        "type": "decimal",
        "required": False,
        "scale": 0,
        "condition": None,
    },
    {
        "id": "subsidy_amount",
        "label": "申请补贴金额（元，两位小数）",
        "position": 4,
        "type": "decimal",
        "required": False,
        "scale": 2,
        "condition": {"kind": "num", "fieldId": "quantity", "op": "gt", "operand": "0"},
    },
    {
        "id": "needs_delivery",
        "label": "是否需要送货上门",
        "position": 5,
        "type": "boolean",
        "required": True,
        "condition": {
            "kind": "and",
            "items": [
                {"kind": "equals", "fieldId": "carry_device", "operand": True},
                {"kind": "num", "fieldId": "quantity", "op": "ge", "operand": "1"},
            ],
        },
    },
    {
        "id": "contact_note",
        "label": "备注",
        "position": 6,
        "type": "text",
        "required": False,
        "condition": None,
    },
    {
        "id": "emergency_contact",
        "label": "紧急联系人电话（仅在不携带设备时需要）",
        "position": 7,
        "type": "text",
        "required": True,
        "condition": {
            "kind": "and",
            "items": [
                {"kind": "not", "item": {"kind": "equals", "fieldId": "carry_device", "operand": True}},
                {"kind": "isEmpty", "fieldId": "contact_note"},
            ],
        },
    },
]


def sample_definition():
    return {
        "schemaVersion": 1,
        "fields": HOUSEHOLD_FIELDS,
    }


# --------------------------------------------------------------------- paged
# Person / organisation wizard.  Entry asks 个人 or 单位; the person branch goes
# straight to the confirm page, the organisation branch detours through a
# handler page.  Switching 单位 → 个人 after the handler page drops the handler
# answers from the application.
WIZARD_PAGES = [
    {"id": "p_intro", "title": "申请主体", "order": 0,
     "edges": [
         {"id": "to_person", "when": {"kind": "equals", "fieldId": "applicant_type", "operand": "person"}, "to": "p_person"},
         {"id": "to_org", "when": {"kind": "equals", "fieldId": "applicant_type", "operand": "org"}, "to": "p_org"},
     ],
     "defaultTo": "p_person"},
    {"id": "p_person", "title": "个人信息", "order": 1, "edges": [], "defaultTo": "p_confirm"},
    {"id": "p_org", "title": "单位信息", "order": 2, "edges": [], "defaultTo": "p_handler"},
    {"id": "p_handler", "title": "经办人", "order": 3, "edges": [], "defaultTo": "p_confirm"},
    {"id": "p_confirm", "title": "核对与确认", "order": 4, "edges": [], "defaultTo": "p_submit"},
    {"id": "p_submit", "title": "提交", "order": 5, "edges": [], "defaultTo": None},
]

WIZARD_FIELDS = [
    {
        "id": "applicant_type", "label": "申请主体", "position": 0, "pageId": "p_intro",
        "type": "single_select", "required": True, "condition": None,
        "options": [{"value": "person", "label": "个人"}, {"value": "org", "label": "单位"}],
    },
    {"id": "person_name", "label": "姓名", "position": 1, "pageId": "p_person",
     "type": "text", "required": True, "condition": None},
    {"id": "person_id", "label": "身份证号", "position": 2, "pageId": "p_person",
     "type": "text", "required": True, "condition": None},
    {"id": "org_name", "label": "单位名称", "position": 3, "pageId": "p_org",
     "type": "text", "required": True, "condition": None},
    {"id": "org_code", "label": "统一社会信用代码", "position": 4, "pageId": "p_org",
     "type": "text", "required": True, "condition": None},
    {"id": "handler_name", "label": "经办人姓名", "position": 5, "pageId": "p_handler",
     "type": "text", "required": True, "condition": None},
    {"id": "handler_phone", "label": "经办人电话", "position": 6, "pageId": "p_handler",
     "type": "text", "required": True, "condition": None},
    {"id": "confirm_note", "label": "确认备注（可选）", "position": 7, "pageId": "p_confirm",
     "type": "text", "required": False, "condition": None},
]


def wizard_definition():
    return {
        "schemaVersion": 1,
        "entryPageId": "p_intro",
        "submitPageId": "p_submit",
        "pages": WIZARD_PAGES,
        "fields": WIZARD_FIELDS,
    }


def _twenty_page_definition():
    """20 filled pages + submit.  Branch on page 2 (skip page 3) and page 18
    (skip page 19).  Used to demonstrate reroute scope when editing an early vs
    the last page."""
    pages = []
    fields = []
    for i in range(1, 21):
        pid = f"w{i:02d}"
        edges = []
        default = "w%02d" % (i + 1) if i < 20 else "w_submit"
        if i == 2:
            edges = [{"id": "skip3", "when": {"kind": "equals", "fieldId": "p2_mode", "operand": "skip"}, "to": "w04"}]
            default = "w03"
        if i == 18:
            edges = [{"id": "skip19", "when": {"kind": "equals", "fieldId": "p18_shortcut", "operand": True}, "to": "w20"}]
            default = "w19"
        pages.append({"id": pid, "title": f"第 {i} 页", "order": i - 1, "edges": edges, "defaultTo": default})
        if i == 2:
            fields.append({"id": "p2_mode", "label": "是否走完整分支", "position": i, "pageId": pid,
                           "type": "single_select", "required": True, "condition": None,
                           "options": [{"value": "full", "label": "完整（经过第 3 页）"}, {"value": "skip", "label": "跳过第 3 页"}]})
        elif i == 18:
            fields.append({"id": "p18_shortcut", "label": "是否跳过第 19 页", "position": i, "pageId": pid,
                           "type": "boolean", "required": True, "condition": None})
        else:
            fields.append({"id": f"p{i}_v", "label": f"第 {i} 页内容", "position": i, "pageId": pid,
                           "type": "text", "required": True, "condition": None})
    pages.append({"id": "w_submit", "title": "提交", "order": 20, "edges": [], "defaultTo": None})
    return {
        "schemaVersion": 1,
        "entryPageId": "w01",
        "submitPageId": "w_submit",
        "pages": pages,
        "fields": fields,
    }


def twenty_page_definition():
    return _twenty_page_definition()


def reject_template_definition():
    """Graph whose page-4 condition reads a field from sibling page 3.

    Neither page 3 nor page 4 must pass for the other, so page 3's answer is not
    guaranteed to have been visited when page 4 reads it.  Publication must be
    rejected with ``field_ref_not_mustpass`` (and the routing edge variant with
    ``edge_ref_not_mustpass``)."""
    return {
        "schemaVersion": 1,
        "entryPageId": "q_intro",
        "submitPageId": "q_submit",
        "pages": [
            {"id": "q_intro", "title": "选择", "order": 0,
             "edges": [
                 {"id": "to_a", "when": {"kind": "equals", "fieldId": "branch", "operand": "a"}, "to": "q_a"},
                 {"id": "to_b", "when": {"kind": "equals", "fieldId": "branch", "operand": "b"}, "to": "q_b"},
             ],
             "defaultTo": "q_a"},
            {"id": "q_a", "title": "A 分支", "order": 1, "edges": [], "defaultTo": "q_merge"},
            {"id": "q_b", "title": "B 分支", "order": 2, "edges": [], "defaultTo": "q_merge"},
            {"id": "q_merge", "title": "汇总", "order": 3,
             "edges": [{"id": "use_a", "when": {"kind": "equals", "fieldId": "a_only", "operand": "go"}, "to": "q_submit"}],
             "defaultTo": "q_submit"},
            {"id": "q_submit", "title": "提交", "order": 4, "edges": [], "defaultTo": None},
        ],
        "fields": [
            {"id": "branch", "label": "分支", "position": 0, "pageId": "q_intro", "type": "single_select",
             "required": True, "condition": None,
             "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]},
            {"id": "a_only", "label": "A 专属", "position": 1, "pageId": "q_a", "type": "text", "required": False, "condition": None},
            {"id": "b_only", "label": "B 专属", "position": 2, "pageId": "q_b", "type": "text", "required": False, "condition": None},
            # Reads a_only (page q_a) although q_a is only on the A branch.
            {"id": "merged", "label": "汇总说明", "position": 3, "pageId": "q_merge", "type": "text",
             "required": False,
             "condition": {"kind": "equals", "fieldId": "a_only", "operand": "x"}},
        ],
    }


def seed_reference_data(conn):
    """2025 fictional demo reference manifest."""
    return {
        "agency": "虚构示例登记处（非真实政务系统）",
        "noticeNo": "XJ-2026-0001",
        "items": [
            {"code": "wheelchair", "name": "标准轮椅", "unit": "台"},
            {"code": "walker", "name": "助行器", "unit": "台"},
        ],
    }
