import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development the API runs on :8000; in the container nginx proxies /api the same way.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        rewrite: (p) => p.replace(/^\/api/, ""),
        headers: { "X-API-Key": process.env.API_KEY ?? "local-dev-key" },
      },
    },
  },
});
