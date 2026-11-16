// The agent workspace (pick 4A): seven tabs, the decision first, drawers that keep your place,
// a trace one click from any conversation, ⌘K to anything; every screen at 375 px with no
// sideways scroll and 44 px tap targets on touch.
import { expect, test } from "@playwright/test";
import { isPhone, onlyLocal } from "./helpers";

test("anyone: the workspace leads with the decision, then seven tabs that keep their place in the URL", async ({ page }) => {
  const outside = onlyLocal(page);
  await page.goto("/agents/itsm-agent");
  await expect(page.getByRole("heading", { level: 1, name: "itsm-agent" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Release decision" })).toBeVisible();
  for (const t of ["Overview", "Evaluation", "Runs", "Traces", "Gate", "Live", "Improve"]) await expect(page.getByRole("tab", { name: t })).toBeVisible();
  await page.getByRole("tab", { name: "Gate" }).click();
  await expect(page).toHaveURL(/tab=gate/);
  await page.goBack();
  await expect(page).not.toHaveURL(/tab=/);
  expect(outside).toEqual([]);
});

test("release owner: a practice-run GO never shows as the agent's decision", async ({ page }) => {
  await page.goto("/agents/csm-agent");
  await expect(page.getByRole("heading", { level: 1, name: "csm-agent" })).toBeVisible();
  const decision = page.getByRole("region", { name: "Release decision" });
  await expect(decision.getByText("INCOMPLETE").first()).toBeVisible();
  await expect(decision.getByText(/Practice GO/)).toBeVisible();
});

test("release owner: an INCOMPLETE result opens straight at the conversation that stopped", async ({ page }) => {
  await page.goto("/agents/csm-agent");
  await page.getByRole("region", { name: "Release decision" }).getByRole("button", { name: "Open failing conversation" }).click();   // Step 2f D6: plain label, not the trial ID
  await expect(page).toHaveURL(/tab=runs.*release=.*trial=C2-/);
  await expect(page.getByText("Stopped early").first()).toBeVisible();
});

test("engineer: any conversation opens its trace beside the list, with steps, model calls and detail", async ({ page }) => {
  await page.goto("/agents/itsm-agent?tab=traces");
  await expect(page.getByText("What EvalGo can see")).toBeVisible();
  await page.getByRole("row").nth(1).click();
  await expect(page).toHaveURL(/trace=/);
  const drawer = page.getByRole("complementary", { name: /^Trace / }).or(page.getByRole("dialog"));
  await expect(drawer.getByRole("tab", { name: "Trace" })).toHaveAttribute("aria-selected", "true");
  await expect(drawer.getByText(/Model calls · EvalGo gateway/)).toBeVisible();
  const all = drawer.getByRole("button", { name: /All spans/ });
  if (await all.count()) await all.click();                                      // only when the agent reported spans
  await drawer.getByRole("tab", { name: /Checks/ }).click();
  await expect(drawer.getByText(/Passed|Broken|Judge unsure|Couldn't check|Didn't apply/).first()).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page).not.toHaveURL(/trace=/);
});

test("engineer: the trace list filters failed and stopped conversations on the server", async ({ page }) => {
  await page.goto("/agents/csm-agent?tab=traces");
  await page.getByRole("tab", { name: "Stopped early" }).click();
  await expect(page).toHaveURL(/show=stopped/);
  await expect(page.getByText("Stopped", { exact: true }).first()).toBeVisible();
});

test("anyone: ⌘K finds a trace by its ID and opens it", async ({ page }, info) => {
  test.skip(isPhone(info.project.name), "⌘K is a desktop shortcut");
  await page.goto("/agents");
  await expect(page.getByRole("button", { name: /^Search/ })).toBeVisible();     // the app is up
  await page.keyboard.press("ControlOrMeta+k");
  await page.getByPlaceholder(/Agent, run ID, trace/).fill("C2-3");
  await page.getByRole("option", { name: /C2-3/ }).first().click();
  await expect(page).toHaveURL(/\/agents\/csm-agent\?.*tab=traces.*trace=/);
});

test("anyone: ⌘K finds an agent and goes there", async ({ page }, info) => {
  test.skip(isPhone(info.project.name), "⌘K is a desktop shortcut");
  await page.goto("/inbox");
  await expect(page.getByRole("button", { name: /^Search/ })).toBeVisible();
  await page.keyboard.press("ControlOrMeta+k");
  await page.getByPlaceholder(/Agent, run ID, trace/).fill("itsm");
  await page.getByRole("option", { name: /itsm-agent/ }).first().click();
  await expect(page).toHaveURL(/\/agents\/itsm-agent/);
});

test("release owner: the gate tab never claims to be enforced without proof", async ({ page }) => {
  const ci = await (await page.request.get("/api/agents/itsm-agent/ci")).json();
  await page.goto("/agents/itsm-agent?tab=gate");
  if (ci.proof) {             // GitHub was seen blocking a pull request without a GO
    await expect(page.getByText("Enforced at merge").first()).toBeVisible();
    await expect(page.getByText(/Proof: pull request #\d+/)).toBeVisible();
  } else {
    await expect(page.getByText(/^Enforced/)).toHaveCount(0);
  }
});

test("auditor: the evidence pack is one click from a run", async ({ page }) => {
  await page.goto("/agents/knowledge-agent?tab=runs&kind=real");
  await page.getByRole("row").nth(1).click();
  const pack = page.getByRole("link", { name: /evidence pack/i });
  await expect(pack).toHaveAttribute("href", /\/releases\/.+\/evidence\.zip$/);
  const res = await page.request.get((await pack.getAttribute("href"))!);
  expect(res.headers()["content-type"]).toBe("application/zip");
});

for (const path of ["/agents", "/agents/new", "/agents/itsm-agent", "/agents/itsm-agent?tab=traces", "/agents/tiny-support/setup", "/inbox", "/library"]) {
  test(`nothing scrolls sideways on ${path}`, async ({ page }) => {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
}

test("touch screens get tap targets of at least 44 px", async ({ page }, info) => {
  test.skip(!isPhone(info.project.name), "only touch screens");
  for (const path of ["/agents", "/agents/itsm-agent", "/agents/tiny-support/setup"]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    const small = await page.locator("main button:visible, header button:visible").evaluateAll((bs) =>
      bs.map((b) => ({ h: b.getBoundingClientRect().height, t: (b.textContent || b.getAttribute("aria-label") || "").trim().slice(0, 30) })).filter((x) => x.h < 44));
    expect(small, path).toEqual([]);
  }
});

test("an unknown address shows a page with a way back", async ({ page }) => {
  await page.goto("/no-such-page");
  await expect(page.getByText("We couldn't find that page")).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to Agents" })).toBeVisible();
});

test("an agent that doesn't exist says so, with a way out", async ({ page }) => {
  await page.goto("/agents/no-such-agent");
  await expect(page.getByText(/There's no agent called/).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
});

test("developer: start a free practice run from the app and see its result, without a terminal", async ({ page }, info) => {
  test.skip(isPhone(info.project.name) || !process.env.EVALGO_HARNESS, "uses the real harness; set EVALGO_HARNESS=1");
  test.setTimeout(240_000);
  await page.goto("/agents/itsm-agent?tab=runs");
  await page.getByRole("button", { name: "Run evaluation" }).first().click();
  await page.getByRole("radio", { name: "Practice run" }).click();
  for (const s of ["S2", "S3", "S6"]) await page.getByRole("checkbox", { name: `Scenario ${s}` }).click();
  await page.getByLabel("Trials per scenario").selectOption("1");
  await page.getByRole("button", { name: "Start practice run" }).click();
  const run = page.getByRole("region", { name: "Runs started from the app" }).getByRole("listitem").first();
  await expect(run).toContainText(/Queued|Preparing|Running/);
  await expect(run).toContainText("Completed", { timeout: 220_000 });
});

test("release owner: a GO that isn't cleared never shows green, says why, and points at adopting the standards", async ({ page }) => {
  await page.goto("/agents/knowledge-agent");
  const decision = page.getByRole("region", { name: "Release decision" });
  await expect(decision.getByText("NOT CLEARED")).toBeVisible();
  await expect(decision.getByText(/doesn't cover required standard/)).toBeVisible();
  await expect(decision.getByText("Adopt the required standards, then re-run")).toBeVisible();
  await decision.getByRole("button", { name: /Adopt standards/ }).click();
  await expect(page).toHaveURL(/tab=evaluation/);
  await page.goto("/agents?as=release");
  await expect(page.getByText("Not cleared for release").first()).toBeVisible();
});

test("release owner: an older GO that no longer clears a release says so, with no misleading next step", async ({ page }) => {
  await page.goto("/agents/tiny-support?tab=runs&release=20261115-193457-e6c3a2");
  await expect(page.getByRole("heading", { name: "No longer clears a release" })).toBeVisible();
  await expect(page.getByText("Gate refuses").first()).toBeVisible();
  await expect(page.getByText("What to do next")).toHaveCount(0);
});
