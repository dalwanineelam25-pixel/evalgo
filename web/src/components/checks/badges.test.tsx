import { render, screen } from "@testing-library/react";
import type { LibCheckCard } from "@/api/gen/types.gen";
import { TooltipProvider } from "@/components/ui/tooltip";
import { BlocksBadge, EnforcedBadge, TestedBadge, TrustBadge } from "./badges";

const card = (over: Partial<LibCheckCard> = {}): LibCheckCard => ({
  id: "r", statement: "s", severity: "critical", layer: "agent", origin: null, required: false, set_by: "pm", source: null,
  how: "code", how_text: "Code", blocks: true, blocking: "Blocks a release", trusted: { ok: true, why: "" }, tested_by: ["S1"],
  untested: false, enforced: { state: "decided", plain: "In every decision; not connected" }, when: [], exception: null,
  draft: false, draft_id: null, waivable: false, version: "0.1.0", ...over,
});
const show = (ui: React.ReactNode) => render(<TooltipProvider>{ui}</TooltipProvider>);

describe("check badges show only what the backend says", () => {
  it("never shows a check as enforced unless CI enforces it", () => {
    show(<EnforcedBadge c={card()} />);
    expect(screen.getByText("Not enforced in CI")).toBeInTheDocument();
    expect(screen.queryByText("Enforced")).toBeNull();
    show(<EnforcedBadge c={card({ enforced: { state: "enforced", plain: "Enforced at merge" } })} />);
    expect(screen.getByText("Enforced")).toBeInTheDocument();
  });

  it("shows a draft as shadow, never as blocking", () => {
    show(<BlocksBadge c={card({ draft: true, draft_id: 3, blocks: false })} />);
    expect(screen.getByText("Shadow")).toBeInTheDocument();
    expect(screen.queryByText("Blocks")).toBeNull();
  });

  it("tells a tested judge that missed the trust floor from one never tested", () => {
    show(<TrustBadge ok={false} why="not trusted: agreement 0.75 is below 0.85" />);
    expect(screen.getByText("Not trusted yet")).toBeInTheDocument();
    expect(screen.queryByText("Not tested")).toBeNull();
  });

  it("says untested and not tested out loud", () => {
    show(<><TestedBadge c={card({ untested: true, tested_by: [] })} /><TrustBadge ok={false} why="draft" /></>);
    expect(screen.getByText("Untested")).toBeInTheDocument();
    expect(screen.getByText("Not tested")).toBeInTheDocument();
    expect(screen.queryByText("Trusted")).toBeNull();
  });
});
