import { useMemo } from "react";
import type { Evaluation } from "../types";
import type { Definition } from "../engine";
import { FieldControl } from "./FieldControl";
import type { useFillSession } from "../hooks/useFillSession";

interface Props {
  definition: Definition;
  session: ReturnType<typeof useFillSession>;
  disabled?: boolean;
}

const PAGE_LABEL = (definition: Definition, pid: string) =>
  definition.pages?.find((p) => p.id === pid)?.title ?? pid;

export function WizardForm({ definition, session, disabled }: Props) {
  const {
    route, currentPage, currentFields, currentIndex, pageErrors, pathNotice, answers,
    setAnswer, goNext, goBack, goToIndex, restoreStashed,
  } = session;
  const displayStash = session.displayStash ?? session.stash;

  const errorByField = useMemo(() => {
    const m: Record<string, { code: string; message: string }> = {};
    for (const e of pageErrors) m[e.fieldId] = e;
    return m;
  }, [pageErrors]);

  if (!route || !currentPage) {
    return <div className="empty">正在计算页面路径…</div>;
  }
  const isSubmitPage = currentPage === route.pages[route.pages.length - 1] && currentPage === definition.submitPageId;
  const pages = route.pages;
  const position = currentIndex + 1;

  return (
    <div className="stack" style={{ gap: 14 }}>
      {/* Page trail */}
      <div className="card">
        <div className="card-head">
          <h3>页面路径（合法序列）</h3>
          <span className="chip accent" style={{ marginLeft: "auto" }}>
            第 {position} / {pages.length} 步
          </span>
        </div>
        <div className="card-body" style={{ paddingTop: 10 }}>
          <div className="route-trail">
            {pages.map((pid, i) => {
              const state = i === currentIndex ? "cur" : i < currentIndex ? "done" : "todo";
              return (
                <button
                  key={pid}
                  type="button"
                  className={`route-node ${state}`}
                  onClick={() => goToIndex(i)}
                  disabled={disabled}
                  title={pid}
                >
                  <span className="route-idx">{i + 1}</span>
                  <span className="route-title">{PAGE_LABEL(definition, pid)}</span>
                </button>
              );
            })}
          </div>
          {route.stats.divergedAt != null && (
            <div className="hint" style={{ marginTop: 8 }}>
              路由局部重算：从第 {route.stats.divergedAt + 1} 页开始重判（复用 {route.stats.reusedEdges} 条边，重判 {route.stats.reevaluatedEdges} 条）。
            </div>
          )}
          {pathNotice && (
            <div className="alert info" style={{ marginTop: 8 }}>
              {pathNotice}
            </div>
          )}
        </div>
      </div>

      <div className="grid-2" style={{ gridTemplateColumns: "minmax(0,1fr) 330px", alignItems: "start" }}>
        <div className="card form-sheet">
          <div className="card-head">
            <div>
              <h3>{PAGE_LABEL(definition, currentPage)}</h3>
              <div className="sub">
                {currentFields.length} 个字段 · 只校验本页当前显示字段
              </div>
            </div>
          </div>
          <div className="card-body" style={{ paddingTop: 6, paddingBottom: 6 }}>
            {currentFields.length === 0 && <div className="empty">本页没有字段。</div>}
            {currentFields.map((f) => {
              const err = errorByField[f.id];
              return (
                <div className="form-field" key={f.id}>
                  <label className="q" htmlFor={`f_${f.id}`}>
                    {f.label}
                    {f.required && <span className="req-mark">*</span>}
                    <span className="field-meta">{f.id}</span>
                  </label>
                  <div style={{ marginTop: 7 }}>
                    <FieldControl
                      field={f}
                      value={answers[f.id] ?? null}
                      onChange={(v) => setAnswer(f.id, v)}
                      invalid={!!err}
                      disabled={disabled || isSubmitPage}
                    />
                  </div>
                  {err && (
                    <div className="field-error">
                      <span>⚠</span>
                      <span>{err.message}</span>
                      <span className="chip" style={{ marginLeft: 4 }}>{err.code}</span>
                    </div>
                  )}
                </div>
              );
            })}

            <div className="row" style={{ marginTop: 16, gap: 8 }}>
              <button className="btn" onClick={goBack} disabled={disabled || currentIndex <= 0}>
                ← 后退
              </button>
              {!isSubmitPage ? (
                <button className="btn primary" onClick={goNext} disabled={disabled}>
                  下一步 →
                </button>
              ) : (
                <span className="hint">已到达提交页；在下方“正式提交”。</span>
              )}
              <span className="hint" style={{ marginLeft: "auto" }}>后退保留草稿；改早期答案会重算路由。</span>
            </div>
          </div>
        </div>

        <div className="stack">
          <div className="card">
            <div className="card-head">
              <h3>本路径有效答案</h3>
            </div>
            <div className="card-body" style={{ paddingTop: 8 }}>
              {route.pages.map((pid) => {
                const vals = route.pageValues[pid] ?? {};
                const fids = (definition.fields.filter((f) => f.pageId === pid) ?? []).map((f) => f.id);
                return (
                  <div key={pid} style={{ marginBottom: 8 }}>
                    <div className="small faint">{PAGE_LABEL(definition, pid)}</div>
                    {fids.map((fid) => {
                      const f = definition.fields.find((x) => x.id === fid)!;
                      const v = vals[fid];
                      return (
                        <div key={fid} className="row between" style={{ fontSize: 12 }}>
                          <span className="faint">{f.label}</span>
                          <span className="mono">{v === null || v === undefined ? "空" : String(v)}</span>
                        </div>
                      );
                    })}
                  </div>
                );
              })}
            </div>
          </div>

          {Object.keys(displayStash).length > 0 && (
            <div className="card">
              <div className="card-head">
                <h3>退出路径的本机暂存</h3>
                <span className="sub" style={{ marginLeft: "auto" }}>不参与条件与提交</span>
              </div>
              <div className="card-body" style={{ paddingTop: 8 }}>
                <p className="hint" style={{ marginTop: 0 }}>
                  以下答案所属页面已不在当前路径上，已退出本次申请；重新进入前会按当前定义复核，不能靠暂存值绕过必填。
                </p>
                {Object.entries(displayStash).map(([fid, val]) => {
                  const f = definition.fields.find((x) => x.id === fid);
                  if (!f) return null;
                  const backOnPath = route.pages.includes(f.pageId ?? "");
                  return (
                    <div key={fid} className="row between hidden-note" style={{ marginTop: 6 }}>
                      <span>
                        <strong>{f.label}</strong> <span className="mono faint">{JSON.stringify(val)}</span>
                      </span>
                      <button
                        type="button"
                        className="btn sm"
                        disabled={!backOnPath || disabled}
                        title={backOnPath ? "恢复到当前输入" : "所属页面不在当前路径，无法直接恢复"}
                        onClick={() => restoreStashed(fid)}
                      >
                        恢复
                      </button>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export type { Evaluation };
