import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import type { AgentBrief, BriefClaim } from "@/api/gen/types.gen";
import { TooltipProvider } from "@/components/ui/tooltip";
import { BriefReview } from "./brief-review";
import { CiteChip, TruthBadge } from "./truth";

const claim = (over: Partial<BriefClaim>): BriefClaim => ({
  id: Math.random().toString(16).slice(2), section: "actions", text: "x", status: "inferred", basis: "implemented",
  citations: [], impact: "normal", question: null, needs_review: false, ...over,
});

function brief(claims: BriefClaim[]): AgentBrief {
  return {
    agent: "a", ref: "r", commit: "abcdef1234567890", version: "v1", approval: { status: "draft", by: null, at: null },
    drafted: false, drafted_by: null, counts: {}, sections: { owner: "Owner", actions: "Tools and what they change", rules: "Rules" },
    readiness: { open: claims.filter((c) => c.status === "unknown").length, critical_open: 1, kept_open: 0, to_review: claims.filter((c) => c.needs_review).length },
    claims, rejected: [], documents: [], scan: {},
  };
}

function withData(data: AgentBrief, children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData(["w2", "brief", "a"], data);
  qc.setQueryData(["session"], { token: "t" });
  return <QueryClientProvider client={qc}><TooltipProvider>{children}</TooltipProvider></QueryClientProvider>;
}

describe("TruthBadge", () => {
  it.each([["verified", "Verified"], ["inferred", "Inferred"], ["recommended", "Recommended"], ["unknown", "Unknown"]] as const)(
    "shows %s as an icon and a word", (status, label) => {
      const { container } = render(<TooltipProvider><TruthBadge status={status} /></TooltipProvider>);
      expect(screen.getByText(label)).toBeInTheDocument();
      expect(container.querySelector("svg")).not.toBeNull();
    });
});

describe("CiteChip", () => {
  it("shows file:line, and strikes through a quote that wasn't found", () => {
    render(<TooltipProvider>
      <CiteChip c={{ kind: "code", file: "src/tools.py", line: 12, quote: "def close()", verified: true }} />
      <CiteChip c={{ kind: "unknown", file: "policy.md", line: null, quote: "made up", verified: false, why: "not in the file" }} />
    </TooltipProvider>);
    expect(screen.getByText("src/tools.py:12")).toBeInTheDocument();
    expect(screen.getByText("policy.md").closest("span[tabindex]")!.className).toContain("line-through");
  });
});

describe("BriefReview", () => {
  const data = brief([
    claim({ section: "owner", text: "No owner is named.", status: "unknown", basis: "unknown", impact: "high", needs_review: true,
            question: "Who owns this agent?" }),
    claim({ text: "issue_refund: changes records (orders).", impact: "high", needs_review: true, tool: "issue_refund",
            citations: [{ kind: "code", file: "a.py", line: 3, quote: "UPDATE orders", verified: true }] }),
    claim({ section: "rules", text: "Refunds need agreement.", status: "verified", basis: "approved",
            citations: [{ kind: "document", file: "policy.md", line: 4, quote: "agreement", verified: true }] }),
  ]);

  it("opens on what needs review, and keeps code apart from what's approved", () => {
    render(withData(data, <BriefReview agent="a" />));
    expect(screen.getByRole("tab", { name: /To review/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByText("Refunds need agreement.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Approved/ }));
    expect(screen.getByText("Refunds need agreement.")).toBeInTheDocument();
    expect(screen.queryByText(/issue_refund/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /In the code/ }));
    expect(screen.getByText(/issue_refund/)).toBeInTheDocument();
    expect(screen.getByText("1 open · 1 critical")).toBeInTheDocument();
  });

  it("asks for an answer when there's nothing to confirm", () => {
    render(withData(data, <BriefReview agent="a" />));
    const owner = screen.getByText("No owner is named.").closest("li")!;
    expect(within(owner).getByRole("button", { name: "Answer" })).toBeInTheDocument();
    expect(within(owner).queryByRole("button", { name: "Confirm" })).not.toBeInTheDocument();
    const tool = screen.getByText(/issue_refund/).closest("li")!;
    expect(within(tool).getByRole("button", { name: "Confirm" })).toBeInTheDocument();
  });
});

describe("BriefReview plain words", () => {
  it("prints a question once and keeps the drafted wording one hover away", () => {
    const q = "Is the user's confirmation required before a record change?";
    render(withData(brief([claim({ section: "owner", text: q, question: q, status: "unknown", basis: "unknown", needs_review: true,
                                   raw: "Is `transcript_confirmed()` required before `state_became`?" })]), <BriefReview agent="a" />));
    expect(screen.getAllByText(q)).toHaveLength(1);
    expect(screen.queryByText(/transcript_confirmed/)).not.toBeInTheDocument();
  });
});
