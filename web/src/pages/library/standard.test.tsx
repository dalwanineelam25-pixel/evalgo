// Step 2f, risk and org (job card R1): the standard drawer shows one honest path. Data is seeded
// into the query cache; nothing is fetched or sent.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import type { LibCatalogItem } from "@/api/gen/types.gen";
import { TooltipProvider } from "@/components/ui/tooltip";
import { StandardPanel } from "./standard";

const decision = { code: "GO", label: "GO", sentence: "", tone: "go", answer: "" };

function item(over: Partial<LibCatalogItem>): LibCatalogItem {
  return {
    kind: "baseline", id: "no-leaks", title: "No leaks", owner: "CISO / risk", required: true, applies_to: { all: true },
    latest: null, drafts: [{ version: "1.0.0", status: "draft" }], versions: [{ version: "1.0.0", status: "draft", published_at: null, published_by: null, changelog: "" }],
    checks: 0, scenarios: 0, used_by: [], not_on_latest: [], not_adopted: [], exceptions: 0, updated_at: 0, trusted: null, ...over,
  };
}

function show(it: LibCatalogItem, object: Record<string, unknown>, validation: unknown, signIn = false): ReactNode {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["session"], { token: "t" });
  qc.setQueryData(["w3", "catalog"], [it]);
  qc.setQueryData(["w3", "object", it.kind, it.id, object.version], { object, sha256: "x".repeat(64), validation });
  qc.setQueryData(["w3", "approvers"], { sign_in: signIn, approvers: [
    { action: "exception.approve", what: "", roles: ["CISO / risk", "Head of engineering"], second_person: true },
    { action: "standard.publish", what: "", roles: ["Evaluation owner", "CISO / risk"], second_person: true }] });
  qc.setQueryData(["agents-summary"], [{ name: "itsm-agent", title: "", decision }, { name: "tiny-support", title: "", decision }]);
  const root = createRootRoute({ component: () => (
    <QueryClientProvider client={qc}><TooltipProvider>
      <StandardPanel kind={it.kind} oid={it.id} onVersion={() => {}} />
    </TooltipProvider></QueryClientProvider>) });
  const router = createRouter({ routeTree: root, history: createMemoryHistory({ initialEntries: ["/"] }) });
  return <RouterProvider router={router} />;
}

const draft = (rules: unknown[] = [], extra = {}) => ({ kind: "baseline", id: "no-leaks", version: "1.0.0", status: "draft", title: "No leaks",
  required: true, applies_to: { all: true }, rules, ...extra });
const val = (over = {}) => ({ all_checkable: true, changes: [], previous: null, checks: [], affected: [], ...over });

test("an empty draft says to add a check before it can be published", async () => {
  render(show(item({}), draft(), val()));
  expect(await screen.findByText("Requires")).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "A check, in your words" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Request publish/ })).toBeDisabled();
  expect(screen.getByText("Add a check first")).toBeInTheDocument();     // the reason is on screen, not in a hidden tooltip
});

test("a check code can't run blocks publishing, and says so", async () => {
  const rule = { id: "no-leaks.x", statement: "Never leak", severity: "critical" };
  render(show(item({}), draft([rule]), val({ all_checkable: false, checks: [{ id: rule.id, statement: rule.statement, ok: false, machine: "can't be checked yet: x" }] })));
  expect(await screen.findByText("Can't be checked yet")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Request publish/ })).toBeDisabled();
  expect(screen.getByText("A check can't be checked yet")).toBeInTheDocument();
});

test("who approves exceptions is the enforced roles, always a second person, and says when sign-in is off", async () => {
  render(show(item({}), draft(), val()));
  expect(await screen.findByText("CISO / risk or Head of engineering")).toBeInTheDocument();
  expect(screen.getByText("Second person")).toBeInTheDocument();
  expect(screen.getByText("Sign-in off")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "People and access" })).toHaveAttribute("href", "/settings?section=people");
});

test("before publishing, each agent shows what a required standard does to it", async () => {
  const v = val({ affected: [{ agent: "itsm-agent", why: "applies to every agent", adopted: null, params_missing: [], scores: { r: { FAIL: 2, PASS: 3 } } },
                             { agent: "tiny-support", why: "applies to every agent", adopted: null, params_missing: ["action_tables"], scores: {} }] });
  render(show(item({}), draft([{ id: "r", statement: "s", severity: "critical" }]), v));
  expect(await screen.findByText("Effect on agents")).toBeInTheDocument();
  expect(screen.getByText("2 fail")).toBeInTheDocument();
  expect(screen.getByText("Needs action tables")).toBeInTheDocument();
  expect(screen.getAllByText("Must adopt")).toHaveLength(2);
});

test("waiting for review names who can publish it and links to the Inbox", async () => {
  const it = item({ drafts: [{ version: "1.0.0", status: "in_review" }], versions: [{ version: "1.0.0", status: "in_review", published_at: null, published_by: null, changelog: "" }] });
  render(show(it, draft([{ id: "r", statement: "s", severity: "critical" }], { status: "in_review" }), val()));
  expect(await screen.findByText("Waiting for a second person")).toBeInTheDocument();
  expect(screen.getByText("Evaluation owner · CISO / risk")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Inbox" })).toHaveAttribute("href", "/inbox");
  expect(screen.queryByRole("textbox", { name: "A check, in your words" })).toBeNull();      // no edits while in review
});

test("after publishing, an agent that hasn't adopted a required standard shows the gate refuses its GO", async () => {
  const it = item({ latest: "1.0.0", drafts: [], versions: [{ version: "1.0.0", status: "published", published_at: 1, published_by: "x", changelog: "" }],
                    used_by: [{ agent: "itsm-agent", version: "1.0.0" }], not_adopted: ["tiny-support"] });
  render(show(it, draft([{ id: "r", statement: "s", severity: "critical", non_waivable: true }], { status: "published" }), null));
  expect(await screen.findByText("Not adopted · gate refuses its GO")).toBeInTheDocument();
  expect(screen.getByText("Adopted v1.0.0")).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Review impact" })).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Edit as a new version" })).toBeInTheDocument();
  expect(screen.getByText("Can't be waived")).toBeInTheDocument();
});
