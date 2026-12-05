import type { z } from "zod";
import { API_BASE, API_CONFIGURED, API_TIMEOUT_MS } from "./env";
import { ApiError, type ApiErrorKind } from "./errors";

type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
type QueryValue = string | number | boolean | null | undefined | readonly (string | number)[];

export interface RequestOptions<T> {
  method?: Method;
  /** Query string values. null/undefined/""/[] are dropped; arrays are comma-joined (the API's convention). */
  query?: Record<string, QueryValue>;
  json?: unknown;
  form?: FormData;
  /** Cancellation. TanStack Query passes its signal here so unmounting/refining a search aborts the request. */
  signal?: AbortSignal | undefined;
  timeoutMs?: number;
  headers?: Record<string, string>;
  /** Validates the 2xx body. A mismatch becomes ApiError{kind:"invalid_response"}, never a silently wrong UI. */
  schema?: z.ZodType<T, z.ZodTypeDef, unknown>;
  idempotencyKey?: string;
  /** GETs retry once on network/timeout/5xx by default. Unsafe methods are never retried automatically. */
  retry?: boolean;
  /** Do not announce a 401 as "session lost" (login attempts, the initial /me probe). */
  silentAuth?: boolean;
  /** Guest cart capability token, sent as X-Guest-Token. */
  guestToken?: string | null;
}

// ---- module state (browser singleton) -------------------------------------------------------------------------
let csrfToken: string | null = null;
let csrfInFlight: Promise<string> | null = null;
let language = "fa";
let fetchImpl: typeof fetch | null = null;
const unauthorizedListeners = new Set<(e: ApiError) => void>();

export const setApiLanguage = (l: string) => {
  language = l;
};
export const getApiLanguage = () => language;
/** Subscribe to "the session is gone" (401 on an authenticated call). Returns an unsubscribe function. */
export const onUnauthorized = (cb: (e: ApiError) => void) => {
  unauthorizedListeners.add(cb);
  return () => {
    unauthorizedListeners.delete(cb);
  };
};
/** Tests only: inject a fetch with a cookie jar / mock. */
export const __setFetch = (f: typeof fetch | null) => {
  fetchImpl = f;
};
export const __resetClientState = () => {
  csrfToken = null;
  csrfInFlight = null;
  language = "fa";
  unauthorizedListeners.clear();
};
export const setCsrfToken = (t: string | null) => {
  csrfToken = t;
};

const doFetch = (input: string, init: RequestInit) => (fetchImpl ?? fetch)(input, init);

function buildUrl(path: string, query?: Record<string, QueryValue>) {
  const url = `${API_BASE}${path}`;
  if (!query) return url;
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) {
      if (v.length) p.set(k, v.join(","));
      continue;
    }
    p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `${url}?${s}` : url;
}

/** Flattens {field: ["msg"] | "msg" | {nested: ["msg"]}} to {field: ["msg", ...]} so forms can show them. */
function normalizeFields(raw: unknown): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  if (!raw || typeof raw !== "object") return out;
  const flat = (v: unknown): string[] => {
    if (typeof v === "string") return [v];
    if (Array.isArray(v)) return v.flatMap(flat);
    if (v && typeof v === "object") return Object.values(v).flatMap(flat);
    return [];
  };
  for (const [k, v] of Object.entries(raw)) {
    const m = flat(v);
    if (m.length) out[k] = m;
  }
  return out;
}

function toApiError(status: number, body: unknown, headers: Headers): ApiError {
  const env = (
    body && typeof body === "object" && "error" in body ? (body as { error: unknown }).error : null
  ) as { code?: string; message?: string; fields?: unknown; request_id?: string } | null;
  const code = typeof env?.code === "string" ? env.code : undefined;
  const retryAfterRaw = Number(headers.get("Retry-After"));
  let kind: ApiErrorKind;
  if (status === 401) kind = "unauthorized";
  else if (status === 403) kind = code === "csrf_failed" ? "csrf" : "forbidden";
  else if (status === 404) kind = "not_found";
  else if (status === 409) kind = "conflict";
  else if (status === 429) kind = "rate_limited";
  else if (status >= 500) kind = "server";
  else kind = "validation";
  return new ApiError({
    kind,
    status,
    ...(code !== undefined && { code }),
    ...(typeof env?.message === "string" && { message: env.message }),
    fields: normalizeFields(env?.fields),
    ...(typeof env?.request_id === "string" && { requestId: env.request_id }),
    ...(Number.isFinite(retryAfterRaw) && retryAfterRaw > 0 && { retryAfter: retryAfterRaw }),
  });
}

async function ensureCsrf(signal?: AbortSignal): Promise<string> {
  if (csrfToken) return csrfToken;
  csrfInFlight ??= (async () => {
    try {
      const r = await request<{ csrf_token: string }>("/auth/csrf", { silentAuth: true, signal });
      csrfToken = r.csrf_token;
      return r.csrf_token;
    } finally {
      csrfInFlight = null;
    }
  })();
  return csrfInFlight;
}

const sleep = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    const t = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(t);
        reject(new ApiError({ kind: "aborted" }));
      },
      { once: true },
    );
  });

async function attempt<T>(path: string, o: RequestOptions<T>, csrfRetried: boolean): Promise<T> {
  const method = o.method ?? "GET";
  const unsafe = method !== "GET";
  const headers: Record<string, string> = {
    Accept: "application/json",
    "Accept-Language": language,
    ...o.headers,
  };
  if (o.json !== undefined) headers["Content-Type"] = "application/json";
  if (o.idempotencyKey) headers["Idempotency-Key"] = o.idempotencyKey;
  if (o.guestToken) headers["X-Guest-Token"] = o.guestToken;
  if (unsafe) headers["X-CSRFToken"] = await ensureCsrf(o.signal);

  // timeout + caller cancellation are merged into one signal; we remember which one fired.
  const ctl = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    ctl.abort();
  }, o.timeoutMs ?? API_TIMEOUT_MS);
  const onCallerAbort = () => ctl.abort();
  if (o.signal?.aborted) ctl.abort();
  else o.signal?.addEventListener("abort", onCallerAbort, { once: true });

  let res: Response;
  let text: string;
  try {
    res = await doFetch(buildUrl(path, o.query), {
      method,
      headers,
      credentials: "include",
      signal: ctl.signal,
      ...(o.json !== undefined && { body: JSON.stringify(o.json) }),
      ...(o.form !== undefined && { body: o.form }),
    });
    text = await res.text(); // the timeout also covers reading the body
  } catch (e) {
    if (timedOut) throw new ApiError({ kind: "timeout", cause: e });
    if (o.signal?.aborted || (e instanceof DOMException && e.name === "AbortError"))
      throw new ApiError({ kind: "aborted", cause: e });
    throw new ApiError({ kind: "network", cause: e });
  } finally {
    clearTimeout(timer);
    o.signal?.removeEventListener("abort", onCallerAbort);
  }

  let body: unknown = undefined;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = undefined;
    }
  }

  if (!res.ok) {
    const err = toApiError(res.status, body, res.headers);
    if (err.kind === "csrf" && !csrfRetried && unsafe) {
      csrfToken = null;
      return attempt(path, o, true);
    }
    if (err.kind === "unauthorized" && !o.silentAuth && err.code !== "invalid_credentials")
      unauthorizedListeners.forEach((cb) => cb(err));
    throw err;
  }
  if (res.status === 204 || text === "") return undefined as T;
  if (body === undefined)
    throw new ApiError({
      kind: "invalid_response",
      status: res.status,
      message: "Non-JSON success body",
    });
  if (
    body &&
    typeof body === "object" &&
    "csrf_token" in body &&
    typeof (body as { csrf_token: unknown }).csrf_token === "string"
  ) {
    csrfToken = (body as { csrf_token: string }).csrf_token; // login / register / refresh rotate it
  }
  if (o.schema) {
    const parsed = o.schema.safeParse(body);
    if (!parsed.success) {
      if (import.meta.env.DEV)
        console.error(`[api] ${method} ${path} does not match the contract`, parsed.error.issues);
      throw new ApiError({
        kind: "invalid_response",
        status: res.status,
        message: parsed.error.issues[0]?.message ?? "invalid",
        cause: parsed.error,
      });
    }
    return parsed.data;
  }
  return body as T;
}

export async function request<T = unknown>(path: string, o: RequestOptions<T> = {}): Promise<T> {
  if (!API_CONFIGURED) throw new ApiError({ kind: "unconfigured" });
  const canRetry = o.retry ?? (o.method ?? "GET") === "GET";
  for (let n = 0; ; n++) {
    try {
      return await attempt(path, o, false);
    } catch (e) {
      const transient =
        e instanceof ApiError &&
        (e.kind === "network" || e.kind === "timeout" || (e.kind === "server" && e.status >= 502));
      if (!canRetry || !transient || n >= 1) throw e;
      await sleep(400, o.signal);
    }
  }
}

/** Keeps the cookie session alive and rotates the CSRF token (docs/api/ACCOUNTS_API.md). Call while signed in. */
export const refreshSession = () =>
  request<{ csrf_token: string; expires_at: string }>("/auth/refresh", {
    method: "POST",
    silentAuth: true,
  });
