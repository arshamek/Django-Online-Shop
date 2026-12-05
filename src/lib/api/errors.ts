export type ApiErrorKind =
  | "network" // the request never reached the server (offline, DNS, CORS, refused)
  | "timeout" // our own timeout fired
  | "aborted" // the caller cancelled (navigation, unmount, superseded query)
  | "unauthorized" // 401: not signed in / session ended
  | "forbidden" // 403 (permission, suspended account)
  | "csrf" // 403 csrf_failed
  | "not_found" // 404
  | "validation" // 400/422 with field messages or a business-rule code
  | "conflict" // 409
  | "rate_limited" // 429
  | "server" // 5xx or a non-JSON error body
  | "invalid_response" // 2xx whose body does not match the contract we expect
  | "unconfigured"; // no API URL configured

export interface ApiErrorInit {
  kind: ApiErrorKind;
  status?: number;
  code?: string;
  message?: string;
  fields?: Record<string, string[]>;
  requestId?: string;
  retryAfter?: number;
  cause?: unknown;
}

/** One normalized error type for every failure path. UI code only ever has to look at `kind`, `code`, `fields`. */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number;
  readonly code: string;
  readonly fields: Record<string, string[]>;
  readonly requestId: string | undefined;
  readonly retryAfter: number | undefined;

  constructor(init: ApiErrorInit) {
    super(
      init.message ?? init.code ?? init.kind,
      init.cause !== undefined ? { cause: init.cause } : undefined,
    );
    this.name = "ApiError";
    this.kind = init.kind;
    this.status = init.status ?? 0;
    this.code = init.code ?? init.kind;
    this.fields = init.fields ?? {};
    this.requestId = init.requestId;
    this.retryAfter = init.retryAfter;
  }

  /** Worth showing a "retry" button for. */
  get retryable() {
    return (
      this.kind === "network" ||
      this.kind === "timeout" ||
      this.kind === "server" ||
      this.kind === "rate_limited"
    );
  }
}

export const isApiError = (e: unknown): e is ApiError => e instanceof ApiError;

/** Persian, user-facing text. Server messages are only shown for validation errors, where they are localized. */
export function errorText(e: unknown): string {
  if (!isApiError(e)) return "خطای ناشناخته رخ داد. دوباره تلاش کنید.";
  switch (e.kind) {
    case "network":
      return "ارتباط با سرور برقرار نشد. اتصال اینترنت خود را بررسی کنید.";
    case "timeout":
      return "پاسخ سرور بیش از حد طول کشید. دوباره تلاش کنید.";
    case "unauthorized":
      return "برای ادامه وارد حساب کاربری شوید.";
    case "forbidden":
      return e.code === "account_suspended"
        ? "حساب شما مسدود است. با پشتیبانی تماس بگیرید."
        : "دسترسی لازم را ندارید.";
    case "csrf":
      return "نشست امنیتی منقضی شده است. صفحه را دوباره بارگذاری کنید.";
    case "not_found":
      return "مورد درخواستی پیدا نشد.";
    case "rate_limited":
      return e.retryAfter
        ? `تعداد درخواست‌ها زیاد است. ${e.retryAfter} ثانیه بعد دوباره تلاش کنید.`
        : "تعداد درخواست‌ها زیاد است. کمی بعد دوباره تلاش کنید.";
    case "conflict":
      return e.message || "این درخواست با وضعیت فعلی هماهنگ نیست.";
    case "validation":
      return e.message && e.message !== "Validation failed."
        ? e.message
        : "اطلاعات واردشده معتبر نیست.";
    case "invalid_response":
      return "پاسخ سرور نامعتبر بود. لطفاً بعداً دوباره تلاش کنید.";
    case "unconfigured":
      return "آدرس سرور (VITE_API_URL) تنظیم نشده است.";
    case "aborted":
      return "درخواست لغو شد.";
    default:
      return "خطایی در سرور رخ داد. دوباره تلاش کنید.";
  }
}

/** First message for a field, for rendering under an input. */
export const fieldError = (e: unknown, ...names: string[]): string | undefined => {
  if (!isApiError(e)) return undefined;
  for (const n of names) {
    const m = e.fields[n];
    if (m?.length) return m[0];
  }
  return undefined;
};
