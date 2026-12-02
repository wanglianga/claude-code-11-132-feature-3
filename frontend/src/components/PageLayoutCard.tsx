import { useState } from "react";
import type { CondExpr, Definition, EdgeDef, FieldDef, PageDef } from "../types";
import { ConditionEditor, emptyCondition } from "./FieldEditor";

function newPageId(existing: string[]): string {
  let i = existing.length + 1;
  while (existing.includes(`p${i}`)) i += 1;
  return `p${i}`;
}

/**
 * Paged-wizard layout editor: pages, ordered conditional edges + one default
 * edge, entry/submit page, and per-field page assignment.  No script jumps —
 * edges only carry declarative conditions.
 */
export function PageLayoutCard({
  definition,
  onChange,
}: {
  definition: Definition;
  onChange: (def: Definition) => void;
}) {
  const pages = definition.pages ?? [];
  const paged = pages.length > 0;
  const [openPage, setOpenPage] = useState<string | null>(null);

  const setPages = (next: PageDef[]) => onChange({ ...definition, pages: next });
  const patchPage = (pid: string, patch: Partial<PageDef>) =>
    setPages(pages.map((p) => (p.id === pid ? { ...p, ...patch } : p)));

  const enablePaging = () => {
    // Seed from the current flat definition: all fields on one entry page that
    // goes straight to a submit page.
    const entry: PageDef = { id: "p_intro", title: "第 1 页", order: 0, edges: [], defaultTo: "p_submit" };
    const submit: PageDef = { id: "p_submit", title: "提交", order: 1, edges: [], defaultTo: null };
    const fields = definition.fields.map((f) => ({ ...f, pageId: f.pageId ?? "p_intro" }));
    onChange({ ...definition, pages: [entry, submit], entryPageId: "p_intro", submitPageId: "p_submit", fields });
  };

  const disablePaging = () => {
    const fields = definition.fields.map(({ pageId: _pid, ...rest }) => rest as FieldDef);
    onChange({ fields, schemaVersion: 1 });
  };

  const addPage = () => {
    const id = newPageId(pages.map((p) => p.id));
    const submit = definition.submitPageId;
    const maxOrder = Math.max(0, ...pages.map((p) => p.order ?? 0));
    const page: PageDef = { id, title: `页面 ${pages.length + 1}`, order: maxOrder, edges: [], defaultTo: submit ?? null };
    // Insert before submit, then renumber.
    const next = [...pages, page].map((p, i) => ({ ...p, order: p.id === submit ? 9999 : i }));
    setPages(next);
    setOpenPage(id);
  };

  const removePage = (pid: string) => {
    const next = pages.filter((p) => p.id !== pid);
    // Drop edges that pointed at the removed page and clear field assignments.
    const cleaned = next.map((p) => ({
      ...p,
      edges: (p.edges ?? []).filter((e) => e.to !== pid),
      defaultTo: p.defaultTo === pid ? null : p.defaultTo,
    }));
    const fields = definition.fields.map((f) => (f.pageId === pid ? { ...f, pageId: next[0]?.id } : f));
    onChange({
      ...definition,
      pages: cleaned,
      fields,
      entryPageId: definition.entryPageId === pid ? next[0]?.id : definition.entryPageId,
      submitPageId: definition.submitPageId === pid ? next[next.length - 1]?.id : definition.submitPageId,
    });
  };

  const addEdge = (pid: string) => {
    const page = pages.find((p) => p.id === pid);
    if (!page) return;
    const e: EdgeDef = { id: `e${(page.edges?.length ?? 0) + 1}`, when: emptyCondition(), to: definition.submitPageId ?? pages[0]?.id };
    patchPage(pid, { edges: [...(page.edges ?? []), e] });
  };

  const patchEdge = (pid: string, idx: number, patch: Partial<EdgeDef>) => {
    const page = pages.find((p) => p.id === pid);
    if (!page) return;
    const edges = [...(page.edges ?? [])];
    edges[idx] = { ...edges[idx], ...patch };
    patchPage(pid, { edges });
  };

  const removeEdge = (pid: string, idx: number) => {
    const page = pages.find((p) => p.id === pid);
    if (!page) return;
    patchPage(pid, { edges: (page.edges ?? []).filter((_, i) => i !== idx) });
  };

  if (!paged) {
    return (
      <div className="card">
        <div className="card-head">
          <h3>页面分支</h3>
          <span className="sub" style={{ marginLeft: "auto" }}>单页表单</span>
        </div>
        <div className="card-body">
          <p className="hint" style={{ marginTop: 0 }}>
            当前是单页表单。启用分页后，可按答案在页面间走不同分支；字段必须归属某个页面，条件只能读取“此前必经”页面的字段。
          </p>
          <button className="btn primary" onClick={enablePaging}>启用分页向导</button>
        </div>
      </div>
    );
  }

  return (
    <div className="card">
      <div className="card-head">
        <h3>页面分支</h3>
        <span className="sub" style={{ marginLeft: "auto" }}>{pages.length} 页</span>
        <button className="btn sm ghost" style={{ marginLeft: 8 }} onClick={disablePaging} title="转回单页表单">
          关闭分页
        </button>
      </div>
      <div className="card-body" style={{ paddingTop: 8 }}>
        <div className="row wrap" style={{ gap: 8, marginBottom: 10 }}>
          <label className="field-label" style={{ margin: 0 }}>入口页</label>
          <select value={definition.entryPageId} onChange={(e) => onChange({ ...definition, entryPageId: e.target.value })} style={{ width: "auto" }}>
            {pages.map((p) => <option key={p.id} value={p.id}>{p.id}</option>)}
          </select>
          <label className="field-label" style={{ margin: 0 }}>提交页</label>
          <select value={definition.submitPageId} onChange={(e) => onChange({ ...definition, submitPageId: e.target.value })} style={{ width: "auto" }}>
            {pages.map((p) => <option key={p.id} value={p.id}>{p.id}</option>)}
          </select>
          <button className="btn sm" style={{ marginLeft: "auto" }} onClick={addPage}>+ 页面</button>
        </div>

        {pages.map((p) => {
          const isSubmit = p.id === definition.submitPageId;
          const fieldsHere = definition.fields.filter((f) => f.pageId === p.id);
          const open = openPage === p.id;
          return (
            <div key={p.id} className="page-edit-card">
              <div className="row" style={{ gap: 8 }}>
                <input
                  value={p.title}
                  onChange={(e) => patchPage(p.id, { title: e.target.value })}
                  placeholder="页面标题"
                  style={{ flex: 1 }}
                />
                <span className="mono faint small">{p.id}</span>
                {isSubmit ? (
                  <span className="chip ok">提交页</span>
                ) : (
                  <span className="chip">{fieldsHere.length} 字段</span>
                )}
                <button className="btn sm ghost" onClick={() => setOpenPage(open ? null : p.id)}>
                  {open ? "收起" : "编辑边"}
                </button>
                {!isSubmit && <button className="btn sm ghost" onClick={() => removePage(p.id)}>✕</button>}
              </div>

              {open && !isSubmit && (
                <div style={{ marginTop: 8 }}>
                  <div className="hint" style={{ marginBottom: 4 }}>
                    有序条件边：取第一条成立者；都不成立则走默认边。条件只能读取必经页字段。
                  </div>
                  {(p.edges ?? []).map((e, i) => (
                    <div key={i} className="cond-box" style={{ marginBottom: 6 }}>
                      <div className="cond-row" style={{ marginBottom: 6 }}>
                        <span className="small muted">边</span>
                        <input value={e.id} onChange={(ev) => patchEdge(p.id, i, { id: ev.target.value })} className="mono" style={{ width: 90 }} />
                        <span className="small muted">→</span>
                        <select value={e.to} onChange={(ev) => patchEdge(p.id, i, { to: ev.target.value })}>
                          {pages.map((q) => <option key={q.id} value={q.id}>{q.id} · {q.title}</option>)}
                        </select>
                        <button className="btn sm ghost" style={{ marginLeft: "auto" }} onClick={() => removeEdge(p.id, i)}>移除</button>
                      </div>
                      <ConditionEditor
                        cond={e.when}
                        fields={definition.fields}
                        ownerId={p.id}
                        depth={0}
                        onChange={(c) => c && patchEdge(p.id, i, { when: c as CondExpr })}
                      />
                    </div>
                  ))}
                  <div className="row" style={{ gap: 8 }}>
                    <button className="btn sm" onClick={() => addEdge(p.id)}>+ 条件边</button>
                    <span className="small muted">默认边：</span>
                    <select value={p.defaultTo ?? ""} onChange={(ev) => patchPage(p.id, { defaultTo: ev.target.value || null })}>
                      <option value="">（未设置）</option>
                      {pages.map((q) => <option key={q.id} value={q.id}>{q.id} · {q.title}</option>)}
                    </select>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export { newPageId };
