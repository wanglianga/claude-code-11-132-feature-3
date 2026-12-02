import { useCallback, useEffect, useRef, useState } from "react";
import type { Draft, Evaluation, RouteResult } from "../types";
import { evaluate, type Definition, type FieldDef } from "../engine";
import { hasPages, landingPage, resolveRoute, splitAnswers, pageFieldMap } from "../routing";
import { api } from "../api";

const STASH_PREFIX = "cf.stash.";

function loadStash(draftId: string): Record<string, unknown> {
  try {
    return JSON.parse(localStorage.getItem(STASH_PREFIX + draftId) ?? "{}");
  } catch {
    return {};
  }
}

export type RerouteMode = "incremental" | "full";

export function useFillSession(draftId: string, definition: Definition) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [answers, setAnswers] = useState<Record<string, unknown>>({});
  const [stash, setStash] = useState<Record<string, unknown>>({});
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [lastSavedAt, setLastSavedAt] = useState<string | null>(null);

  const paged = hasPages(definition);

  // ---- paged wizard state ------------------------------------------------
  const [route, setRoute] = useState<RouteResult | null>(null);
  const [currentPage, setCurrentPage] = useState<string | null>(null);
  const [pageErrors, setPageErrors] = useState<{ fieldId: string; code: string; message: string }[]>([]);
  const [pathNotice, setPathNotice] = useState<string | null>(null);
  const [rerouteMode, setRerouteMode] = useState<RerouteMode>("incremental");
  const routeRef = useRef<RouteResult | null>(null);
  const currentPageRef = useRef<string | null>(null);
  currentPageRef.current = currentPage;

  const applyRoute = useCallback(
    (next: RouteResult, changed: string[]) => {
      const prevPath = routeRef.current?.pages ?? [];
      const landing = landingPage(definition, next, currentPageRef.current);
      const pagesChanged = prevPath.length > 0 && JSON.stringify(prevPath) !== JSON.stringify(next.pages);
      routeRef.current = next;
      setRoute(next);
      setCurrentPage(landing.page);
      if (pagesChanged) {
        const removed = prevPath.filter((p) => !next.pages.includes(p));
        const added = next.pages.filter((p) => !prevPath.includes(p));
        setPathNotice(
          `路由已重新计算（${next.stats.mode === "incremental" ? "局部" : "全量"}：复用 ${next.stats.reusedEdges} 条、重判 ${next.stats.reevaluatedEdges} 条）` +
            (removed.length ? `；移出路径：${removed.join("、")}` : "") +
            (added.length ? `；新进入：${added.join("、")}` : "") +
            (landing.reason === "earliest_refill" ? `；已落到最早需重填页 ${landing.page}` : ""),
        );
      } else if (changed.length) {
        setPathNotice(null);
      }
    },
    [definition],
  );

  const recomputeRoute = useCallback(
    (nextAnswers: Record<string, unknown>, changed: string[], mode: RerouteMode) => {
      const previous = routeRef.current?.pages ?? null;
      const next = resolveRoute(definition, nextAnswers, {
        mode: previous && mode === "incremental" ? "incremental" : "full",
        previousPath: previous,
        changedFieldIds: changed,
      });
      applyRoute(next, changed);
      return next;
    },
    [definition, applyRoute],
  );

  const refresh = useCallback(async () => {
    const d = await api.draft(draftId);
    setDraft(d);
    setAnswers(d.answers ?? {});
    setRevision(d.revision);
    const ls = loadStash(d.id);
    const serverStash = d.stash ?? {};
    setStash(Object.keys(ls).length ? ls : serverStash);
    if (hasPages(definition)) {
      const next = resolveRoute(definition, d.answers ?? {});
      routeRef.current = next;
      setRoute(next);
      setCurrentPage(d.currentPage ?? landingPage(definition, next, null).page);
    }
  }, [draftId, definition]);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        setLoading(true);
        const d = await api.draft(draftId);
        if (!alive) return;
        setDraft(d);
        setAnswers(d.answers ?? {});
        setRevision(d.revision);
        const ls = loadStash(d.id);
        const serverStash = d.stash ?? {};
        setStash(Object.keys(ls).length ? ls : serverStash);
        if (hasPages(definition)) {
          const next = resolveRoute(definition, d.answers ?? {});
          routeRef.current = next;
          setRoute(next);
          setCurrentPage(d.currentPage ?? landingPage(definition, next, null).page);
        }
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : "加载草稿失败");
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [draftId]);

  // Flat evaluation for the non-paged engine (kept for back-compat).
  const local: Evaluation = evaluate(definition, answers, null);

  // Hidden-input stash for flat forms.
  useEffect(() => {
    if (!draft || paged) return;
    const prev = loadStash(draft.id);
    let changed = false;
    const next = { ...prev };
    for (const [fid, val] of Object.entries(answers)) {
      if (val === null || val === undefined) continue;
      if (!local.visible.includes(fid) && definition.fields.some((f) => f.id === fid)) {
        if (JSON.stringify(next[fid]) !== JSON.stringify(val)) {
          next[fid] = val;
          changed = true;
        }
      }
    }
    if (changed) {
      localStorage.setItem(STASH_PREFIX + draft.id, JSON.stringify(next));
      setStash(next);
    }
  }, [answers, local.visible, draft, definition.fields, paged]);

  const setAnswer = useCallback(
    (fid: string, val: unknown) => {
      setAnswers((prev) => {
        const next = { ...prev };
        if (val === null || val === undefined) delete next[fid];
        else next[fid] = val;
        if (hasPages(definition)) {
          // Reroute immediately with this field as the changed input.
          queueMicrotask(() => recomputeRoute(next, [fid], rerouteMode));
        }
        return next;
      });
    },
    [definition, recomputeRoute, rerouteMode],
  );

  const restoreStashed = useCallback(
    (fid: string) => {
      if (fid in stash) {
        setAnswer(fid, stash[fid]);
        const next = { ...stash };
        delete next[fid];
        setStash(next);
        if (draft) localStorage.setItem(STASH_PREFIX + draft.id, JSON.stringify(next));
      }
    },
    [stash, draft, setAnswer],
  );

  // ---- wizard navigation -------------------------------------------------
  const currentIndex = route && currentPage ? route.pages.indexOf(currentPage) : -1;
  const isLastPage = !!route && currentPage === route.pages[route.pages.length - 1];
  const submitIndex = route ? route.pages.length - 1 : 0;

  const validateCurrentPage = useCallback((): boolean => {
    if (!route || !currentPage) return true;
    const pfm = pageFieldMap(definition);
    const vals = route.pageValues[currentPage] ?? {};
    const errs: { fieldId: string; code: string; message: string }[] = [];
    for (const f of pfm[currentPage] ?? []) {
      const v = vals[f.id];
      if (f.required && (v === null || v === undefined)) {
        errs.push({ fieldId: f.id, code: "required", message: `“${f.label}”为必填，当前显示且未填写` });
      }
    }
    setPageErrors(errs);
    return errs.length === 0;
  }, [route, currentPage, definition]);

  const goNext = useCallback(() => {
    if (!route || !currentPage) return;
    if (!validateCurrentPage()) return;
    const idx = route.pages.indexOf(currentPage);
    if (idx >= 0 && idx < route.pages.length - 1) {
      setPageErrors([]);
      setCurrentPage(route.pages[idx + 1]);
    }
  }, [route, currentPage, validateCurrentPage]);

  const goBack = useCallback(() => {
    if (!route || !currentPage) return;
    const idx = route.pages.indexOf(currentPage);
    if (idx > 0) {
      setPageErrors([]);
      setCurrentPage(route.pages[idx - 1]);
    }
  }, [route, currentPage]);

  const goToIndex = useCallback(
    (idx: number) => {
      if (!route) return;
      if (idx >= 0 && idx < route.pages.length) {
        setPageErrors([]);
        setCurrentPage(route.pages[idx]);
      }
    },
    [route],
  );

  // Force a full reroute on demand (used by the UI toggle / lab comparison).
  const rerouteNow = useCallback(
    (mode: RerouteMode) => {
      const next = resolveRoute(definition, answers, {
        mode,
        previousPath: mode === "incremental" ? routeRef.current?.pages ?? null : null,
        changedFieldIds: mode === "incremental" ? definition.fields.map((f) => f.id) : null,
      });
      applyRoute(next, definition.fields.map((f) => f.id));
      return next;
    },
    [definition, answers, applyRoute],
  );

  const save = useCallback(async (): Promise<Draft | null> => {
    if (!draft) return null;
    setSaving(true);
    setConflict(null);
    try {
      const d = await api.saveDraft(draft.id, {
        expectedRevision: revision,
        answers,
        stash,
        ...(hasPages(definition) ? { currentPage: currentPageRef.current } : {}),
      });
      setDraft(d);
      setRevision(d.revision);
      setLastSavedAt(new Date().toLocaleTimeString());
      return d;
    } catch (e: unknown) {
      const err = e as { status?: number; message?: string; detail?: { code?: string; currentRevision?: number } };
      if (err.status === 409) {
        setConflict(err.message ?? "并发保存冲突");
        if (err.detail?.currentRevision != null) setRevision(err.detail.currentRevision);
      } else {
        setError(err.message ?? "保存失败");
      }
      throw e;
    } finally {
      setSaving(false);
    }
  }, [draft, revision, answers, stash]);

  const reload = useCallback(async () => {
    setConflict(null);
    await refresh();
  }, [refresh]);

  // ---- restore against the current definition ---------------------------
  const restore = useCallback(async () => {
    try {
      setLoading(true);
      const d = await api.restoreDraft(draftId);
      setDraft(d);
      setAnswers(d.answers ?? {});
      setRevision(d.revision);
      setStash(d.stash ?? {});
      if (d.route) {
        routeRef.current = d.route;
        setRoute(d.route);
        setCurrentPage(d.landing?.page ?? d.route.pages[0] ?? null);
        setPathNotice(
          d.pathChanged
            ? `按当前定义复核：已访路径变化，落到 ${d.landing?.page}（${d.landing?.reason}）`
            : null,
        );
      }
      return d;
    } catch (e: unknown) {
      setError((e as Error).message ?? "恢复失败");
      throw e;
    } finally {
      setLoading(false);
    }
  }, [draftId]);

  // Fields on the current page (typed) for rendering.
  const currentFields: FieldDef[] = currentPage ? pageFieldMap(definition)[currentPage] ?? [] : [];

  // Answers split by page membership of the live route.  Off-route answers are
  // shown as local stash and are never sent to routing conditions nor submit.
  let activeAnswers: Record<string, unknown> = answers;
  let droppedAnswers: Record<string, unknown> = {};
  if (paged && route) {
    const split = splitAnswers(definition, answers, route);
    activeAnswers = split.active;
    droppedAnswers = split.stashed;
  }

  // Combined stash for display: persisted stash + values that just left the path.
  const displayStash: Record<string, unknown> = { ...stash, ...droppedAnswers };

  return {
    draft, answers, stash, revision, loading, error, conflict, saving, lastSavedAt,
    local, setAnswer, restoreStashed, save, reload, setError, setAnswers,
    // paged
    paged,
    route,
    currentPage,
    currentFields,
    currentIndex,
    isLastPage,
    submitIndex,
    pageErrors,
    pathNotice,
    rerouteMode,
    setRerouteMode,
    goNext,
    goBack,
    goToIndex,
    rerouteNow,
    restore,
    setPageErrors,
    setCurrentPage,
    activeAnswers,
    droppedAnswers,
    displayStash,
  };
}

export function clearStash(draftId: string) {
  localStorage.removeItem(STASH_PREFIX + draftId);
}

export function makeRequestNo() {
  return `REQ-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

export function useVersion(defVersionId: string) {
  const [version, setVersion] = useState<import("../types").VersionDetail | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let alive = true;
    api
      .version(defVersionId)
      .then((v) => alive && setVersion(v))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [defVersionId]);
  return { version, loading };
}

export { splitAnswers };
