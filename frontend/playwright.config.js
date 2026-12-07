import { defineConfig } from "@playwright/test";

// A thin browser check. The backend is stubbed in the test, so only the dev server runs.
export default defineConfig({
  testDir: "./e2e",
  webServer: {
    command: "npm run dev -- --port 5199 --strictPort",
    url: "http://localhost:5199",
    reuseExistingServer: !process.env.CI,
  },
  use: { baseURL: "http://localhost:5199" },
});
