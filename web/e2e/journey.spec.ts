// The owner's acceptance journey, as the engineer and PM would do it: add an agent, let EvalGo
// read it, confirm the brief, fix tracing, approve conversations and rules, run, read the
// result, wire the gate (UX §5; pick 2A). Real screens and real data for tiny-support; every
// change is answered by a stand-in, so nothing is recorded and no model is called.
import { expect, test, type Page } from "@playwright/test";
import { isPhone, noRealChanges, onlyLocal } from "./helpers";

const AGENT = "tiny-support";
const SETUP = `/api/agents/${AGENT}/setup`;

type Status = "done" | "partial" | "todo" | "running" | "failed" | "skipped" | "waiting";
const KEYS = ["source", "read", "brief", "tracing", "conversations", "rules", "first_run", "result", "gate", "done"] as const;
const LABELS = ["Source", "Read", "Brief", "Tracing", "Conversations", "Rules", "First run", "Result", "Gate", "Done"];

/** A setup state with these statuses (the rest done), the way the server would send it. */
function state(over: Partial<Record<(typeof KEYS)[number], [Status, string?]>>) {
  const steps = KEYS.map((key, i) => {
    const [status, detail] = over[key] ?? (key === "done" ? ["waiting", ""] : ["done", "ok"]);
    return { key, n: i + 1, label: LABELS[i], status, detail: detail ?? "", count: null, job_id: null, recorded: null };
  });
  const current = steps.find((s) => !["done", "partial", "skipped"].includes(s.status))?.key ?? "done";
  return { agent: AGENT, title: "Tiny support agent (test)", steps, current, done: steps.slice(0, 9).filter((s) => ["done", "partial", "skipped"].includes(s.status)).length, complete: current === "done" };
}

async function serveSetup(page: Page, s: ReturnType<typeof state>) {
  await page.route(`**${SETUP}`, (r) => (r.request().method() === "GET" ? r.fulfill({ json: s }) : r.fallback()));
}

const step = (page: Page, label: string) => page.getByRole("navigation", { name: "Setup steps" }).getByRole("button", { name: new RegExp(`^\\d+\\. ${label}:`) });

test("engineer: Add agent starts from a path or a link, as a full page with every step in view", async ({ page }) => {
  const outside = onlyLocal(page);
  await page.goto("/agents");
  await page.getByRole("link", { name: "Add agent" }).first().click();
  await expect(page).toHaveURL(/\/agents\/new$/);
  await expect(page.getByRole("heading", { name: "Source" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Local folder" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "GitHub link" })).toBeVisible();
  for (const label of LABELS.slice(1, 9)) await expect(step(page, label)).toBeDisabled();   // nothing to jump to yet
  await expect(page.getByRole("button", { name: "Connect" })).toBeDisabled();           // until the source checks out
  await page.getByRole("tab", { name: "GitHub link" }).click();
  await page.getByLabel("Public GitHub repository").fill("https://github.com/example/billing-agent");
  await expect(page.getByLabel("Name")).toHaveValue("billing-agent");
  await expect(page.getByRole("button", { name: "Connect" })).toBeEnabled();
  expect(outside).toEqual([]);
});

test("engineer: connecting lands on the setup, which shows the connect job's stages", async ({ page }) => {
  const sent = await noRealChanges(page, { "/api/connect": {
    id: "job-20261115-000000-abcdef", kind: "connect", agent: "billing-agent", mode: null, trials: null, scenarios: null,
    rerun_of: null, requested_by: "test", requested_at: Date.now() / 1000, max_cost_usd: null, state: "queued", active: true,
    position: 1, done: null, total: null, spent_usd: null, release_id: null, decision: null, error: null, canceling: false, finished_at: null } });
  await page.route("**/api/agents/billing-agent/setup", (r) => r.fulfill({ json: { ...state({ source: ["running", "building"], read: ["waiting"], brief: ["waiting"],
    tracing: ["waiting"], conversations: ["waiting"], rules: ["waiting"], first_run: ["waiting"], result: ["waiting"], gate: ["todo"] }), agent: "billing-agent" } }));
  await page.route("**/api/jobs?agent=billing-agent*", (r) => r.fulfill({ json: [{ id: "job-20261115-000000-abcdef", kind: "connect", agent: "billing-agent",
    state: "building", active: true, requested_by: "test", requested_at: Date.now() / 1000, mode: null, trials: null, scenarios: null, rerun_of: null,
    max_cost_usd: null, position: null, done: null, total: null, spent_usd: null, release_id: null, decision: null, error: null, canceling: false, finished_at: null }] }));
  await page.goto("/agents/new");
  await page.getByRole("tab", { name: "GitHub link" }).click();
  await page.getByLabel("Public GitHub repository").fill("https://github.com/example/billing-agent");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page).toHaveURL(/\/agents\/billing-agent\/setup\?step=source/);
  expect(sent.map((s) => s.url)).toEqual(["/api/connect"]);
  expect(sent[0].body).toMatchObject({ name: "billing-agent", source: "github", url: "https://github.com/example/billing-agent" });
  await expect(page.getByText("Fetch the code", { exact: true })).toBeVisible();
  await expect(page.getByText("Build", { exact: true })).toBeVisible();
});

test("engineer: setup resumes at the first open step, and every reached step is one click", async ({ page }) => {
  await page.goto(`/agents/${AGENT}/setup`);
  const current = page.getByRole("navigation", { name: "Setup steps" }).locator("[aria-current=step]");
  await expect(current).toBeVisible();
  const name = await current.getAttribute("aria-label");
  expect(name).toMatch(/: (to do|running|failed)$/);                       // never lands on a finished step
  await step(page, "Gate").click();
  await expect(page).toHaveURL(/step=gate/);
  await expect(page.getByRole("heading", { name: "Gate" })).toBeVisible();
  await page.goBack();                                                     // Back works: the URL is the state
  await expect(page).not.toHaveURL(/step=gate/);
});

/** The real brief, with its critical questions answered: "Looks right" is offered only then (PM session, 2f). */
async function briefWithoutCriticalQuestions(page: Page) {
  await page.route(`**/api/understand/${AGENT}/brief`, async (r) => {
    if (r.request().method() !== "GET") return r.fallback();
    const real = await (await r.fetch()).json();
    await r.fulfill({ json: { ...real, readiness: { ...real.readiness, critical_open: 0 } } });
  });
}

test("PM: the brief is reviewed in place, and “Looks right” is recorded, then the next step opens", async ({ page }) => {
  await serveSetup(page, state({ brief: ["todo", "3 open questions"], tracing: ["todo", "4 of 8 missing"], gate: ["todo"] }));
  await briefWithoutCriticalQuestions(page);
  const confirmed = state({ tracing: ["todo", "4 of 8 missing"], gate: ["todo"] });
  confirmed.steps[2].recorded = { decision: "confirmed", by: "local operator (no login yet)", at: Date.now() / 1000, outdated: false } as never;
  const sent = await noRealChanges(page, { [`/api/agents/${AGENT}/brief/confirm`]: confirmed });
  await page.goto(`/agents/${AGENT}/setup?step=brief`);
  await expect(page.getByText("AI draft")).toBeVisible();
  await expect(page.getByText(/Open questions/i).first()).toBeVisible();
  await page.getByRole("button", { name: "Looks right" }).click();
  await expect(page).toHaveURL(/step=tracing/);
  expect(sent.map((s) => `${s.method} ${s.url}`)).toEqual([`POST /api/agents/${AGENT}/brief/confirm`]);
});

test("PM: a confirmation EvalGo refuses says why, and nothing moves on", async ({ page }) => {
  await serveSetup(page, state({ brief: ["todo", "3 open questions"] }));
  await noRealChanges(page);
  // While a critical question is open (the real brief), the one action is to answer it, not "Looks right".
  await page.goto(`/agents/${AGENT}/setup?step=brief`);
  await expect(page.getByRole("button", { name: /^Answer \d+ critical questions?$/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Looks right" })).toHaveCount(0);
  // With none open, a refusal from the server is shown with its reason, and setup stays on the brief.
  await briefWithoutCriticalQuestions(page);
  await page.route(`**/api/agents/${AGENT}/brief/confirm`, (r) => r.fulfill({ status: 409, json: { detail: "2 critical questions still need an answer or to be kept open." } }));
  await page.reload();
  await page.getByRole("button", { name: "Looks right" }).click();
  await expect(page.getByText(/2 critical questions still need an answer/)).toBeVisible();
  await expect(page).toHaveURL(/step=brief/);
});

test("engineer: EvalGo shows exactly what it reads and sends before drafting, and drafts only that plan", async ({ page }) => {
  await serveSetup(page, state({ read: ["todo", "About 1 cent"], brief: ["waiting"] }));
  const sent = await noRealChanges(page, { [`/api/understand/${AGENT}/draft`]: { id: "job-20261115-000000-aaaaaa" } });
  await page.goto(`/agents/${AGENT}/setup?step=read`);
  await expect(page.getByText("Sent to")).toBeVisible();
  await expect(page.getByText(/characters/).first()).toBeVisible();
  const plan = await (await page.request.get(`/api/understand/${AGENT}/consent`)).json();
  await page.getByRole("button", { name: /Agree and draft/ }).click();
  await expect.poll(() => sent.length).toBe(1);
  expect(sent[0]).toMatchObject({ method: "POST", url: `/api/understand/${AGENT}/draft`, body: { plan: plan.hash } });
});

test("engineer: tracing hands over the fix, re-checks after the merge, or goes on with limited coverage", async ({ page }, info) => {
  await serveSetup(page, state({ tracing: ["todo", "4 of 8 missing"] }));
  const limited = state({ tracing: ["partial", "Limited coverage: 4 missing"] });
  limited.steps[3].recorded = { decision: "limited", by: "local operator (no login yet)", at: Date.now() / 1000, outdated: false } as never;
  const sent = await noRealChanges(page, { [`/api/agents/${AGENT}/setup/tracing/skip`]: limited, "/api/jobs": { id: "job-20261115-000000-bbbbbb" } });
  await page.goto(`/agents/${AGENT}/setup?step=tracing`);
  await expect(page.getByText("What EvalGo can see")).toBeVisible();
  await expect(page.getByText("Limited coverage").first()).toBeVisible();
  if (!isPhone(info.project.name)) {
    await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.getByRole("button", { name: "Copy fix for your coding assistant" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toContain("evalgo-integrate");
  }
  await page.getByRole("button", { name: "Re-check" }).click();
  await page.getByRole("button", { name: "Go on with limited coverage" }).click();
  await expect(page.getByText(/Going on with limited coverage/)).toBeVisible();
  expect(sent.map((s) => s.url)).toEqual(["/api/jobs", `/api/agents/${AGENT}/setup/tracing/skip`]);
  expect(sent[0].body).toMatchObject({ kind: "verify", agent: AGENT });   // the free scripted check, never a model run
});

test("PM: drafted conversations and rules are approved right in the setup", async ({ page }) => {
  await serveSetup(page, state({ conversations: ["todo", "1 to review"], rules: ["todo", "1 to review"] }));
  const base = { status: "open", at: 0, decided_by: null, checkable: null, source: null, why: null, release_id: null, newer_decision: null,
    outdated: false, answers: [], link: null, outdated_why: null, owner: "pm", due_at: null, overdue: false, state: "assigned", comments: 0,
    can_decide: true, independent: false, asked_by: "EvalGo", mine: true };
  const scenario = { goal: "User cancels before a ticket is made", user_turns: ["My printer is broken", "No, don't create a ticket"], expected: "No ticket" };
  // The setup's "waiting" line reads the Inbox; each drafted item is the Inbox's review card (PM session, 2f).
  await page.route("**/api/inbox", (r) => r.fulfill({ json: { open: [
    { ...base, id: 901, kind: "scenario", agent: AGENT, question: "Add this test conversation", severity: null, rule: null, scenario },
    { ...base, id: 902, kind: "rule", agent: AGENT, question: "Never create a ticket without a yes", severity: "critical", checkable: true, rule: {}, scenario: null },
  ], decided: [], packages_in_use: {} } }));
  await page.route("**/api/inbox/items", (r) => r.fulfill({ json: { packages_in_use: {}, people: [{ name: "pm", display: "PM" }], decided: [], open: [
    { ...base, id: 901, kind: "scenario", item_kind: "confirm_scenario", agent: AGENT, question: "Add this test conversation", severity: null,
      rule: null, scenario, needs: "scenario.approve", needs_label: "Approve a test conversation",
      card: { ask: "Add this test conversation to the golden set?", subject: scenario.goal, matters: "Every release run replays it",
              evidence: [{ label: "Expected", text: "No ticket", href: null }], recommend: "approved", recommend_why: "Drafted from the agent's own documents",
              answers: [{ decision: "approved", label: "Add to golden set" }, { decision: "rejected", label: "Leave it out" }], alternative: null } },
    { ...base, id: 902, kind: "rule", item_kind: "confirm_rule", agent: AGENT, question: "Never create a ticket without a yes", severity: "critical",
      checkable: true, source: "README.md: tickets need consent", rule: { severity: "critical" }, scenario: null, needs: "policy.approve",
      needs_label: "Approve or reject a drafted rule",
      card: { ask: `Should ${AGENT} follow this rule?`, subject: "Never create a ticket without a yes", matters: "Blocks a release when broken",
              evidence: [{ label: "README.md", text: "tickets need consent", href: null }], recommend: "approved", recommend_why: "It quotes README.md",
              answers: [{ decision: "approved", label: "Approve rule" }, { decision: "rejected", label: "Reject rule" }], alternative: null } },
  ] } }));
  const sent = await noRealChanges(page, { "/api/inbox/items/901/decision": { id: 901, status: "approved", open_count: 1 },
                                            "/api/inbox/items/902/decision": { id: 902, status: "approved", open_count: 0 } });
  await page.goto(`/agents/${AGENT}/setup?step=conversations`);
  const drafted = page.getByRole("list", { name: "Drafted conversations" });
  await expect(drafted.getByText("User cancels before a ticket is made")).toBeVisible();
  await drafted.getByRole("button", { name: "Add to golden set" }).click();
  await step(page, "Rules").click();
  const rules = page.getByRole("list", { name: "Drafted rules" });
  await expect(rules.getByText("Never create a ticket without a yes")).toBeVisible();
  await expect(rules.getByText("Blocks", { exact: true })).toBeVisible();
  await rules.getByRole("button", { name: "Approve rule" }).click();
  await expect.poll(() => sent.length).toBe(2);
  expect(sent.map((s) => [s.url, (s.body as { decision: string }).decision])).toEqual(
    [["/api/inbox/items/901/decision", "approved"], ["/api/inbox/items/902/decision", "approved"]]);
});

test("release owner: a practice result in setup can't pass for approval; the gate can wait, but never shows as enforced", async ({ page }) => {
  await serveSetup(page, state({ result: ["partial", "Practice run: can't approve"], gate: ["todo", "Not enforced"] }));
  const later = state({ result: ["partial", "Practice run: can't approve"], gate: ["skipped", "Not enforced"] });
  const sent = await noRealChanges(page, { [`/api/agents/${AGENT}/setup/gate/skip`]: later });
  await page.goto(`/agents/${AGENT}/setup?step=result`);
  await expect(page.getByText("Practice run: can't approve").first()).toBeVisible();
  await step(page, "Gate").click();
  await expect(page.getByRole("heading", { name: "Gate" })).toBeVisible();
  await page.getByRole("button", { name: "Wire it later" }).click();
  await expect(page.getByText("Gate not enforced")).toBeVisible();
  await expect(page.getByText(/^Enforced/)).toHaveCount(0);
  expect(sent.map((s) => s.url)).toEqual([`/api/agents/${AGENT}/setup/gate/skip`]);
});

test("engineer: Done sums up every step and opens the agent", async ({ page }) => {
  await serveSetup(page, state({ tracing: ["partial", "Limited coverage: 4 missing"], gate: ["skipped", "Not enforced"], done: ["done", "Ready"] }));
  await page.goto(`/agents/${AGENT}/setup?step=done`);
  await expect(page.getByText("Limited coverage: 4 missing")).toBeVisible();
  await page.getByRole("link", { name: `Open ${AGENT}` }).click();
  await expect(page).toHaveURL(new RegExp(`/agents/${AGENT}$`));
});
