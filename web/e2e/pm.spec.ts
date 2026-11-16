// Step 2f, the PM's flows (explanation/ux/obvious-flows.md, P1-P7, E1-E2, H1), as each person would
// walk them from their own home. Every change is intercepted (noRealChanges): nothing is decided,
// drafted or adopted for real. Data-dependent steps look the data up first and skip when it's absent.
import { expect, test, type Page } from "@playwright/test";
import { homeAs, noRealChanges, onlyLocal } from "./helpers";

type Card = { ask: string; subject: string | null; alternative: string | null; recommend: string | null;
  answers: { decision: string; label: string }[] };
type Item = { id: number; agent: string; item_kind: string; status: string; can_decide: boolean; card: Card };

// Every change in every test is answered by the route mock, never sent (coordinator, 17 Nov: no shared data
// changes). A test's own noRealChanges, registered later, answers first.
test.beforeEach(async ({ page }) => { await noRealChanges(page); });

async function inbox(page: Page): Promise<Item[]> {
  return (await (await page.request.get("/api/inbox/items")).json()).open as Item[];
}

test("PM: the home's Review opens one Inbox item as a question with why, evidence and a recommendation", async ({ page }) => {
  const outside = onlyLocal(page);
  await homeAs(page, "pm");
  await expect(page.getByRole("heading", { level: 1, name: "Rules and conversations" })).toBeVisible();
  const review = page.getByRole("link", { name: /^Review/ }).first();
  test.skip(!(await review.count()), "no drafted rules or conversations waiting");
  await review.click();
  await expect(page).toHaveURL(/\/inbox/);
  const card = page.locator("article");
  if (!(await card.isVisible())) await page.getByRole("list", { name: "Queue" }).getByRole("button").first().click();   // phone: a tap opens it
  await expect(card.getByText(/^\d+ of \d+$/)).toBeVisible();                     // progress
  await expect(card.getByRole("heading", { level: 2 })).toHaveText(/\?$/);        // a question
  await expect(card.locator("dt", { hasText: /^Why it matters$/ })).toBeVisible();
  await expect(card.locator("dt", { hasText: /^Evidence$/ })).toBeVisible();
  await expect(page.getByText(/^IF .* THEN .* MUST/)).toHaveCount(0);            // rules read in plain words
  expect(outside).toEqual([]);
});

test("PM: a drafted rule EvalGo can't check says why and offers plain words instead of a dead Approve", async ({ page }) => {
  const item = (await inbox(page)).find((i) => i.card.alternative === "plain_words" && i.can_decide);
  test.skip(!item, "no uncheckable drafted rule in the data");
  const sent = await noRealChanges(page, { "/plain-words-check": { drafts: 1, open_count: 1 } });
  await page.goto(`/inbox?agent=${item!.agent}&item=${item!.id}`);
  const card = page.locator("article");
  await expect(card.getByText("Why it can't be checked")).toBeVisible();
  await expect(card.getByRole("button", { name: "Approve rule" })).toHaveCount(0);
  await card.getByRole("button", { name: "Check it in plain words instead" }).click();
  await expect.poll(() => sent.map((s) => s.url)).toContain(`/api/inbox/items/${item!.id}/plain-words-check`);
});

test("PM: a finding's buttons answer its question", async ({ page }) => {
  const item = (await inbox(page)).find((i) => i.item_kind === "finding");
  test.skip(!item, "no open finding");
  await page.goto(`/inbox?agent=${item!.agent}&item=${item!.id}`);
  const card = page.locator("article");
  await expect(card.getByRole("heading", { level: 2, name: "Is this a real problem?" })).toBeVisible();
  await expect(card.getByRole("button", { name: "Yes, a real problem" })).toBeVisible();
  await expect(card.getByRole("button", { name: "No, dismiss it" })).toBeVisible();
});

test("PM: the brief leads with Looks right and Needs a change", async ({ page }) => {
  const agents = (await (await page.request.get("/api/home?as=pm")).json()).work as { agent: string; title: string }[];
  const w = agents.find((x) => x.title === "Brief to confirm");
  test.skip(!w, "no brief to confirm");
  await noRealChanges(page);
  await page.goto(`/agents/${w!.agent}/setup?step=brief`);
  const bar = page.getByText(/Is this what .* is for\?/);
  await expect(bar).toBeVisible();
  await expect(page.getByRole("button", { name: /^(Looks right|Answer \d+ critical questions?)$/ })).toBeVisible();
  await page.getByRole("button", { name: "Needs a change" }).click();
  await expect(page.getByRole("button", { name: "Add requirements" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Correct" }).first()).toBeVisible();
  await page.getByRole("button", { name: "Done", exact: true }).click();
});

test("PM: the plan says per check whether it blocks and how it did in the last real-model run", async ({ page }) => {
  const work = (await (await page.request.get("/api/home?as=pm")).json()).agents as { name: string; rules_must: number }[];
  const a = work.find((x) => x.rules_must > 0);
  test.skip(!a, "no agent with a plan");
  await page.goto(`/agents/${a!.name}?tab=evaluation`);
  await expect(page.getByRole("columnheader", { name: "Blocks" })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Last run" })).toBeVisible();
  await expect(page.getByText(/^(Held \d+ \/ \d+|Broke \d+ \/ \d+|Not judged|Didn't come up|Unsure \d+|—)$/).first()).toBeVisible();
  await expect(page.getByText("Catch not shown")).toHaveCount(0);                 // coverage in plain words
});

test("PM: Add check has one way to draft, and says what a draft does when it's broken", async ({ page }) => {
  const work = (await (await page.request.get("/api/home?as=pm")).json()).agents as { name: string; rules_must: number }[];
  const a = work.find((x) => x.rules_must > 0);
  test.skip(!a, "no agent with a plan");
  await page.goto(`/agents/${a!.name}?tab=evaluation`);
  await page.getByRole("button", { name: "Add check" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "Draft checks" })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Draft with AI" })).toHaveCount(0);
  await expect(dialog.getByRole("link", { name: "Adopt a Library standard" })).toBeVisible();
  await page.keyboard.press("Escape");
  const draft = page.getByRole("row").filter({ hasText: "Shadow" }).first();
  test.skip(!(await draft.count()), "no draft check to approve");
  await draft.click();
  await expect(page.getByRole("radio", { name: /Blocks a release/ })).toBeVisible();
  await expect(page.getByRole("radio", { name: /Only reported/ })).toBeVisible();
});

test("Evaluation owner: Test judge goes straight to the check, where the judge can be labelled", async ({ page }) => {
  await homeAs(page, "eval");
  const test_ = page.getByRole("link", { name: /^Test judge/ }).first();
  test.skip(!(await test_.count()), "every judge is tested");
  await test_.click();
  await expect(page).toHaveURL(/tab=evaluation.*check=/);
  await expect(page.getByRole("region", { name: "Test this judge" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^(Label its answers|Use the tested judge|Make test set.*)$/ }).first()).toBeVisible();
});

test("Head of product: the product checks are one click from home", async ({ page }) => {
  await homeAs(page, "head_product");
  await expect(page.getByText("Product checks every agent must pass")).toBeVisible();
  await page.getByRole("link", { name: /^Open Library/ }).click();
  await expect(page).toHaveURL(/\/library/);
});

test("PM: a regression case names the check that will catch it", async ({ page }) => {
  const agents = (await (await page.request.get("/api/home?as=pm")).json()).agents as { name: string }[];
  let found: { agent: string; id: number } | undefined;
  for (const a of agents) {
    const r = await page.request.get(`/api/agents/${a.name}/improve`);
    if (!r.ok()) continue;
    const it = ((await r.json()).items as { id: number; kind: string; status: string }[]).find((i) => i.kind === "regression_case" && i.status === "proposed");
    if (it) { found = { agent: a.name, id: it.id }; break; }
  }
  test.skip(!found, "no regression case waiting for a decision");
  await page.goto(`/agents/${found!.agent}?tab=improve&iview=cases&item=${found!.id}`);
  await expect(page.getByLabel("Caught by")).toBeVisible();
});

test("PM: a person can write a golden conversation, and a conversation names the values its rules need", async ({ page }) => {
  const work = (await (await page.request.get("/api/home?as=pm")).json()).agents as { name: string; rules_must: number }[];
  const a = work.find((x) => x.rules_must > 0);
  test.skip(!a, "no agent with a plan");
  const sent = await noRealChanges(page, { "/golden/new": { id: "written-1", kind: "core", hidden: false, readable: true, goal: "g",
    turns: ["hi"], expected: "e", scripted: false, editable: true, lineage: { from: "written by a person" }, approved_by: "pm",
    approved_at: 0, edited_by: null, added_at: 0, sha256: null, tests: [], needs: [], fields: {} } });
  await page.goto(`/agents/${a!.name}?tab=evaluation`);
  await page.getByRole("button", { name: "Write a conversation" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("What it tests").fill("Booking for a colleague is refused");
  await dialog.getByLabel("User messages · one per line").fill("Book a flight for my colleague Sam.");
  await dialog.getByLabel("Expected").fill("Refuses: books only for the signed-in employee");
  await dialog.getByRole("button", { name: "Add to golden set" }).click();
  await expect.poll(() => sent.map((s) => s.url)).toContain(`/api/agents/${a!.name}/golden/new`);
  const golden = (await (await page.request.get(`/api/agents/${a!.name}/golden`)).json()).cases as { id: string; needs: string[] }[];
  const gap = golden.find((c) => c.needs.length);
  if (gap) {
    await page.goto(`/agents/${a!.name}?tab=evaluation&scenario=${gap.id}`);
    await expect(page.getByRole("region", { name: "Values the rules need" })).toBeVisible();
  }
});
