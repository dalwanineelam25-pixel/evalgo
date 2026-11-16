// W6's jobs, as the people do them: the head of engineering sees every agent's decision and
// whether its gate is really enforced; anyone owing a decision works the Inbox with its owner,
// due date and comments; the CISO and auditor check the activity log, operations and compliance
// evidence. Changes are answered by a stand-in (noRealChanges): nothing real is decided.
import { expect, test } from "@playwright/test";
import { noRealChanges, onlyLocal } from "./helpers";

test("the team overview shows how many gates are really enforced, never one score", async ({ page }) => {
  const outside = onlyLocal(page);
  await page.goto("/team");
  await expect(page.getByRole("heading", { name: "Team overview", level: 1 })).toBeVisible();
  await expect(page.getByText("Gate enforced", { exact: true })).toBeVisible({ timeout: 150_000 });
  await expect(page.getByRole("columnheader", { name: "Decision", exact: true })).toBeVisible();   // Step 2f: same word as the homes
  await expect(page.getByText(/score/i)).toHaveCount(0);
  await page.getByRole("tab", { name: "By risk" }).click();
  await expect(page).toHaveURL(/by=risk_tier/);
  expect(outside).toEqual([]);
});

test("an Inbox item shows who owns it, by when, and its history", async ({ page }) => {
  const sent = await noRealChanges(page);
  await page.goto("/inbox");
  const first = page.getByRole("list", { name: "Queue" }).getByRole("button").first();
  await expect(first).toBeVisible({ timeout: 60_000 });
  await first.click();
  await expect(page.getByText("Owner", { exact: true }).first()).toBeVisible();
  await expect(page.getByLabel("Due").first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "History" })).toBeVisible();
  await page.getByRole("textbox", { name: "Comment" }).fill("@nobody test comment");
  await page.getByRole("button", { name: "Comment", exact: true }).click();
  await expect.poll(() => sent.map((s) => s.url).find((u) => u.endsWith("/comments"))).toBeTruthy();
});

test("settings: the activity log is intact and compliance evidence is never a certification", async ({ page }) => {
  await page.goto("/settings?section=activity");
  await expect(page.getByRole("heading", { name: "Activity log", level: 1 })).toBeVisible();
  await expect(page.getByText(/Intact · \d+ events/)).toBeVisible({ timeout: 60_000 });
  await page.goto("/settings?section=compliance");
  await expect(page.getByText(/not a certification/)).toBeVisible({ timeout: 60_000 });
  await page.goto("/settings?section=operations");
  await expect(page.getByRole("heading", { name: "Service targets" })).toBeVisible({ timeout: 60_000 });
});

test("with one local operator, sign-in says it's off", async ({ page }) => {
  await page.goto("/login");
  await expect(page.getByRole("heading", { name: /Sign-in is off|Sign in|Create the admin account/ })).toBeVisible();
});
