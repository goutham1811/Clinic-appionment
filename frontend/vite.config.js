import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// The backend serves its routes with no prefix. Proxy them in development.
const backend = process.env.BACKEND_URL ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // One application, index.html, served at `/` (decision 59). The other four pages are the older addresses:
  // each only sends the browser to the matching screen (src/redirect.js), so no server rewrite is needed.
  build: {
    rollupOptions: { input: { main: resolve(import.meta.dirname, "index.html"), app: resolve(import.meta.dirname, "app.html"), chat: resolve(import.meta.dirname, "chat.html"), privacy: resolve(import.meta.dirname, "privacy.html"), admin: resolve(import.meta.dirname, "admin.html") } },
  },
  server: {
    port: 5173,
    // "^/admin/" is a pattern, so the page /admin.html is not proxied. A plain path also covers what starts
    // with it: "/pending-action" covers "/pending-actions/…".
    proxy: {
      "^/admin/": backend,
      ...Object.fromEntries(
      ["/staff", "/services", "/branches", "/assistant", "/auth", "/profiles", "/account", "/holds", "/pending-action", "/appointments", "/availability", "/handoffs"].map((p) => [p, backend]),
      ),
    },
  },
});
