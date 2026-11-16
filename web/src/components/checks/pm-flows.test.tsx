// Step 2f, the PM's flows: a drafted rule EvalGo can't check says why and offers plain words (B3);
// a check's last run reads in business terms (P6); "Needs a change" lets any claim be corrected (P2).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import type { AgentBrief, BriefClaim, CollabItem } from "@/api/gen/types.gen";
import { BriefReview } from "@/components/understand";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LastRun } from "./badges";
import { DraftRow } from "./draft-review";

function wrap(children: ReactNode, data: [unknown[], unknown][] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData(["session"], { token: "t" });
  for (const [k, v] of data) qc.setQueryData(k, v);
  return render(<QueryClientProvider client={qc}><TooltipProvider>{children}</TooltipProvider></QueryClientProvider>);
}

const item = (over: Partial<CollabItem> = {}, card: Partial<CollabItem["card"]> = {}): CollabItem => ({
  id: 1, kind: "rule", item_kind: "confirm_rule", agent: "a", status: "open", at: 0, decided_by: null,
  question: "IF x THEN y MUST z", severity: "critical", checkable: true, source: "README.md: never do z", why: null,
  release_id: null, link: null, newer_decision: null, outdated: false, outdated_why: null, answers: [],
  rule: { severity: "critical" }, scenario: null, owner: "pm", due_at: null, overdue: false, state: "assigned", comments: 0,
  needs: "policy.approve", needs_label: "Approve or reject a drafted rule", can_decide: true, independent: false,
  asked_by: "EvalGo", mine: true,
  card: { ask: "Should a follow this rule?", subject: "When x, y must z", matters: "Blocks a release when broken",
          evidence: [{ label: "README.md", text: "never do z", href: null }], recommend: "approved", recommend_why: "It quotes README.md",
          answers: [{ decision: "approved", label: "Approve rule" }, { decision: "rejected", label: "Reject rule" }],
          alternative: null, ...card },
  ...over,
});

describe("a drafted rule, reviewed in place", () => {
  it("reads in plain words and says whether it blocks", () => {
    wrap(<DraftRow item={item()} />);
    expect(screen.getByText("When x, y must z")).toBeInTheDocument();
    expect(screen.getByText("Blocks")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Approve rule/ })).toBeEnabled();
    expect(screen.queryByText(/Check it in plain words/)).toBeNull();
  });

  it("says why it can't be checked and offers plain words, never a dead Approve", () => {
    wrap(<DraftRow item={item({ checkable: false }, {
      alternative: "plain_words", recommend: "rejected",
      evidence: [{ label: "Why it can't be checked", text: "no predicate compares a rate with a cap", href: null }],
    })} />);
    expect(screen.getByText(/Can't be checked as written: no predicate compares a rate with a cap/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check it in plain words instead" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /Approve rule/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Reject rule" })).toBeEnabled();
  });

  it("shows who may decide when this person may not", () => {
    wrap(<DraftRow item={item({ can_decide: false })} />);
    expect(screen.queryByRole("button", { name: /Approve rule/ })).toBeNull();
    expect(screen.getByText(/Needs: approve or reject a drafted rule/)).toBeInTheDocument();
  });
});

describe("a check's last run, in business terms", () => {
  it.each([
    [{ PASS: 16, FAIL: 4 }, "Broke 4 / 20"],
    [{ PASS: 6, NOT_TRIGGERED: 2 }, "Held 6 / 6"],
    [{ NEEDS_REVIEW: 2, PASS: 3 }, "Unsure 2"],
    [{ NOT_EVALUATED: 6 }, "Not judged"],
    [{ NOT_TRIGGERED: 6 }, "Didn't come up"],
  ])("%o reads %s", (counts, text) => {
    wrap(<LastRun counts={counts} />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it("never invents a result for a check the run didn't have", () => {
    wrap(<LastRun />);
    expect(screen.getByText("—")).toBeInTheDocument();
  });
});

describe("the brief's Needs a change", () => {
  const claim = (over: Partial<BriefClaim>): BriefClaim => ({
    id: Math.random().toString(16).slice(2), section: "actions", text: "x", status: "inferred", basis: "implemented",
    citations: [], impact: "normal", question: null, needs_review: false, ...over,
  });
  const brief = (claims: BriefClaim[]): AgentBrief => ({
    agent: "a", ref: "r", commit: "abcdef1234567890", version: "v1", approval: { status: "draft", by: null, at: null },
    drafted: false, drafted_by: null, counts: {}, sections: { actions: "Tools and what they change" },
    readiness: { open: 0, critical_open: 0, kept_open: 0, to_review: 0 }, claims, rejected: [], documents: [], scan: {},
  });

  it("lets any claim be corrected, not only the ones up for review", () => {
    const data: [unknown[], unknown][] = [[["w2", "brief", "a"], brief([claim({ text: "issue_refund changes records" })])]];
    const { unmount } = wrap(<BriefReview agent="a" />, data);
    expect(screen.queryByRole("button", { name: "Correct" })).toBeNull();
    unmount();
    wrap(<BriefReview agent="a" editing />, data);
    expect(screen.getByRole("button", { name: "Correct" })).toBeInTheDocument();
  });
});

describe("a golden conversation's values (B3)", () => {
  const conv = (over: Partial<import("@/api/gen/types.gen").GoldenCaseOut> = {}) => ({
    id: "book-hotel", kind: "core" as const, hidden: false, readable: true, goal: "g", turns: ["hi"], expected: "e",
    scripted: false, editable: true, lineage: {}, approved_by: "pm", approved_at: 0, edited_by: null, added_at: 0, sha256: null,
    tests: [], needs: ["booking_id", "employee_id"], fields: {}, ...over,
  });

  it("names what's missing and saves only when every value is filled", async () => {
    const { Values } = await import("./golden");
    wrap(<Values agent="a" c={conv()} />);
    expect(screen.getByText("Missing 2")).toBeInTheDocument();
    expect(screen.getByLabelText("booking_id")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save values" })).toBeDisabled();
  });

  it("never offers to save a conversation the app didn't approve", async () => {
    const { Values } = await import("./golden");
    wrap(<Values agent="a" c={conv({ editable: false, needs: ["booking_id"] })} />);
    expect(screen.getByLabelText("booking_id")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save values" })).toBeNull();
  });
});
