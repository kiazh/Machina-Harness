import { defineConfig } from "vitest/config";

// Build straight into the Python package so wheels ship the compiled client.
// The dev server proxies the API to a locally running `machina web --no-pair`.
export default defineConfig({
  base: "/",
  publicDir: "public",
  build: {
    outDir: "../machina/web/static",
    emptyOutDir: true,
    target: "es2022",
    sourcemap: false,
    assetsInlineLimit: 0,
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/health": "http://127.0.0.1:8000",
    },
  },
  test: {
    environment: "jsdom",
    include: ["test/**/*.test.ts"],
    restoreMocks: true,
  },
});
