import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const src = fileURLToPath(new URL("./src", import.meta.url));

export default defineConfig(({ mode }) => ({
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
    port: mode === "spring" ? 5175 : 5173,
    strictPort: mode === "spring" || mode === "python",
    proxy: {
      "/api": {
        target:
          process.env.KB_WEB_API_TARGET ?? (mode === "spring" ? "http://127.0.0.1:8080" : "http://127.0.0.1:8000"),
        changeOrigin: true,
      },
    },
  },
}));
