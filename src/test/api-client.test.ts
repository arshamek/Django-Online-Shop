import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { z } from "zod";
import {
  __resetClientState,
  __setFetch,
  onUnauthorized,
  request,
  setApiLanguage,
} from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
const csrf = () => json(200, { csrf_token: "tok1" });

let calls: { url: string; init: RequestInit }[] = [];
const mock = (...responses: (Response | Error | ((i: RequestInit) => Promise<Response>))[]) => {
  calls = [];
  const queue = [...responses];
  __setFetch((async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    const next = queue.shift();
    if (!next) throw new Error("unexpected fetch " + url);
    if (next instanceof Error) throw next;
    return typeof next === "function" ? next(init) : next;
  }) as typeof fetch);
};
const err = async (p: Promise<unknown>) =>
  (await p.then(
    () => null,
    (e: unknown) => e,
  )) as ApiError;

beforeEach(() => {
  __resetClientState();
});
afterEach(() => {
  __setFetch(null);
  vi.useRealTimers();
});

describe("api client", () => {
  it("builds URLs from the configured origin, drops empty query values and joins arrays", async () => {
    mock(json(200, { ok: 1 }));
    await request("/products", {
      query: { q: "", brand: ["a", "b"], page: 2, sale: true, none: undefined },
    });
    expect(calls[0]!.url).toBe("http://api.test/api/v1/products?brand=a%2Cb&page=2&sale=true");
    expect(calls[0]!.init.credentials).toBe("include");
  });

  it("sends the active language", async () => {
    mock(json(200, {}));
    setApiLanguage("tr");
    await request("/x");
    expect((calls[0]!.init.headers as Record<string, string>)["Accept-Language"]).toBe("tr");
  });

  it("fetches a CSRF token once and sends it on unsafe methods only", async () => {
    mock(json(200, {}), csrf(), json(201, { a: 1 }), json(201, { a: 2 }));
    await request("/x");
    await request("/y", { method: "POST", json: {} });
    await request("/z", { method: "POST", json: {} });
    expect(calls.map((c) => c.url.replace("http://api.test/api/v1", ""))).toEqual([
      "/x",
      "/auth/csrf",
      "/y",
      "/z",
    ]);
    expect((calls[2]!.init.headers as Record<string, string>)["X-CSRFToken"]).toBe("tok1");
    expect((calls[0]!.init.headers as Record<string, string>)["X-CSRFToken"]).toBeUndefined();
  });

  it("refreshes the CSRF token and retries once on csrf_failed", async () => {
    mock(
      csrf(),
      json(403, { error: { code: "csrf_failed", message: "x" } }),
      json(200, { csrf_token: "tok2" }),
      json(201, { ok: true }),
    );
    await expect(request("/y", { method: "POST", json: {} })).resolves.toEqual({ ok: true });
    expect((calls[3]!.init.headers as Record<string, string>)["X-CSRFToken"]).toBe("tok2");
  });

  it("adopts the rotated csrf_token returned by login/refresh", async () => {
    mock(csrf(), json(200, { csrf_token: "rotated" }), json(200, {}));
    await request("/auth/refresh", { method: "POST" });
    await request("/y", { method: "POST", json: {} });
    expect((calls[2]!.init.headers as Record<string, string>)["X-CSRFToken"]).toBe("rotated");
  });

  it("normalizes validation errors with field messages", async () => {
    mock(
      csrf(),
      json(400, {
        error: {
          code: "validation_error",
          message: "Validation failed.",
          fields: { city: ["بد"], address: { line1: ["کوتاه"] } },
          request_id: "r1",
        },
      }),
    );
    const e = await err(request("/me/addresses", { method: "POST", json: {} }));
    expect(e.kind).toBe("validation");
    expect(e.fields).toEqual({ city: ["بد"], address: ["کوتاه"] });
    expect(e.requestId).toBe("r1");
  });

  it("maps 401 to unauthorized and announces it, except for failed logins", async () => {
    const seen = vi.fn();
    onUnauthorized(seen);
    mock(json(401, { error: { code: "not_authenticated", message: "x" } }));
    expect((await err(request("/orders"))).kind).toBe("unauthorized");
    expect(seen).toHaveBeenCalledTimes(1);
    mock(csrf(), json(401, { error: { code: "invalid_credentials", message: "x" } }));
    await err(request("/auth/login", { method: "POST", json: {}, silentAuth: true }));
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it("maps 404/409/429/5xx and non-JSON error pages", async () => {
    mock(json(404, { error: { code: "not_found", message: "x" } }));
    expect((await err(request("/a"))).kind).toBe("not_found");
    mock(csrf(), json(409, { error: { code: "conflict", message: "x" } }));
    expect((await err(request("/a", { method: "POST", json: {} }))).kind).toBe("conflict");
    mock(json(429, { error: { code: "throttled", message: "x" } }, { "Retry-After": "7" }));
    const t = await err(request("/a"));
    expect(t.kind).toBe("rate_limited");
    expect(t.retryAfter).toBe(7);
    mock(
      new Response("<html>Bad gateway</html>", { status: 502 }),
      new Response("<html>Bad gateway</html>", { status: 502 }),
    );
    expect((await err(request("/a"))).kind).toBe("server");
  });

  it("retries a GET once on network failure, but never a POST", async () => {
    mock(new TypeError("fetch failed"), json(200, { ok: 1 }));
    await expect(request("/a")).resolves.toEqual({ ok: 1 });
    expect(calls).toHaveLength(2);
    mock(csrf(), new TypeError("fetch failed"));
    expect((await err(request("/a", { method: "POST", json: {} }))).kind).toBe("network");
    expect(calls).toHaveLength(2);
  });

  it("times out", async () => {
    mock(
      ...[1, 2].map(
        () => (init: RequestInit) =>
          new Promise<Response>((_, rej) =>
            init.signal?.addEventListener("abort", () =>
              rej(new DOMException("aborted", "AbortError")),
            ),
          ),
      ),
    );
    const e = await err(request("/slow", { timeoutMs: 20 }));
    expect(e.kind).toBe("timeout");
  });

  it("honours caller cancellation distinctly from a timeout", async () => {
    const ctl = new AbortController();
    mock(
      (init) =>
        new Promise<Response>((_, rej) =>
          init.signal?.addEventListener("abort", () =>
            rej(new DOMException("aborted", "AbortError")),
          ),
        ),
    );
    const p = err(request("/slow", { signal: ctl.signal, timeoutMs: 5000 }));
    ctl.abort();
    expect((await p).kind).toBe("aborted");
  });

  it("validates success bodies against the schema", async () => {
    mock(json(200, { id: 5 }));
    const e = await err(request("/a", { schema: z.object({ id: z.string() }) }));
    expect(e.kind).toBe("invalid_response");
  });

  it("sends the guest token and idempotency key headers", async () => {
    mock(csrf(), json(201, {}));
    await request("/orders", { method: "POST", json: {}, guestToken: "g1", idempotencyKey: "k1" });
    const h = calls[1]!.init.headers as Record<string, string>;
    expect(h["X-Guest-Token"]).toBe("g1");
    expect(h["Idempotency-Key"]).toBe("k1");
  });
});
