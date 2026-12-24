// Minimal REST client. The session token is kept in sessionStorage (cleared when the tab
// closes) and sent as a Bearer token; it is never put in URLs or logged. The dashboard never
// sees provider credentials: they exist only in the API/worker environment.
import type {
  Assessment, DatasetDetail, EvaluationDetail, Job, Me, MigrationDetail, MigrationInfo, Page, RunComparison,
  RunInfo, SideResult, TestCaseData,
} from "./types";

const TOKEN_KEY = "wmm.session";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

type Fetch = typeof fetch;
type Params = Record<string, string | number | boolean | undefined | null>;

export class Api {
  constructor(private base = "/api/v1", private fetcher: Fetch = (...a) => fetch(...a),
              private storage: Pick<Storage, "getItem" | "setItem" | "removeItem"> | null =
                typeof sessionStorage === "undefined" ? null : sessionStorage) {}

  get token(): string | null {
    return this.storage?.getItem(TOKEN_KEY) ?? null;
  }

  set token(value: string | null) {
    if (value) this.storage?.setItem(TOKEN_KEY, value);
    else this.storage?.removeItem(TOKEN_KEY);
  }

  async request<T>(path: string, init: RequestInit = {}, raw = false): Promise<T> {
    const headers = new Headers(init.headers);
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`);
    if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await this.fetcher(`${this.base}${path}`, { ...init, headers, credentials: "omit" });
    if (!response.ok) {
      let code = "http_error";
      let message = `Request failed (${response.status})`;
      try {
        const body = (await response.json()) as { error?: { code?: string; message?: string } };
        code = body.error?.code ?? code;
        message = body.error?.message ?? message;
      } catch {
        /* non-JSON error body */
      }
      if (response.status === 401) this.token = null;
      throw new ApiError(response.status, code, message);
    }
    return (raw ? response : await response.json()) as T;
  }

  q(params: Params): string {
    const usp = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") usp.set(k, String(v));
    const s = usp.toString();
    return s ? `?${s}` : "";
  }

  async login(email: string, password: string): Promise<void> {
    const r = await this.request<{ token: string }>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
    this.token = r.token;
  }

  async logout(): Promise<void> {
    try { await this.request("/auth/logout", { method: "POST" }, true); } finally { this.token = null; }
  }

  me() { return this.request<Me>("/auth/me"); }

  migrations(project: string, cursor?: string | null, search?: string) {
    return this.request<Page<MigrationInfo>>(`/migrations${this.q({ project, cursor, search, limit: 25 })}`);
  }

  migration(project: string, id: string) {
    return this.request<MigrationDetail>(`/migrations/${encodeURIComponent(id)}${this.q({ project })}`);
  }

  runs(project: string, migrationId?: string, cursor?: string | null) {
    return this.request<Page<RunInfo>>(`/evaluations${this.q({ project, migration_id: migrationId, cursor, limit: 25 })}`);
  }

  evaluation(project: string, runId: string) {
    return this.request<EvaluationDetail>(`/evaluations/${encodeURIComponent(runId)}${this.q({ project })}`);
  }

  results(project: string, runId: string, filters: Params, cursor?: string | null) {
    return this.request<Page<SideResult>>(
      `/evaluations/${encodeURIComponent(runId)}/results${this.q({ project, ...filters, cursor, limit: 25 })}`);
  }

  assess(project: string, runId: string) {
    return this.request<{ assessment: Assessment }>(`/evaluations/${encodeURIComponent(runId)}/assess${this.q({ project })}`, {
      method: "POST", body: JSON.stringify({}),
    });
  }

  dataset(project: string, id: string) {
    return this.request<DatasetDetail>(`/datasets/${encodeURIComponent(id)}${this.q({ project })}`);
  }

  cases(project: string, id: string, filters: Params, cursor?: string | null) {
    return this.request<Page<TestCaseData>>(`/datasets/${encodeURIComponent(id)}/cases${this.q({ project, ...filters, cursor, limit: 25 })}`);
  }

  compare(project: string, baseline: string, candidate: string, side: string, allowDatasetChange: boolean) {
    return this.request<{ job_id: string; status: string; comparison_id: string | null }>(`/comparisons${this.q({ project })}`, {
      method: "POST",
      body: JSON.stringify({ baseline_run_id: baseline, candidate_run_id: candidate, side, allow_dataset_change: allowDatasetChange }),
    });
  }

  comparison(project: string, id: string) {
    return this.request<{ comparison_id: string; result: RunComparison }>(`/comparisons/${encodeURIComponent(id)}${this.q({ project })}`);
  }

  job(project: string, id: string) {
    return this.request<Job>(`/jobs/${encodeURIComponent(id)}${this.q({ project })}`);
  }

  /** Download a report with the Authorization header (no token in the URL). */
  async download(project: string, runId: string, format: "markdown" | "html" | "json" | "junit"): Promise<void> {
    const ext = { markdown: "md", html: "html", json: "json", junit: "xml" }[format];
    const response = await this.request<Response>(`/reports/${encodeURIComponent(runId)}${this.q({ project, format, download: true })}`, {}, true);
    const url = URL.createObjectURL(await response.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = `${runId}.${ext}`;
    a.rel = "noopener";
    a.click();
    URL.revokeObjectURL(url);
  }
}

export const api = new Api();
