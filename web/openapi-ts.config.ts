import { defineConfig } from "@hey-api/openapi-ts";

// The typed client is generated from FastAPI's own schema (web/openapi.json, written by
// `npm run api`), so screens and API can't drift apart (decision 006).
export default defineConfig({
  input: "./openapi.json",
  output: { path: "./src/api/gen" },
  plugins: ["@hey-api/client-fetch", "@hey-api/typescript", "@hey-api/sdk"],
});
