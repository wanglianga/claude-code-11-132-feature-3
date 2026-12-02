const BASE = import.meta.env.VITE_API_BASE ?? "/api";

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown, message: string) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

export function currentUser(): string {
  return localStorage.getItem("cf.user") ?? "admin";
}

export function setCurrentUser(u: string) {
  localStorage.setItem("cf.user", u);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-User": currentUser(),
      ...(init?.headers ?? {}),
    },
  });
  const text = await res.text();
  const body = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const detail = body?.detail;
    const msg =
      (typeof detail === "string" && detail) ||
      detail?.message ||
      detail?.[0]?.msg ||
      `请求失败 (${res.status})`;
    throw new ApiError(res.status, detail, msg);
  }
  return body as T;
}

export const api = {
  meta: () => request<{ agency: string; noticeNo: string; engine: string; sampleFormId: string; wizardFormId?: string; twentyPageFormId?: string }>("/meta"),
  accounts: () => request<{ accounts: import("./types").Account[] }>("/accounts"),
  me: () => request<{ username: string; displayName: string; role: string }>("/me"),
  forms: () => request<{ forms: import("./types").FormSummary[] }>("/forms"),
  form: (id: string) => request<import("./types").FormDetail>(`/forms/${id}`),
  createForm: (body: { name: string; description: string; definition: unknown }) =>
    request<import("./types").FormDetail>("/forms", { method: "POST", body: JSON.stringify(body) }),
  saveFormDraft: (id: string, body: { name?: string; description?: string; definition: unknown }) =>
    request<import("./types").FormDetail>(`/forms/${id}/draft`, { method: "PUT", body: JSON.stringify(body) }),
  validateForm: (id: string, definition: unknown) =>
    request<{ errors: import("./types").ValidationError[]; graph: { deps: Record<string, string[]>; order: string[] } }>(
      `/forms/${id}/validate`,
      { method: "POST", body: JSON.stringify({ definition }) },
    ),
  publish: (id: string) =>
    request<import("./types").VersionDetail & { plan: { status: string; buildMs: number; verifiedProbes: number } }>(
      `/forms/${id}/publish`,
      { method: "POST" },
    ),
  version: (id: string) => request<import("./types").VersionDetail>(`/versions/${id}`),
  evaluateVersion: (id: string, answers: Record<string, unknown>) =>
    request<import("./types").Evaluation>(`/versions/${id}/evaluate`, {
      method: "POST",
      body: JSON.stringify({ answers }),
    }),
  preview: (id: string, answers: Record<string, unknown>) =>
    request<import("./types").Evaluation>(`/forms/${id}/preview`, {
      method: "POST",
      body: JSON.stringify({ answers }),
    }),
  createDraft: (body: { versionId: string; answers: Record<string, unknown>; stash?: Record<string, unknown> }) =>
    request<import("./types").Draft>("/drafts", { method: "POST", body: JSON.stringify(body) }),
  draft: (id: string) => request<import("./types").Draft>(`/drafts/${id}`),
  restoreDraft: (id: string) => request<import("./types").Draft>(`/drafts/${id}/restore`),
  routeVersion: (versionId: string, body: {
    answers: Record<string, unknown>;
    previousPath?: string[] | null;
    changedFieldIds?: string[] | null;
    currentPage?: string | null;
    mode?: "full" | "incremental";
  }) => request<import("./types").RouteResult & {
    pageValues: Record<string, Record<string, string | boolean | null>>;
    droppedAnswers: string[];
    stash: Record<string, unknown>;
    evaluation: import("./types").Evaluation;
    landing: { page: string; reason: string };
  }>(`/versions/${versionId}/route`, { method: "POST", body: JSON.stringify(body) }),
  routeForm: (formId: string, body: {
    answers: Record<string, unknown>;
    previousPath?: string[] | null;
    changedFieldIds?: string[] | null;
    currentPage?: string | null;
    mode?: "full" | "incremental";
  }) => request<import("./types").RouteResult>(`/forms/${formId}/route`, { method: "POST", body: JSON.stringify(body) }),
  saveDraft: (id: string, body: { expectedRevision: number; answers: Record<string, unknown>; stash: Record<string, unknown>; currentPage?: string | null }) =>
    request<import("./types").Draft>(`/drafts/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  submit: (id: string, body: { requestNo: string; draftRevision: number; versionId?: string; answers: Record<string, unknown>; stash: Record<string, unknown>; visitedPath?: string[] }) =>
    request<{
      submissionId: string;
      idempotentReplay: boolean;
      effective: Record<string, string | boolean | null>;
      versionRevision: number;
      engineUsed?: string;
      ignoredHidden?: string[];
      pathWitness?: { pages: string[]; steps: { page: string; to: string | null; via: string }[]; entryPageId: string; submitPageId: string; verified: boolean } | null;
    }>(`/drafts/${id}/submit`, { method: "POST", body: JSON.stringify(body) }),
  submissions: (formId?: string) =>
    request<{ submissions: import("./types").SubmissionSummary[] }>(
      `/submissions${formId ? `?form_id=${formId}` : ""}`,
    ),
  submission: (id: string) => request<Record<string, unknown>>(`/submissions/${id}`),
  rebuildPlan: (versionId: string) =>
    request<{ status: string; buildMs: number; verifiedProbes: number }>(`/versions/${versionId}/plan/rebuild`, {
      method: "POST",
    }),
  bench: (versionId: string, fills: number) =>
    request<{ fills: number; branches: number; interpretedMs: number; compiledMs: number; speedup: number; consistent: boolean }>(
      `/versions/${versionId}/bench`,
      { method: "POST", body: JSON.stringify({ fills }) },
    ),
  benchHistory: () =>
    request<{ runs: { id: string; mode: string; fills: number; branches: number; totalMs: number; perFillMs: number; createdAt: string }[] }>(
      "/bench",
    ),
};
