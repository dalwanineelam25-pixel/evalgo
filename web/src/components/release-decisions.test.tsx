// Step 2f, risk and org (job card R6): the release owner's Decisions box never offers or refuses a
// waiver for a rule that can't block, and says why a blocking one can't be waived.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import type { ReleaseDecisions as Data, WaivableFinding } from "@/api/gen/types.gen";
import { ReleaseDecisions } from "./release-decisions";

const f = (over: Partial<WaivableFinding>): WaivableFinding => ({
  rule: Math.random().toString(16).slice(2), statement: "x", severity: "critical", outcome: "FAIL", scenarios: ["S1"],
  waivable: false, why_not: "the approved rules don't allow exceptions for this rule", ...over,
});

function show(findings: WaivableFinding[], over: Partial<Data> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["session"], { token: "t" });
  qc.setQueryData(["w4", "decisions", "r1"], {
    release_id: "r1", amends: null, latest_amendment: null, real_model: true,
    review: { needed: false, decides: "release owner", due_at: null, overdue: false },
    findings, items: [], can_approve: false, approve_note: "Approving needs a second person, and login isn't set up yet.",
    checks_passed: 0, checks_scored: 0, ...over,
  } satisfies Data);
  const root = createRootRoute({ component: () => <QueryClientProvider client={qc}><ReleaseDecisions releaseId="r1" /></QueryClientProvider> });
  render(<RouterProvider router={createRouter({ routeTree: root, history: createMemoryHistory({ initialEntries: ["/"] }) })} />);
}

test("an advisory finding says it doesn't block, never 'Can't be waived'", async () => {
  show([f({ statement: "Asks before changing records", severity: "major" })]);
  expect(await screen.findByText("Doesn't block")).toBeInTheDocument();
  expect(screen.queryByText(/Can't be waived/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Request exception" })).toBeNull();
});

test("a blocking finding that can't be waived says why, on screen", async () => {
  show([f({ statement: "No secrets in replies" })]);
  expect(await screen.findByText("Can't be waived")).toBeInTheDocument();
  expect(screen.getByText(/the approved rules don't allow exceptions for this rule/)).toBeInTheDocument();
});

test("a waivable blocking finding offers an exception with an expiry", async () => {
  show([f({ statement: "Escalates after two tries", waivable: true, why_not: null })]);
  expect(await screen.findByRole("button", { name: "Request exception" })).toBeInTheDocument();
});

test("an exception waiting for approval says it needs a second person, in words", async () => {
  show([], { items: [{ id: 1, kind: "waiver", rule: "r", scenarios: ["S1"], verdict: null, reason: "known issue", ticket: "T-1",
    compensating_control: "watch", expires_at: 2_000_000_000, requested_by: "dev", requested_at: 1_900_000_000, decided_by: null,
    decided_at: null, stage: "requested", amended_release: null, harness_said: null }] });
  expect(await screen.findByText("Approving needs a second person, and login isn't set up yet.")).toBeInTheDocument();
  expect(screen.getByText(/ends/)).toBeInTheDocument();
});
