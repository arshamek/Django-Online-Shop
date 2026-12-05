/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Public base URL of the Django API origin, e.g. https://api.example.com (no secrets here). */
  readonly VITE_API_URL?: string;
  /** Request timeout in milliseconds (default 15000). */
  readonly VITE_API_TIMEOUT_MS?: string;
  /** Development-only demo mode. Ignored in production builds and whenever VITE_API_URL is set. */
  readonly VITE_DEMO_MODE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
