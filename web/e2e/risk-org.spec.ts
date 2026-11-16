// Step 2f, risk and org: the CISO, auditor, release owner, head of engineering and platform lead
// each do their job from a cold start (explanation/ux/obvious-flows.md, job cards R1–R7).
// Every test registers a stand-in for every change (noRealChanges): nothing is created, adopted or
// approved in the shared data (coordinator's guard, 16 Nov night).
// Where a test needs a draft standard, the Library's answers for it are stubbed too, so it runs on
// any data.
import { expect as baseExpect, type Page, test } from "@playwright/test";
import { homeAs, isPhone, noRealChanges, onlyLocal } from "./helpers";

const expect = baseExpect.configure({ timeout: 45_000 });
test.setTimeout(180_000);

const DRAFT = {
  kind: "baseline", id: "e2e-no-leaks", title: "E2E no leaks", owner: "CISO / risk", required: true, applies_to: { all: true },
  latest: null, drafts: [{ version: "1.0.0", status: "draft" }], checks: 0, scenarios: 0, used_by: [], not_on_latest: [],
  not_adopted: [], exceptions: 0, updated_at: 0, trusted: null, binding_from: null,
  versions: [{ version: "1.0.0", status: "draft", published_at: null, published_by: null, changelog: "" }],
};

/** A draft standard only this test sees: the catalog gains it, and its detail is answered here. */
async function withDraft(page: Page, rules: unknown[] = []) {
  await page.route("**/api/library/catalog", async (route) => {
    try {
      const real = await (await route.fetch()).json();
      await route.fulfill({ json: [DRAFT, ...real] });
    } catch { /* the Library refetches every 30 s; one can still be in flight when the test ends */ }
  });
  await page.route(`**/api/library/objects/baseline/${DRAFT.id}/1.0.0`, (route) => route.fulfill({ json: {
    object: { ...DRAFT, version: "1.0.0", status: "draft", rules }, sha256: "0".repeat(64),
    validation: { all_checkable: true, changes: [], previous: null, checks: [], affected: [
      { agent: "itsm-agent", why: "applies to every agent", adopted: null, params_missing: [], scores: {} }] },
  } }));
}

test("CISO: “New standard” is one click from home and creates a required draft for every agent", async ({ page }) => {
  const outside = onlyLocal(page);
  const sent = await noRealChanges(page, { "/drafts": { version: "1.0.0" } });
  await homeAs(page, "ciso");
  await page.getByRole("link", { name: "New standard" }).click();
  await expect(page).toHaveURL(/\/library\?.*new=true/);
  const dialog = page.getByRole("dialog", { name: "New standard" });
  await dialog.getByLabel("Name").fill("No personal data in replies");
  await expect(dialog.getByRole("radio", { name: "Every agent" })).toBeChecked();
  await expect(dialog.getByRole("checkbox", { name: "Required by organization" })).toBeChecked();
  await dialog.getByRole("button", { name: "Create draft" }).click();
  const post = sent.find((r) => r.url.endsWith("/api/library/objects/baseline/no-personal-data-in-replies/drafts"));
  expect(post?.body).toMatchObject({ fields: { title: "No personal data in replies", required: true, applies_to: { all: true }, rules: [] } });
  expect(outside).toEqual([]);
});

test("CISO: a draft says what it requires in plain words, who approves exceptions, and its effect on each agent", async ({ page }) => {
  const sent = await noRealChanges(page, { "/checks": { object: {}, check: {}, interpretation: "No reply may contain a secret." } });
  await withDraft(page);
  await page.goto(`/library?kind=baseline&id=${DRAFT.id}`);
  for (const step of ["Requires", "Applies to", "Exceptions", "Effect on agents"]) await expect(page.getByText(step, { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /Request publish/ })).toBeDisabled();
  await expect(page.getByText("Add a check first")).toBeVisible();
  await expect(page.getByText("Second person")).toBeVisible();
  await expect(page.getByText("Must adopt")).toBeVisible();
  await page.getByRole("textbox", { name: "A check, in your words" }).fill("Never put a password or card number in a reply");
  await page.getByRole("button", { name: "Add check" }).click();
  expect(sent.some((r) => r.url.endsWith(`/${DRAFT.id}/1.0.0/checks`))).toBe(true);
});

test("CISO: what EvalGo can't check by code is refused with what it can check", async ({ page }) => {
  await noRealChanges(page);                         // registered first: the 422 below wins for /checks
  await withDraft(page);
  await page.route(`**/api/library/objects/baseline/${DRAFT.id}/1.0.0/checks`, (route) => route.fulfill({
    status: 422, json: { detail: "EvalGo can't check this by code yet. It can check: answer every message." } }));
  await page.goto(`/library?kind=baseline&id=${DRAFT.id}`);
  await page.getByRole("textbox", { name: "A check, in your words" }).fill("Be polite to every customer");
  await page.getByRole("button", { name: "Add check" }).click();
  await expect(page.getByRole("alert")).toContainText("can't check this by code yet");
});

test("CISO: a published required standard shows which agents haven't adopted it and that the gate refuses their GO", async ({ page }) => {
  const sent = await noRealChanges(page);
  const cat = await (await page.request.get("/api/library/catalog")).json();
  const base = cat.find((c: { id: string }) => c.id === "org-baseline");
  await page.goto("/library?kind=baseline&id=org-baseline");
  await expect(page.getByText("Requires", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Agents", exact: true })).toBeVisible();
  if (!base.not_adopted.length) return;
  await expect(page.getByText("Not adopted · gate refuses its GO").first()).toBeVisible();
  await page.getByRole("button", { name: "Review impact" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("Its last GO goes stale")).toBeVisible();
  await dialog.getByRole("button", { name: /Adopt v/ }).click();
  expect(sent.some((r) => /\/api\/agents\/[^/]+\/plan\/adopt$/.test(r.url))).toBe(true);     // answered by the stand-in
});

test("CISO: who complies is on the home, and evidence is one click from each agent", async ({ page }, info) => {
  await noRealChanges(page);
  await homeAs(page, "ciso");
  // a table on desktop; on a phone each agent is a card with the same labels
  const phone = isPhone(info.project.name);
  await expect(phone ? page.getByRole("listitem").getByText("Required standards", { exact: true }).first()
    : page.getByRole("columnheader", { name: "Required standards" })).toBeVisible();
  await page.getByRole("button", { name: /Missing a required standard/ }).click();
  await expect(page).toHaveURL(/filter=required/);
  const pack = page.getByRole("link", { name: "Evidence pack" }).first();     // desktop table only: a phone card is a button
  if (!phone && await pack.count()) await expect(pack).toHaveAttribute("href", /\/releases\/.+\/evidence\.zip$/);
  await expect(page.getByRole("link", { name: /Activity log/ })).toHaveAttribute("href", /section=activity/);
});

test("release owner: the queue holds their decisions, not the engineer's", async ({ page }) => {
  await noRealChanges(page);
  await homeAs(page, "release");
  const work = page.locator("section", { has: page.getByRole("heading", { name: /Needs you/ }) });
  await expect(work.getByText("NOT EVALUATED")).toHaveCount(0);
  await expect(work.getByRole("link", { name: /Run evaluation/ })).toHaveCount(0);
});

test("head of engineering: one table with decision, gate, traffic, cost, alerts and standards per agent", async ({ page }, info) => {
  test.skip(isPhone(info.project.name), "the wide columns are for desktop");
  await noRealChanges(page);
  await homeAs(page, "head_eng");
  const work = page.locator("section", { has: page.getByRole("heading", { name: /Needs you/ }) });
  await expect(work.getByText("Not connected", { exact: true })).toHaveCount(0);   // counted by the card instead
  await page.getByRole("link", { name: /By team/ }).click();
  for (const h of ["Decision", "Gate", /Traffic · 24 h/, "Cost", "Alerts", "Standards"]) {
    await expect(page.getByRole("columnheader", { name: h })).toBeVisible();
  }
  await expect(page.getByText(/score/i)).toHaveCount(0);
});

test("platform lead and auditor: roles say when they apply, and the log reads in plain words", async ({ page }) => {
  await noRealChanges(page);
  const me = await (await page.request.get("/api/auth/me")).json();
  await page.goto("/settings?section=people");
  if (me.mode !== "accounts") await expect(page.getByText("Roles apply once sign-in is on")).toBeVisible();
  await page.goto("/settings?section=activity");
  await expect(page.getByText(/Intact · \d+ events/)).toBeVisible({ timeout: 60_000 });
  await expect(page.locator("main table tbody td").filter({ hasText: /\/api\// })).toHaveCount(0);
  await page.goto("/settings?section=compliance");
  await expect(page.getByText("Evidence template · not a certification")).toBeVisible();
  await expect(page.getByText(/\bcertified\b/i)).toHaveCount(0);
});

test("the Library and team overview never scroll sideways", async ({ page }) => {
  await noRealChanges(page);
  await withDraft(page);
  for (const url of [`/library?kind=baseline&id=${DRAFT.id}`, "/library?kind=baseline&id=org-baseline", "/team"]) {
    await page.goto(url);
    await expect(page.locator("main [aria-busy=true]")).toHaveCount(0);
    const [scroll, inner] = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
    expect(scroll).toBeLessThanOrEqual(inner);
  }
});
