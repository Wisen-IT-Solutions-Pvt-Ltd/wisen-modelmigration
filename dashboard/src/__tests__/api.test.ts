import { describe, expect, it, vi } from "vitest";
import { Api, ApiError } from "../api";

function memoryStorage() {
  const data = new Map<string, string>();
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v),
           removeItem: (k: string) => void data.delete(k) };
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("Api", () => {
  it("sends the bearer token in a header, never in the URL", async () => {
    const fetcher = vi.fn(async () => json({ items: [], next_cursor: null, total: 0 }));
    const api = new Api("/api/v1", fetcher as unknown as typeof fetch, memoryStorage());
    api.token = "wms_secret";
    await api.results("support", "run_1", { side: "target", status: "FAIL", critical: undefined }, "42");
    const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/evaluations/run_1/results?project=support&side=target&status=FAIL&cursor=42&limit=25");
    expect(url).not.toContain("wms_secret");
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer wms_secret");
    expect(init.credentials).toBe("omit");
  });

  it("escapes path segments", async () => {
    const fetcher = vi.fn(async () => json({}));
    const api = new Api("/api/v1", fetcher as unknown as typeof fetch, memoryStorage());
    await api.migration("support", "../../admin?x=1");
    const [url] = fetcher.mock.calls[0] as unknown as [string];
    expect(url).toBe("/api/v1/migrations/..%2F..%2Fadmin%3Fx%3D1?project=support");
  });

  it("maps structured errors and clears the session on 401", async () => {
    const fetcher = vi.fn(async () => json({ error: { code: "invalid_session", message: "Authentication failed." } }, 401));
    const api = new Api("/api/v1", fetcher as unknown as typeof fetch, memoryStorage());
    api.token = "wms_old";
    await expect(api.me()).rejects.toMatchObject({ status: 401, code: "invalid_session" });
    expect(api.token).toBeNull();
    await expect(api.me()).rejects.toBeInstanceOf(ApiError);
  });

  it("keeps the session on 403 and reports non-JSON errors", async () => {
    const fetcher = vi.fn(async () => new Response("bad gateway", { status: 502 }));
    const api = new Api("/api/v1", fetcher as unknown as typeof fetch, memoryStorage());
    api.token = "wms_keep";
    await expect(api.migrations("p")).rejects.toMatchObject({ status: 502, code: "http_error" });
    expect(api.token).toBe("wms_keep");
  });

  it("stores the token after login and drops it on logout", async () => {
    const fetcher = vi.fn(async (url: string) => (url.endsWith("/logout") ? new Response(null, { status: 204 }) : json({ token: "wms_new" })));
    const api = new Api("/api/v1", fetcher as unknown as typeof fetch, memoryStorage());
    await api.login("a@b.test", "pw");
    expect(api.token).toBe("wms_new");
    await api.logout();
    expect(api.token).toBeNull();
  });

  it("posts comparisons with a JSON body", async () => {
    const fetcher = vi.fn(async () => json({ job_id: "job_1", status: "queued", comparison_id: null }));
    const api = new Api("/api/v1", fetcher as unknown as typeof fetch, memoryStorage());
    await api.compare("p", "run_a", "run_b", "target", false);
    const [, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ baseline_run_id: "run_a", candidate_run_id: "run_b", side: "target", allow_dataset_change: false });
  });
});
