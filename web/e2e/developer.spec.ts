// Step 2f, the developer's first-time flow (explanation/ux/obvious-flows.md, D2–D8), end to end:
// an empty app with one action, how EvalGo calls the agent before Connect, a failed test
// conversation that says so and gives the settings back, a run refused before Start, a refused
// model call with its reason, the hook's proof, and acting on an alert from the Live tab.
// States that today's database doesn't have (no agents, a failed test conversation, a blocked
// run) are served from mocked API answers; nothing is ever sent (noRealChanges).
import { expect, type Page, test } from "@playwright/test";
import { isPhone, noRealChanges, onlyLocal } from "./helpers";

const AGENT = "my-agent";
const KEYS = ["source", "read", "brief", "tracing", "conversations", "rules", "first_run", "result", "gate", "done"] as const;
const LABELS = ["Source", "Read", "Brief", "Tracing", "Conversations", "Rules", "First run", "Result", "Gate", "Done"];

function setup(over: Partial<Record<(typeof KEYS)[number], [string, string]>>) {
  const steps = KEYS.map((key, i) => {
    const [status, detail] = over[key] ?? (key === "done" ? ["waiting", ""] : ["done", "ok"]);
    return { key, n: i + 1, label: LABELS[i], status, detail, count: null, job_id: null, recorded: null, technical: null };
  });
  const current = steps.find((s) => !["done", "partial", "skipped"].includes(s.status))?.key ?? "done";
  return { agent: AGENT, title: "Books trips", steps, current, done: 7, complete: false, golden: 2 };
}

const CONTRACT = {
  agent: AGENT, source_kind: "local repository", origin: "~/Documents/Code/my-agent", title: "Books trips", port: 8000,
  health: "/health", path: "/chat", message_field: "message", reply_field: "reply", session_field: "conversation_id",
  user_header: "X-User-Id", state_db: { env: "DB_PATH", file: "app.db" },
  models: ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
  test: { ok: false, sent: ["Hello, what can you help me with?"], detail: "Your agent didn't answer the way EvalGo called it" },
};

const PREFLIGHT = {
  agent: AGENT, scenarios: ["good", "bad"], package_id: "my-agent-discovered", package_version: "0.2.0", image: null, source_ref: null,
  practice_available: true, per_trial_usd: 0.001, estimate_basis: "a default", busy: null, unsafe: [],
  budget: { known: true, cap_usd: 2, spent_usd: 1, left_usd: 1, model: "gemini-2.5-flash-lite", updated_at: null },
  blockers: [{ problem: "bad doesn't give incident_id", fix: "4 rules need it: leave this conversation out, or remove those rules",
               step: "rules", scenario: "bad", rules: [] }],
};

async function serve(page: Page, routes: Record<string, unknown>) {
  for (const [path, json] of Object.entries(routes)) {
    await page.route(`**${path}`, (r) => (r.request().method() === "GET" ? r.fulfill({ json }) : r.fallback()));
  }
}

async function myAgent(page: Page, over: Parameters<typeof setup>[0]) {
  await serve(page, {
    [`/api/agents/${AGENT}/setup`]: setup(over),
    [`/api/agents/${AGENT}/contract`]: CONTRACT,
    [`/api/agents/${AGENT}/preflight`]: PREFLIGHT,
    [`/api/understand/${AGENT}/connection`]: { agent: AGENT, kind: "local repository", coverage: null, test: null, limits: [], limitations: [], traces: [] },
  });
  await page.route(`**/api/jobs?agent=${AGENT}*`, (r) => r.fulfill({ json: [] }));
}

test("developer, first open: an empty app says what it's for, with one action", async ({ page }) => {
  const outside = onlyLocal(page);
  await page.route(/\/api\/home(\?|$)/, (r) => r.fulfill({ json: { persona: "engineer", cards: [], filter: null, work: [], agents: [], columns: [], total: 0 } }));
  await serve(page, { "/api/agents/summary": [] });
  await page.goto("/agents");
  await expect(page.getByRole("heading", { name: "No agents yet" })).toBeVisible();
  await expect(page.getByText(/decides whether it can ship/)).toBeVisible();
  const main = page.locator("main");
  await expect(main.getByRole("link", { name: "Add agent" })).toHaveCount(1);
  await main.getByRole("link", { name: "Add agent" }).click();
  await expect(page).toHaveURL(/\/agents\/new$/);
  expect(outside).toEqual([]);
});

test("developer, Add agent: how EvalGo will call the agent is on screen before Connect", async ({ page }) => {
  await page.goto("/agents/new");
  const call = page.getByRole("region", { name: "How EvalGo calls your agent" });
  await expect(call.getByText(`POST :8000/chat {"message":"…","conversation_id":"…"} → "reply"`)).toBeVisible();
  await expect(call.getByText(/claude-haiku-5-5/)).toBeVisible();          // any other model name is refused (B1)
  await expect(page.getByLabel("Message field")).toHaveCount(0);
  await call.getByRole("button", { name: "Change" }).click();
  await page.getByLabel("Message field").fill("text");
  await expect(call.getByText(/"text":"…"/)).toBeVisible();                 // the summary follows the fields
});

test("developer, connect: a failed test conversation says so, and gives the settings back to fix", async ({ page }) => {
  await noRealChanges(page);
  await myAgent(page, { source: ["partial", "Test conversation failed"], read: ["todo", "About 1 cent"] });
  await page.goto(`/agents/${AGENT}/setup?step=source`);
  const failed = page.getByRole("alert").filter({ hasText: "Test conversation failed" });
  await expect(failed).toBeVisible();
  await expect(page.getByText(/"message":"Hello, what can you help me with\?"/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Continue" })).toHaveAttribute("data-variant", "ghost");   // fixing comes first
  await failed.getByRole("link", { name: "Change how EvalGo calls it" }).click();
  await expect(page).toHaveURL(new RegExp(`/agents/new\\?from=${AGENT}`));
  await expect(page.getByLabel("Name")).toHaveValue(AGENT);
  await expect(page.getByLabel("User header")).toHaveValue("X-User-Id");    // the earlier settings are back (S2)
});

test("developer, first run: practice first, cost shown, and a run that would stop is refused before Start", async ({ page }) => {
  const sent = await noRealChanges(page);
  await myAgent(page, { first_run: ["todo", "Not run"], result: ["waiting", "Waits for a run"], gate: ["todo", "Not enforced"] });
  await page.goto(`/agents/${AGENT}/setup?step=first_run`);
  await expect(page.getByRole("button", { name: /Real model · about \$0\.01/ })).toBeVisible();   // 10 trials × 1 runnable conversation
  await page.getByRole("button", { name: "Practice run · free" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("radio", { name: "Practice run" })).toBeChecked();
  await expect(dialog.getByText("Left out: bad · doesn't give incident_id")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Start practice run" })).toBeEnabled();
  await dialog.getByRole("checkbox", { name: "Scenario bad" }).check();
  await expect(dialog.getByRole("alert").filter({ hasText: "Can't run yet" })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Start practice run" })).toBeDisabled();
  await expect(dialog.getByRole("link", { name: "Rules" })).toHaveAttribute("href", `/agents/${AGENT}/setup?step=rules`);
  expect(sent).toEqual([]);
});

// The rest reads today's data (no mocks): travel-desk-agent's run whose model calls were refused,
// itsm-agent's pre-push checks and its simulated traffic.

test("developer, result: a refused model call says which names EvalGo serves", async ({ page }) => {
  await page.goto("/agents/travel-desk-agent?tab=runs&release=20261116-095232-6c37fd&trial=book-flight-economy-within-limit-1");
  await expect(page.getByText(/Refused: EvalGo serves claude-opus-5-5, claude-sonnet-5-5, claude-haiku-5-5, and the agent asked for gemini-2\.5-flash-lite/).first()).toBeVisible();
});

test("developer, result: the agent page offers one next step, and plain errors in place of stack traces", async ({ page }, info) => {
  await page.goto("/agents/travel-desk-agent");
  const decision = page.getByRole("region", { name: "Release decision" });
  await expect(decision.getByRole("button", { name: "Open failing conversation" })).toBeVisible();
  if (!isPhone(info.project.name)) await expect(page.locator('[data-slot="button"][data-variant="default"]:visible')).toHaveCount(1);
  await page.getByRole("tab", { name: "Runs" }).click();
  await expect(page.getByText("A test conversation lacks values the rules need (booking_id, employee_id, item_id, session_id)")).toBeVisible();
  await expect(page.getByText(/ValueError|FileNotFoundError|Traceback/)).toHaveCount(0);
});

test("developer, gate: the pre-push hook's latest check is the proof it's installed", async ({ page }) => {
  await page.goto("/agents/itsm-agent?tab=gate");
  await expect(page.getByText(/Seen from your hook: (Blocked|Passed)/)).toBeVisible();
});

test("developer, live: calls, cost, latency and alerts lead, and an alert opens with its actions", async ({ page }) => {
  const sent = await noRealChanges(page);
  await page.goto("/agents/itsm-agent?tab=live");
  for (const label of ["Calls", "Cost", "Latency", "Open alerts"]) await expect(page.getByText(label, { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: /Open alerts/ })).toBeVisible();
  await page.getByRole("region", { name: "Open alerts" }).getByRole("row").nth(1).click();
  await expect(page).toHaveURL(/lview=findings.*finding=|finding=.*lview=findings/);
  await expect(page.getByRole("button", { name: "Propose fix" })).toBeVisible();
  expect(sent).toEqual([]);
});
