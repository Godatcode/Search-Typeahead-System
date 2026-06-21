import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The frontend calls the backend through a "/api" prefix. In dev, Vite proxies
// "/api/*" to the FastAPI server (port 8077) and strips the prefix, so the app
// never hardcodes the backend host and there are no CORS issues.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8077",
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
  },
});
