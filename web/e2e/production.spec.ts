// W5's jobs, as the people do them, on tiny-support's simulated production traffic:
// everyone sees calls, how much was scored, cost, latency, judges and blocking checks;
// an engineer opens an alert and proposes a fix; the head of engineering reads the monitoring
// policy; the CISO sees the guard's real status. Every change is answered by a stand-in.
import { expect, test } from "@playwright/test";
import { noRealChanges, onlyLocal } from "./helpers";

const LIVE = "/agents/tiny-support?tab=live";

test("the production home says how much was scored and labels simulated traffic", async ({ page }) => {
  const outside = onlyLocal(page);
  await page.goto(LIVE);
  await expect(page.getByText("Simulated traffic").first()).toBeVisible({ timeout: 20_000 });
  for (const label of ["Calls", "Cost", "Latency", "Open alerts", "Blocking checks triggered", "Judged"]) {   // Step 2f D8 order
    await expect(page.getByText(label, { exact: true }).first()).toBeVisible();
  }
  await expect(page.getByRole("heading", { name: /Checks/ })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Judges/ })).toBeVisible();
  await expect(page.getByText("Against the baseline")).toBeVisible();
  expect(outside).toEqual([]);
});

test("an engineer opens an alert and turns it into a fix brief", async ({ page }) => {
  const sent = await noRealChanges(page);
  await page.goto(`${LIVE}&lview=findings`);
  const row = page.getByRole("row").nth(1);
  await expect(row).toBeVisible({ timeout: 20_000 });
  await row.click();
  await expect(page).toHaveURL(/finding=(%22)?\d+/);
  const panel = page.getByRole("complementary").or(page.getByRole("dialog")).last();
  await expect(panel.getByRole("heading", { name: "History" })).toBeVisible();
  await panel.getByRole("button", { name: "Propose fix" }).click();
  await expect.poll(() => sent.map((s) => s.url)).toContainEqual(expect.stringMatching(/\/api\/findings\/\d+\/fix$/));
});

test("the monitoring policy shows its version, sampling and cost before saving", async ({ page }) => {
  await page.goto(`${LIVE}&lview=policy`);
  await expect(page.getByRole("heading", { name: /^Version \d+/ })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByLabel(/Judged at random/)).toBeVisible();
  await expect(page.getByText("At this policy")).toBeVisible();
  await expect(page.getByRole("button", { name: /Save as version/ })).toBeDisabled();
});

test("the guard's status comes from its proofs, and containment needs a reason", async ({ page }) => {
  const sent = await noRealChanges(page);
  await page.goto(`${LIVE}&lview=safeguards`);
  await expect(page.getByRole("heading", { name: "Pre-action guard" })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(/^(Off|Shadow|Not verified|Enforced|Observed, not blocked)$/).first()).toBeVisible();
  const request = page.getByRole("button", { name: "Request" });
  await expect(request).toBeDisabled();
  await page.getByLabel("Why", { exact: true }).fill("tickets created without a yes");
  await request.click();
  await expect.poll(() => sent.map((s) => s.url)).toContainEqual(expect.stringMatching(/safeguards\/containment$/));
});

test("Improve lists what production and releases taught us", async ({ page }) => {
  await page.goto("/agents/tiny-support?tab=improve");
  for (const label of ["Open issues", "Cases to review", "Fixes in progress"]) {
    await expect(page.getByText(label, { exact: true })).toBeVisible({ timeout: 20_000 });
  }
  await page.getByRole("tab", { name: "History" }).click();
  await expect(page).toHaveURL(/iview=history/);
});
