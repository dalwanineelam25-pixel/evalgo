// Each of the seven people in PRODUCT_LENS opens EvalGo and does the job they came for, from
// their own home (UX pick 1A). The role-play test: where am I, what I came for at a glance,
// the next action one click away, nothing shown as enforced that isn't.
import { expect, test } from "@playwright/test";
import { homeAs, isPhone, onlyLocal } from "./helpers";

const HOMES = [
  ["engineer", "Your agents", ["Setting up", "Blocked", "Not cleared", "Limited coverage"]],
  ["pm", "Rules and conversations", ["Rules to review", "Conversations to review", "Briefs to confirm", "Blocking rules in use"]],
  ["eval", "Judges and golden sets", ["LLM judges", "Not calibrated", "Releases to review", "Golden conversations"]],
  ["release", "Release decisions", ["GO", "Blocked", "Needs review", "Not cleared"]],
  ["head_product", "Product bar", ["Meet the bar", "Required standards missing", "Without blocking rules", "Briefs to confirm"]],
  ["head_eng", "All agents", ["GO", "Gate enforced", "Limited coverage", "Real-model spend"]],
  ["ciso", "Risk and proof", ["Gate enforced", "Signed results", "Critical findings", "GO expiring in 3 days"]],
] as const;

for (const [persona, title, cards] of HOMES) {
  test(`${persona}: their own home leads with what they came for`, async ({ page }) => {
    const outside = onlyLocal(page);
    await homeAs(page, persona);
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
    for (const c of cards) await expect(page.getByText(c, { exact: true }).first()).toBeVisible();
    await expect(page.getByText(/^Enforced/)).toHaveCount(0);                          // nothing claims enforcement
    await expect(page.getByText(/Click |Paste this|EvalGo will /)).toHaveCount(0);      // no how-to sentences
    expect(outside).toEqual([]);
  });
}

test("anyone: View as switches homes, and a shared link keeps the view", async ({ page }, info) => {
  await homeAs(page, "engineer");
  if (isPhone(info.project.name)) await page.getByRole("button", { name: "Show or hide the sidebar" }).click();
  await page.getByRole("button", { name: /^View as:/ }).click();
  await page.getByRole("menuitem", { name: /CISO/ }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Risk and proof" })).toBeVisible();
  await page.reload();                                                                    // remembered in this browser
  await expect(page.getByRole("heading", { level: 1, name: "Risk and proof" })).toBeVisible();
  await page.goto("/agents?as=pm");                                                       // a colleague's link
  await expect(page.getByRole("heading", { level: 1, name: "Rules and conversations" })).toBeVisible();
});

test("release owner: a number filters the list, and a row shows the decision and its next step beside it", async ({ page }) => {
  await homeAs(page, "release");
  await page.getByRole("button", { name: /Not cleared/ }).click();
  await expect(page).toHaveURL(/filter=notcleared/);
  const main = page.getByRole("main");
  await main.getByRole("row", { name: /csm-agent/ }).or(main.getByRole("button", { name: /csm-agent/ })).locator("visible=true").first().click();
  await expect(page).toHaveURL(/peek=csm-agent/);
  const panel = page.getByRole("complementary", { name: "csm-agent" }).or(page.getByRole("dialog"));
  await expect(panel.getByText("INCOMPLETE").first()).toBeVisible();
  await expect(panel.getByText("Fix why conversations stopped, then re-run")).toBeVisible();
  await panel.getByRole("link", { name: "Open csm-agent" }).click();
  await expect(page).toHaveURL(/\/agents\/csm-agent$/);
});

test("release owner: “Needs you” opens the result that blocks, in one click", async ({ page }) => {
  await homeAs(page, "release");
  const item = page.getByRole("listitem").filter({ hasText: "csm-agent" }).filter({ hasText: "INCOMPLETE" });
  await item.getByRole("link", { name: /Open result/ }).click();
  await expect(page).toHaveURL(/\/agents\/csm-agent\?.*tab=runs.*release=/);
  await expect(page.getByText(/Run \d{8}-\d{6}-/).first()).toBeVisible();
});

test("engineer: “Needs you” lists only the engineer's own setup steps, and continues the setup", async ({ page }) => {
  await homeAs(page, "engineer");
  const work = page.getByRole("region", { name: /Needs you/ }).or(page.locator("section", { has: page.getByRole("heading", { name: /Needs you/ }) }));
  await expect(work.getByText(/Setup: Brief/)).toHaveCount(0);                          // the brief is the PM's
  const cont = work.getByRole("link", { name: /Continue/ }).first();
  if (await cont.count()) {
    await cont.click();
    await expect(page).toHaveURL(/\/setup\?step=(source|read|tracing|first_run)/);
  }
});

test("PM: drafted rules and briefs to confirm are one click from home", async ({ page }) => {
  await homeAs(page, "pm");
  const brief = page.getByRole("link", { name: /Open brief/ }).first();
  if (await brief.count()) {
    await brief.click();
    await expect(page).toHaveURL(/\/setup\?step=brief/);
    await expect(page.getByRole("button", { name: "Looks right" })).toBeVisible();
  }
});

test("head of engineering and CISO: the gate count only counts a proven gate", async ({ page }) => {
  for (const p of ["head_eng", "ciso"]) {
    await homeAs(page, p);
    const gate = page.getByRole("button", { name: /Gate enforced/ });
    await expect(gate).toContainText(/0 \/ \d+/);
    await gate.click();
    await expect(page).toHaveURL(/filter=unenforced/);
  }
});

test("keyboard: Tab to an agent row, Enter peeks it, Esc closes it", async ({ page }, info) => {
  test.skip(isPhone(info.project.name), "keyboard checks are for desktop");
  await homeAs(page, "release");
  await page.getByRole("row", { name: /csm-agent/ }).focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/peek=csm-agent/);
  await page.keyboard.press("Escape");
  await expect(page).not.toHaveURL(/peek=/);
});
