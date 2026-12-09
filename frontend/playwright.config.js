import { defineConfig } from "@playwright/test";

// A thin browser check. Most specs stub the backend, so only the dev server matters to them.
// chat-live.spec.js is not stubbed: it talks to the real backend (backend/e2e_server.py, real
// PostgreSQL, a fake model and clock) through the dev server's proxy.
export default defineConfig({
  testDir: "./e2e",
  webServer: [
    {
      command: "npm run dev -- --port 5199 --strictPort",
      url: "http://localhost:5199",
      reuseExistingServer: !process.env.CI,
      env: { BACKEND_URL: "http://localhost:8123" },
    },
    {
      command: "python -m uvicorn e2e_server:app_factory --factory --port 8123",
      cwd: "../backend",
      url: "http://localhost:8123/health",
      reuseExistingServer: !process.env.CI,
      timeout: 60_000,
    },
  ],
  use: { baseURL: "http://localhost:5199" },
});
