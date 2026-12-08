import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// The backend serves its routes with no prefix. Proxy them in development.
const backend = process.env.BACKEND_URL ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Two pages: the staff portal (index.html) and the patient chat (chat.html).
  build: {
    rollupOptions: { input: { main: resolve(import.meta.dirname, "index.html"), chat: resolve(import.meta.dirname, "chat.html") } },
  },
  server: {
    port: 5173,
    proxy: Object.fromEntries(
      ["/staff", "/services", "/branches", "/assistant", "/auth", "/profiles", "/holds", "/pending-actions"].map((p) => [p, backend]),
    ),
  },
});
