/**
 * Frontend runtime configuration.
 *
 * Only PUBLIC values live in VITE_* variables (they are embedded in the browser bundle). Never put API keys,
 * payment-provider credentials or AI keys here: the browser authenticates with an HttpOnly session cookie and
 * all provider secrets stay on the Django server.
 */
const raw = (import.meta.env["VITE_API_URL"] ?? "").trim();

/** Absolute API origin without trailing slash, or "" when no backend is configured. */
export const API_ORIGIN = raw.replace(/\/+$/, "");
export const API_BASE = API_ORIGIN ? `${API_ORIGIN}/api/v1` : "";
export const API_CONFIGURED = API_ORIGIN !== "";

const timeout = Number(import.meta.env["VITE_API_TIMEOUT_MS"] ?? 15000);
export const API_TIMEOUT_MS = Number.isFinite(timeout) && timeout > 0 ? timeout : 15000;

/**
 * Demo mode serves the old hard-coded catalogue. It exists for UI development only:
 *  - it is compiled out of production builds (import.meta.env.DEV is false there);
 *  - it is never used when a live API is configured (live always wins, the two are never mixed);
 *  - it is always announced with a visible banner (see DemoBanner).
 */
export const DEMO_MODE =
  import.meta.env.DEV === true && import.meta.env["VITE_DEMO_MODE"] === "true" && !API_CONFIGURED;

if (
  import.meta.env.DEV &&
  import.meta.env["VITE_DEMO_MODE"] === "true" &&
  API_CONFIGURED &&
  typeof console !== "undefined"
) {
  console.warn("[maral] VITE_DEMO_MODE ignored: VITE_API_URL is configured, using the live API.");
}

export type DataMode = "live" | "demo" | "unconfigured";
export const DATA_MODE: DataMode = DEMO_MODE ? "demo" : API_CONFIGURED ? "live" : "unconfigured";
