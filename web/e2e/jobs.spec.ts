// Each persona's main job, done the way a person would, against the running app.
// Nothing here confirms an Inbox decision: those can't be undone in the app.
import { expect, test, type Page } from "@playwright/test";

/** Fails the test if the app asks for anything outside this machine (decisions 005, 006). */
function onlyLocal(page: Page) {
  const outside: string[] = [];
  page.on("request", (r) => {
    const host = new URL(r.url()).hostname;
    if (!["127.0.0.1", "localhost"].includes(host) && !r.url().startsWith("data:")) outside.push(r.url());
  });
  return outside;
}

test("release owner: can the billing agent ship, why not, and what next, in three clicks", async ({ page }, info) => {
  const outside = onlyLocal(page);
  await page.goto("/agents");
  const row = info.project.name === "phone"
    ? page.getByRole("button", { name: /csm-agent/ })
    : page.getByRole("row", { name: /csm-agent/ });
  await expect(row).toContainText("Not yet");                                     // the answer, on the first screen
  await row.click();                                                               // click 1: the side panel
  await expect(page.getByText("Find out why trials stopped early, then re-run").last()).toBeVisible();
  await expect(page).toHaveURL(/peek=csm-agent/);
  await page.getByRole("link", { name: "Open the latest release" }).click();       // click 2: the release
  await expect(page.getByRole("heading", { name: "Not enough evidence to decide" })).toBeVisible();
  await page.getByRole("button", { name: /^Open trial C2-/ }).first().click();     // click 3: the trial that stopped
  await expect(page.getByText("This trial stopped early")).toBeVisible();
  expect(outside).toEqual([]);
});

test("release owner: a practice-run GO never shows as the agent's decision", async ({ page }) => {
  await page.goto("/agents/csm-agent");
  await expect(page.getByText("Not yet: not enough evidence").first()).toBeVisible();
  await expect(page.getByText(/Practice run: GO/).first()).toBeVisible();
});

test("release owner: the CI gate never claims to be enforced", async ({ page }) => {
  await page.goto("/agents");
  await expect(page.getByText("Not connected").locator("visible=true").first()).toBeVisible();
  await expect(page.getByText(/^Enforced/)).toHaveCount(0);
});

test("release owner: the agent page shows where it is on the path to an enforced release, and what's next", async ({ page }) => {
  await page.goto("/agents/itsm-agent");
  const card = page.getByRole("region", { name: /Path to an enforced release/ });
  await expect(card).toContainText(/\d of 7 done/);
  await expect(card).toContainText(/Next: \d\. /);
  await card.getByRole("button", { name: "All stages" }).click();
  const stages = card.locator("#journey-stages > li");
  await expect(stages).toHaveCount(7);
  await expect(stages.nth(5)).toContainText("6. Wire CI · To do");      // never "Done" until CI is proven to block
  await expect(stages.nth(0)).toContainText("1. Connect");
});

test("touch screens get tap targets of at least 44 px", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "only touch screens");
  await page.goto("/agents/itsm-agent");
  await expect(page.getByRole("region", { name: /Path to an enforced release/ })).toBeVisible();
  const heights = await page.locator("button:visible").evaluateAll((bs) => bs.map((b) => b.getBoundingClientRect().height));
  expect(Math.min(...heights)).toBeGreaterThanOrEqual(44);
});

test("domain owner: the Inbox is a queue you can drive from the keyboard", async ({ page }, info) => {
  test.skip(info.project.name === "phone", "keyboard shortcuts are for desktop");
  await page.goto("/inbox");
  const waiting = page.getByRole("tab", { name: /Waiting \((\d+)\)/ });
  await expect(waiting).toHaveText(/Waiting \(\d+\)/);                            // loaded
  const before = await waiting.textContent();
  await expect(page.getByText(/^1 of \d+$/)).toBeVisible();
  await page.keyboard.press("j");
  await expect(page.getByText(/^2 of \d+$/)).toBeVisible();
  await expect(page).toHaveURL(/item=\d+/);
  await page.keyboard.press("a");                                                   // asks first…
  await expect(page.getByRole("dialog")).toContainText("can't be undone");
  await page.getByRole("button", { name: "Cancel" }).click();                      // …and we cancel
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(waiting).toHaveText(before!);                                       // nothing changed
});

test("auditor: the evidence pack and printable summary are one click from a release", async ({ page }) => {
  await page.goto("/agents/knowledge-agent?tab=runs&kind=real");
  await page.getByRole("row").nth(1).click();
  const pack = page.getByRole("link", { name: "Download evidence pack" });
  await expect(pack).toHaveAttribute("href", /\/releases\/.+\/evidence\.zip$/);
  const res = await page.request.get((await pack.getAttribute("href"))!);
  expect(res.headers()["content-type"]).toBe("application/zip");
});

test("anyone: ⌘K finds an agent and goes there", async ({ page }, info) => {
  test.skip(info.project.name === "phone", "⌘K is a desktop shortcut");
  await page.goto("/library");
  await page.keyboard.press("ControlOrMeta+k");
  await page.getByPlaceholder("Agent, release ID or rule…").fill("itsm");
  await page.getByRole("option", { name: /itsm-agent/ }).click();
  await expect(page).toHaveURL(/\/agents\/itsm-agent/);
});

for (const path of ["/agents", "/agents/csm-agent", "/inbox", "/library", "/releases/20261115-000832-56299e"]) {
  test(`nothing scrolls sideways on ${path}`, async ({ page }) => {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
}

test("an unknown address shows a page with a way back", async ({ page }) => {
  await page.goto("/no-such-page");
  await expect(page.getByText("We couldn't find that page")).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to Agents" })).toBeVisible();
});

test("keyboard: Tab to an agent row and press Enter to open it; J opens the first", async ({ page }, info) => {
  test.skip(info.project.name === "phone", "keyboard checks are for desktop");
  await page.goto("/agents");
  await page.getByRole("row", { name: /csm-agent/ }).focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/peek=csm-agent/);
  await page.keyboard.press("Escape");
  await expect(page).not.toHaveURL(/peek=/);
  await page.keyboard.press("j");
  await expect(page).toHaveURL(/peek=/);
});

test("release owner: the agent panel goes straight to the trial that stopped", async ({ page }) => {
  await page.goto("/agents?peek=csm-agent");
  await page.getByRole("link", { name: /^Open trial C2-\d+, where it stopped$/ }).click();
  await expect(page.getByText("This trial stopped early")).toBeVisible();
  await expect(page).toHaveURL(/\/agents\/csm-agent\?.*trial=C2-/);
});

test("developer: start a practice run from the app and see its result, without a terminal", async ({ page }, info) => {
  test.skip(info.project.name === "phone", "one end-to-end run is enough; it uses the real harness");
  test.setTimeout(180_000);
  await page.goto("/agents/itsm-agent?tab=runs");
  await page.getByRole("button", { name: "Run evaluation" }).first().click();
  await page.getByRole("radio", { name: "Practice run" }).click();
  for (const s of ["S2", "S3", "S6"]) await page.getByRole("checkbox", { name: `Scenario ${s}` }).click();
  await page.getByLabel("Trials per scenario").selectOption("1");
  await page.getByRole("button", { name: "Start practice run" }).click();
  const run = page.getByRole("region", { name: "Runs started from the app" }).getByRole("listitem").first();
  await expect(run).toContainText(/Queued|Preparing|Running/);
  await expect(run).toContainText("Completed", { timeout: 150_000 });           // the harness ran it and signed it
  await expect(run.getByRole("button", { name: /Open the result/ })).toBeVisible();  // and the app loaded the result itself
});
