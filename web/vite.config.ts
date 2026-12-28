import tailwind from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { resolve } from "node:path";
import { defineConfig, type ProxyOptions } from "vite";

const api: ProxyOptions = {
  target: "http://127.0.0.1:4747",
  changeOrigin: true,
  configure: (proxy) => proxy.on("proxyReq", (request) => request.removeHeader("origin")),
};

// `vite build` makes the operator app plus the landing page at /site.
// `vite build --mode site` makes only the landing page, ready for static hosting.
export default defineConfig(({ mode }) => {
  const app = resolve(import.meta.dirname, "index.html");
  const site = resolve(import.meta.dirname, "site/index.html");
  const only = mode === "site";
  const input: Record<string, string> = only ? { site } : { app, site };
  return {
    root: import.meta.dirname,
    plugins: [react(), tailwind()],
    server: { proxy: { "/api": api, "/files": api, "/site/proof.json": api } },
    build: {
      outDir: resolve(import.meta.dirname, only ? "dist-site" : "dist"),
      emptyOutDir: true,
      chunkSizeWarningLimit: 800,
      rollupOptions: { input },
    },
  };
});
