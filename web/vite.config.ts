/// <reference types="vitest/config" />
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The built app is served by EvalGo's FastAPI server from /static/app/ (decision 006):
// one container, nothing loaded from outside the machine.
const API = process.env.EVALGO_API ?? "http://127.0.0.1:8080";

export default defineConfig(({ command }) => ({
  // The dev server serves the app at / so its routes (/agents, …) load directly.
  base: command === "build" ? "/static/app/" : "/",
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "./src") } },
  build: { outDir: "../evalgo/web/static/app", emptyOutDir: true },
  // EVALGO_API points the dev server at another local API (a workstream's own host server).
  server: { proxy: { "/api": API, "/releases": API } },
  test: { globals: true, environment: "jsdom", setupFiles: ["./src/test/setup.ts"], include: ["src/**/*.test.tsx"] },
}));
