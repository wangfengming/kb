import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

const src = fileURLToPath(new URL("./src", import.meta.url));

export default defineConfig({
  plugins: [react()],
  resolve: {
    // 具体前缀放在 @ 前面，避免 @/icons 被通用别名截走；tsconfig.app.json 同步维护
    alias: [
      { find: "@/icons", replacement: `${src}/components/icons` },
      { find: "@/components", replacement: `${src}/components` },
      { find: "@/api", replacement: `${src}/api` },
      { find: "@/utils", replacement: `${src}/utils` },
      { find: "@", replacement: src },
    ],
  },
  css: { modules: { localsConvention: "camelCaseOnly" } },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
    },
  },
});

