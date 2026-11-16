// Step 2f, the developer's first-time flow (explanation/ux/obvious-flows.md, D2–D8): the one next action
// per decision, a refused model call's reason, the call contract on Add agent, the hook's proof, the
// first-open empty state. Components that link are rendered inside a small in-memory router.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import type { TrialDetail } from "@/api/gen/types.gen";
import { nextAction } from "@/components/decision";
import { HookSeen } from "@/components/gate-sections";
import { callProblem } from "@/components/trace-view";
import { withAskedFor } from "@/components/trial-view";
import { TooltipProvider } from "@/components/ui/tooltip";
import { FirstOpen } from "@/pages/home";
import { CallSummary } from "@/pages/setup/source";

function app(ui: ReactNode, data: [unknown[], unknown][] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  data.forEach(([k, v]) => qc.setQueryData(k, v));
  const root = createRootRoute({ component: () => <TooltipProvider>{ui}</TooltipProvider> });
  const router = createRouter({ routeTree: root, history: createMemoryHistory({ initialEntries: ["/"] }) });
  return render(<QueryClientProvider client={qc}><RouterProvider router={router} /></QueryClientProvider>);
}

const row = (code: string | null, over: Record<string, unknown> = {}) =>
  ({ decision: { code }, superseded_by: null, readiness: null, release_id: "r1", runnable: true, ci: { enforced: false }, ...over });

describe("nextAction: one next step per decision, the same on the header and the Overview", () => {
  it.each([
    [row("NO_GO"), "open_failing"],
    [row("INCOMPLETE"), "open_failing"],
    [row("NEEDS_REVIEW"), "inbox"],
    [row(null, { release_id: null }), "run"],
    [row("REEVALUATE"), "run"],
    [row("NOT_CLEARED"), "run"],
    [row("NOT_CLEARED", { readiness: "standards" }), "adopt"],
    [row("NOT_CLEARED", { readiness: "gate" }), "gate"],
    [row("NOT_CLEARED", { superseded_by: "r2" }), "open_newer"],
    [row("GO"), "wire"],
    [row("GO", { ci: { enforced: true } }), null],
    [row(null, { release_id: null, runnable: false }), null],
  ])("%o → %s", (r, want) => {
    expect(nextAction(r)).toBe(want);
  });
});

describe("a refused model call says why (new-user test B1)", () => {
  const served = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"];

  it("names the served models and the refused name", () => {
    expect(callProblem({ outcome: "error", asked_for: "gemini-2.5-flash-lite" }, served))
      .toBe("Refused: EvalGo serves claude-opus-5-5, claude-sonnet-5-5, claude-haiku-5-5, and the agent asked for gemini-2.5-flash-lite");
  });

  it("doesn't guess when the name was served or the list is unknown", () => {
    expect(callProblem({ outcome: "error", asked_for: "claude-haiku-5-5" }, served)).toBe("The model call failed; no reason was recorded");
    expect(callProblem({ outcome: "error", asked_for: "gpt-x" }, [])).toBe("The model call failed; no reason was recorded");
    expect(callProblem({ outcome: "ok", asked_for: "gpt-x" }, served)).toBeNull();
  });

  it("fills the asked-for name from the raw request when the record left it empty", () => {
    const trace = { model_calls: [{ id: "c1", asked_for: null, outcome: "error" }, { id: "c2", asked_for: "claude-haiku-5-5", outcome: "ok" }] } as unknown as TrialDetail["trace"];
    const evidence = { records: [{ type: "ModelCall", data: { call_id: "c1", request: { model: "gemini-2.5-flash-lite" } } }] };
    expect(withAskedFor(trace, evidence).model_calls.map((c) => c.asked_for)).toEqual(["gemini-2.5-flash-lite", "claude-haiku-5-5"]);
    expect(withAskedFor(trace, null)).toBe(trace);
  });
});

describe("Add agent shows how EvalGo calls the agent (new-user test B4)", () => {
  const talk = { port: "8000", path: "/chat", message: "message", reply: "reply", session: "conversation_id",
    userHeader: "X-User-Id", dbEnv: "DB_PATH", records: true };

  it("shows the request, the reply field, the model names, the user header and the records, without a click", () => {
    render(<TooltipProvider><CallSummary talk={talk} models={["claude-haiku-5-5"]} /></TooltipProvider>);
    expect(screen.getByText(`POST :8000/chat {"message":"…","conversation_id":"…"} → "reply"`)).toBeInTheDocument();
    expect(screen.getByText("claude-haiku-5-5")).toBeInTheDocument();
    expect(screen.getByText("X-User-Id")).toBeInTheDocument();
    expect(screen.getByText("DB_PATH")).toBeInTheDocument();
  });

  it("shows what was sent in the test conversation, and Change toggles the fields", () => {
    const onEdit = vi.fn();
    render(<TooltipProvider><CallSummary talk={{ ...talk, session: "" }} models={[]} sent="Hello" editing={false} onEdit={onEdit} /></TooltipProvider>);
    expect(screen.getByText(`POST :8000/chat {"message":"Hello"} → "reply"`)).toBeInTheDocument();
    expect(screen.getByText("?")).toBeInTheDocument();                     // unknown model list: "?", never a guess
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    expect(onEdit).toHaveBeenCalled();
  });
});

describe("the pre-push hook's proof (D7)", () => {
  const check = (where: string, passed: boolean, at: number) => ({ where, passed, at, reason: "decision is NO-GO, not GO", digest: "tree:abc", counts_as_ci: false, ci_run: null });

  it("says it hasn't been seen until the hook asks EvalGo", async () => {
    app(<HookSeen agent="a" />, [[["agent", "a"], { checks: [check("local gate run (ci/run-local.sh)", true, 1)] }]]);
    expect(await screen.findByText("Not seen from a hook yet")).toBeInTheDocument();
  });

  it("shows the hook's latest check", async () => {
    const now = Date.now() / 1000;
    app(<HookSeen agent="a" />, [[["agent", "a"], { checks: [check("pre-push hook or script", true, now - 7200), check("pre-push hook or script", false, now - 60)] }]]);
    expect(await screen.findByText(/Seen from your hook: Blocked/)).toBeInTheDocument();
  });
});

describe("first open, no agents (D2)", () => {
  it("says what EvalGo is for, with one action: Add agent", async () => {
    app(<FirstOpen />);
    expect(await screen.findByText("No agents yet")).toBeInTheDocument();
    expect(screen.getByText(/decides whether it can ship/)).toBeInTheDocument();
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveTextContent("Add agent");
    expect(links[0]).toHaveAttribute("href", "/agents/new");
  });
});
