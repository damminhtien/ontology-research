import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const frontendRoot = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  root: frontendRoot,
  base: "/static/dist/",
  plugins: [react()],
  resolve: {
    alias: [{
      find: /^maplibre-gl$/,
      replacement: fileURLToPath(new URL("./node_modules/maplibre-gl/dist/maplibre-gl.mjs", import.meta.url)),
    }],
  },
  build: {
    outDir: fileURLToPath(new URL("../static/dist/", import.meta.url)),
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    host: "127.0.0.1",
    strictPort: true,
    proxy: {
      "/api": "http://127.0.0.1:8787",
    },
  },
});
