import { defineConfig, devices } from "@playwright/test";

// End-to-end checks of each persona's main job, against the running app
// (docker compose -f deploy/compose.yaml up -d --build). Never touches real data:
// tests that act on the Inbox cancel before confirming.
export default defineConfig({
  testDir: "./e2e",
  timeout: 120_000,
  // Six workstreams share one machine and one database while this is built; screens can take a while.
  expect: { timeout: 45_000 },
  use: { baseURL: process.env.EVALGO_URL ?? "http://127.0.0.1:8080", trace: "retain-on-failure" },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
  ],
});
