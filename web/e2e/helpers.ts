// Shared helpers for the end-to-end checks (W1).
import { expect, type Page, type Route } from "@playwright/test";

/** Fails the test if the app asks for anything outside this machine (decisions 005, 006). */
export function onlyLocal(page: Page): string[] {
  const outside: string[] = [];
  page.on("request", (r) => {
    const url = r.url();
    if (url.startsWith("data:") || url.startsWith("blob:")) return;
    if (!["127.0.0.1", "localhost"].includes(new URL(url).hostname)) outside.push(url);
  });
  return outside;
}

/** Answers every change (POST, PUT, DELETE) with this body, so a test never records real decisions
 * or starts real-model work. Returns the requests it answered. */
export async function noRealChanges(page: Page, answers: Record<string, unknown> = {}): Promise<{ method: string; url: string; body: unknown }[]> {
  const seen: { method: string; url: string; body: unknown }[] = [];
  await page.route("**/api/**", async (route: Route) => {
    const req = route.request();
    if (req.method() === "GET") return route.fallback();
    const path = new URL(req.url()).pathname;
    seen.push({ method: req.method(), url: path, body: req.postDataJSON?.() ?? null });
    const hit = Object.entries(answers).find(([k]) => path.endsWith(k));
    await route.fulfill({ status: hit ? 200 : 409, contentType: "application/json",
                          body: JSON.stringify(hit ? hit[1] : { detail: "Test: not sent" }) });
  });
  return seen;
}

/** Opens a person's home through a shared link (?as=), the way a colleague's link would. */
export async function homeAs(page: Page, persona: string) {
  await page.goto(`/agents?as=${persona}`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.locator("main [aria-busy=true]")).toHaveCount(0);
}

export const isPhone = (name: string) => name === "phone";
