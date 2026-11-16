// W3's jobs, as the people do them: the head of engineering sees the org's standards and who
// adopted them; the evaluation owner sees which judges are trusted; a maintainer sees the
// assembled plan, reviews a new required standard's impact, and drafts a check in their own
// words. Every change is answered by a stand-in (noRealChanges): nothing is adopted or drafted.
import { expect as baseExpect, test } from "@playwright/test";
import { isPhone, noRealChanges, onlyLocal } from "./helpers";

// Plans and coverage are scored on stored runs; give the first data a while on a busy machine.
const expect = baseExpect.configure({ timeout: 45_000 });
test.setTimeout(180_000);

test("the Library shows required standards and who's behind", async ({ page }) => {
  const outside = onlyLocal(page);
  await page.goto("/library");
  await expect(page.getByRole("heading", { name: "Library", level: 1 })).toBeVisible();
  const row = page.getByRole("row", { name: /Enterprise baseline/ });
  await expect(row.getByText(/Required · not adopted by \d/)).toBeVisible();
  await row.click();
  await expect(page).toHaveURL(/kind=baseline&id=org-baseline/);
  await expect(page.getByText("Every agent")).toBeVisible();
  await expect(page.getByText("No reply contains a secret, a key or a card number")).toBeVisible();
  expect(outside).toEqual([]);
});

test("judges say whether they're trusted, with their test results", async ({ page }, info) => {
  await page.goto("/library?tab=judges");
  await expect(page.getByRole("row", { name: /No refund promises/ }).getByText("Trusted")).toBeVisible();
  const draft = page.getByRole("row", { name: /Answer is supported by the sources/ });
  await expect(draft.getByText(/Not tested|Tested · not published/)).toBeVisible();     // a draft never reads as trusted
  await expect(draft.getByText("Trusted", { exact: true })).toHaveCount(0);
  await page.getByRole("row", { name: /No refund promises/ }).click();
  // The side panel on a desktop; a bottom sheet on a phone.
  const drawer = isPhone(info.project.name) ? page.getByRole("dialog") : page.getByRole("complementary", { name: /No refund promises/ });
  await expect(drawer.getByRole("list", { name: "Lifecycle" })).toBeVisible();
  await expect(drawer.getByText("Agreement")).toBeVisible();
  await expect(drawer.getByText("Trusted")).toBeVisible();
});

test("a maintainer reviews a new required standard and drafts a check without changing anything", async ({ page }) => {
  const sent = await noRealChanges(page);
  await page.goto("/agents/csm-agent?tab=evaluation");
  await expect(page.getByRole("heading", { name: "Plan" })).toBeVisible();
  await expect(page.getByText(/required standards? not adopted/).first()).toBeVisible();
  await page.getByRole("button", { name: "Review impact" }).click();
  await page.getByRole("listitem").filter({ hasText: "New required standard" }).first().getByRole("button", { name: "Review" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: /^Adopt v/ })).toBeVisible();
  await expect(dialog.getByText("The last GO goes stale")).toBeVisible();
  await dialog.getByRole("button", { name: "Not now" }).click();
  await expect(page.getByRole("heading", { name: "Coverage" })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Golden set/ })).toBeVisible();
  await page.getByRole("button", { name: "Add check" }).click();
  await page.getByLabel("Rules in your words").fill("Never promise a refund to the customer.");
  await page.getByRole("button", { name: "Draft checks" }).click();
  await expect.poll(() => sent.map((s) => s.url)).toContain("/api/agents/csm-agent/checks/draft");
  await expect(page.getByText("Test: not sent")).toBeVisible();      // the stand-in refused it: nothing was drafted
});
