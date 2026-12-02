// Client-side page router — mirrors backend app/core/pages.py semantics.
//
// A wizard is a DAG of pages.  Each non-submit page has an ordered list of
// conditional edges plus one unique default edge; routing takes the first edge
// whose condition holds under the effective answers and otherwise the default.
// Only answers on pages the route actually visits are ever read.  Two reroute
// organisations produce the same legal page sequence:
//   * full      — reinterpret the whole route from the entry page;
//   * incremental — reuse the visited prefix up to the earliest page whose
//                   fields changed and recompute only the suffix.
import { canonical, evalCondition, type Definition, type FieldDef, type PageDef, type RouteResult, type RouteStep, type Value } from "./engine";

export type { PageDef };

export interface PageRouteOptions {
  previousPath?: string[] | null;
  changedFieldIds?: string[] | null;
  currentPage?: string | null;
  mode?: "full" | "incremental";
}

function layout(def: Definition) {
  const pages = [...(def.pages ?? [])].sort((a, b) => (a.order ?? 0) - (b.order ?? 0) || a.id.localeCompare(b.id));
  const byId: Record<string, PageDef> = Object.fromEntries((def.pages ?? []).map((p) => [p.id, p]));
  return {
    pages: byId,
    ordered: pages,
    entry: def.entryPageId ?? pages[0]?.id ?? null,
    submit: def.submitPageId ?? null,
  };
}

export function pageFieldMap(def: Definition): Record<string, FieldDef[]> {
  const m: Record<string, FieldDef[]> = {};
  for (const f of def.fields) {
    const pid = f.pageId ?? "";
    (m[pid] ??= []).push(f);
  }
  for (const pid of Object.keys(m)) m[pid].sort((a, b) => a.position - b.position || a.id.localeCompare(b.id));
  return m;
}

export function hasPages(def: Definition): boolean {
  return !!(def.pages && def.pages.length);
}

// Effective per-page computation.  `acc` carries answers of already-visited
// pages; fields on the current page are evaluated in the shared engine's
// topological order so same-page dependencies resolve identically.
function pageEffective(
  order: string[],
  acc: Record<string, unknown>,
  answers: Record<string, unknown>,
  fieldIds: string[],
  fieldsById: Record<string, FieldDef>,
): Record<string, Value> {
  const pageSet = new Set(fieldIds);
  const out: Record<string, Value> = {};
  for (const fid of order) {
    if (!pageSet.has(fid)) continue;
    const f = fieldsById[fid];
    if (!f) continue;
    const vis = f.condition === null || evalCondition(f.condition, acc, fieldsById);
    let val: Value = null;
    if (vis) {
      const c = canonical(f, answers[fid]);
      val = c.ok ? c.value : null;
    }
    acc[fid] = val;
    out[fid] = val;
  }
  return out;
}

function chooseEdge(page: PageDef, acc: Record<string, unknown>, fieldsById: Record<string, FieldDef>): { via: string; to: string | null } {
  for (const e of page.edges ?? []) {
    if (evalCondition(e.when, acc, fieldsById)) return { via: e.id, to: e.to };
  }
  return { via: "default", to: page.defaultTo };
}

export function resolveRoute(def: Definition, answers: Record<string, unknown>, opts: PageRouteOptions = {}): RouteResult {
  const { pages, entry, submit } = layout(def);
  const pfm = pageFieldMap(def);
  const fieldsById = Object.fromEntries(def.fields.map((f) => [f.id, f])) as Record<string, FieldDef>;
  const order = topoOrderLocal(def.fields);
  const ans = answers ?? {};
  const incremental = opts.mode === "incremental" && opts.previousPath != null && opts.changedFieldIds != null;

  const visited: string[] = [];
  const pageValues: Record<string, Record<string, Value>> = {};
  const acc: Record<string, unknown> = {};
  const steps: RouteStep[] = [];

  let cur: string | null = entry;
  let startIndex = 0;
  let reuse = 0;
  const prev = opts.previousPath ?? [];
  let divergedAt: number | null = null;

  if (incremental) {
    const changed = new Set(opts.changedFieldIds ?? []);
    let dirty = -1;
    for (let i = 0; i < prev.length; i++) {
      if ((pfm[prev[i]] ?? []).some((f) => changed.has(f.id))) {
        dirty = i;
        break;
      }
    }
    if (dirty === -1) {
      if (prev.length) {
        return {
          pages: [...prev],
          steps: [],
          pageValues: {},
          stats: { mode: "incremental", edgesEvaluated: 0, reusedEdges: Math.max(prev.length - 1, 0), reevaluatedEdges: 0, divergedAt: null },
        };
      }
      dirty = 0;
    }
    startIndex = dirty;
    reuse = Math.max(startIndex - 1, 0);
    divergedAt = startIndex;
    for (let i = 0; i < startIndex; i++) visited.push(prev[i]);
    cur = prev[startIndex] ?? entry;
  }

  let evaluated = 0;
  let guard = 0;
  while (cur && pages[cur] && !visited.includes(cur) && guard < new Set(Object.keys(pages)).size + 5) {
    guard += 1;
    visited.push(cur);
    const fids = (pfm[cur] ?? []).map((f) => f.id);
    const vals = pageEffective(order, acc, ans, fids, fieldsById);
    pageValues[cur] = vals;
    if (cur === submit) break;
    const { via, to } = chooseEdge(pages[cur], acc, fieldsById);
    evaluated += 1;
    steps.push({ page: cur, to, via });
    if (!to) break;
    cur = to;
  }

  // Incremental calls that carried only a page list have no cached values for
  // the reused prefix; fill them from a full walk so landing/effective checks
  // can validate earlier pages.  Stats still describe the incremental split.
  if (incremental) {
    const needsValues = visited.slice(0, -1).some((p) => p !== submit && !pageValues[p]);
    if (needsValues) {
      const full = resolveRoute(def, answers, { mode: "full" });
      for (const p of Object.keys(full.pageValues)) {
        pageValues[p] = full.pageValues[p] as Record<string, Value>;
      }
    }
  }

  return {
    pages: visited,
    steps,
    pageValues,
    stats: {
      mode: incremental ? "incremental" : "full",
      edgesEvaluated: evaluated,
      reusedEdges: incremental ? reuse : 0,
      reevaluatedEdges: evaluated,
      divergedAt,
    },
  };
}

// Where to place the filler after a reroute: keep the current page if it is
// still on the route, else land on the earliest page that needs refilling.
export function landingPage(
  def: Definition,
  route: RouteResult,
  currentPage: string | null | undefined,
): { page: string; reason: string } {
  const pages = route.pages;
  const { submit } = layout(def);
  if (currentPage && pages.includes(currentPage)) return { page: currentPage, reason: "kept" };
  const pfm = pageFieldMap(def);
  for (const pid of pages) {
    if (pid === submit) continue;
    const vals = route.pageValues[pid] ?? {};
    for (const f of pfm[pid] ?? []) {
      if (f.required && (vals[f.id] === null || vals[f.id] === undefined)) {
        return { page: pid, reason: "earliest_refill" };
      }
    }
  }
  return { page: pages[pages.length - 1] ?? submit ?? "", reason: "submit" };
}

// Split answers into ones on the legal route (active) and ones on dropped
// branches (stash).  Only active answers take part in routing and submission.
export function splitAnswers(def: Definition, answers: Record<string, unknown>, route: RouteResult) {
  const onRoute = new Set(route.pages);
  const fieldsById = Object.fromEntries(def.fields.map((f) => [f.id, f])) as Record<string, FieldDef>;
  const active: Record<string, unknown> = {};
  const stashed: Record<string, unknown> = {};
  for (const [fid, v] of Object.entries(answers)) {
    const f = fieldsById[fid];
    if (f && onRoute.has(f.pageId ?? "")) active[fid] = v;
    else stashed[fid] = v;
  }
  return { active, stashed };
}

export function pageIdsOfPath(route: RouteResult): string[] {
  return route.pages;
}

function topoOrderLocal(fields: FieldDef[]): string[] {
  const ids = new Set(fields.map((f) => f.id));
  const refsOf = (c: FieldDef["condition"], acc: Set<string>) => {
    if (!c) return;
    switch (c.kind) {
      case "and":
      case "or":
        c.items.forEach((x) => refsOf(x, acc));
        break;
      case "not":
        refsOf(c.item, acc);
        break;
      default:
        acc.add(c.fieldId);
    }
  };
  const deps: Record<string, string[]> = {};
  for (const f of fields) {
    const s = new Set<string>();
    refsOf(f.condition, s);
    deps[f.id] = [...s].filter((r) => ids.has(r)).sort();
  }
  const indeg: Record<string, number> = {};
  const children: Record<string, string[]> = {};
  for (const id of Object.keys(deps)) {
    indeg[id] = deps[id].length;
    children[id] = [];
  }
  for (const [n, ds] of Object.entries(deps)) for (const d of ds) children[d]?.push(n);
  const ready = Object.keys(deps).filter((n) => indeg[n] === 0).sort();
  const out: string[] = [];
  while (ready.length) {
    const n = ready.shift()!;
    out.push(n);
    for (const c of [...children[n]].sort()) {
      indeg[c] -= 1;
      if (indeg[c] === 0) ready.push(c);
    }
    ready.sort();
  }
  return out;
}
