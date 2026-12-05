import { defineConfig } from "vitest/config";
import path from "node:path";

// Opt-in end-to-end run of the REAL api client against a RUNNING Django backend:
//   MARAL_LIVE_API=http://127.0.0.1:8000 npm run test:live
export default defineConfig({
  test: {
    environment: "node",
    globals: true,
    include: ["src/**/*.live.test.ts"],
    env: { VITE_API_URL: process.env["MARAL_LIVE_API"] ?? "", VITE_API_TIMEOUT_MS: "20000" },
    testTimeout: 60_000,
  },
  resolve: { alias: { "@": path.resolve(__dirname, "./src") } },
});
