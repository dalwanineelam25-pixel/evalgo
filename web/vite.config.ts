/// <reference types="vitest/config" />
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The built app is served by EvalGo's FastAPI server from /static/app/ (decision 006):
// one container, nothing loaded from outside the machine.
export default defineConfig({
  base: "/static/app/",
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "./src") } },
  build: { outDir: "../evalgo/web/static/app", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:8080", "/releases": "http://127.0.0.1:8080" } },
  test: { globals: true, environment: "jsdom", setupFiles: ["./src/test/setup.ts"], include: ["src/**/*.test.tsx"] },
});
