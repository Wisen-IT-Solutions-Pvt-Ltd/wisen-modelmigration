import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

// The dev server proxies /api to a backend started with: wisen-migrate serve --port 8080
// Override the target with WMM_API_URL (environment or .env file).
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "WMM_");
  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: { "/api": { target: env.WMM_API_URL ?? "http://127.0.0.1:8080", changeOrigin: false } },
    },
    build: { outDir: "dist", sourcemap: false },
  };
});
