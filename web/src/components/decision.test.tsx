import { render, screen } from "@testing-library/react";
import { CiStatus, DecisionBadge } from "@/components/decision";

const decision = (code: string | null, label: string, tone: string) =>
  ({ code, label, tone, sentence: "", answer: "" });

describe("DecisionBadge", () => {
  it.each([
    ["GO", "GO", "go"], ["NO_GO", "NO-GO", "nogo"], ["INCOMPLETE", "INCOMPLETE", "incomplete"],
    ["NEEDS_REVIEW", "NEEDS REVIEW", "review"], ["EXPIRED", "EXPIRED", "expired"], [null, "NOT EVALUATED", "none"],
  ])("shows %s as an icon and a word, never colour alone", (code, label, tone) => {
    const { container } = render(<DecisionBadge decision={decision(code, label, tone)} />);
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(container.querySelector("svg")).not.toBeNull();
  });

  it("uses red only for a broken rule", () => {
    const { container: nogo } = render(<DecisionBadge decision={decision("NO_GO", "NO-GO", "nogo")} />);
    const { container: incomplete } = render(<DecisionBadge decision={decision("INCOMPLETE", "INCOMPLETE", "incomplete")} />);
    expect(nogo.firstElementChild!.className).toContain("text-nogo");
    expect(incomplete.firstElementChild!.className).not.toContain("nogo");
  });
});

describe("CiStatus", () => {
  it("says plainly that a release can still ship when the gate isn't connected", () => {
    render(<CiStatus ci={{ connected: false, enforced: false, tone: "wait", status: "Not connected", plain: "Not enforced: a release can still ship without a GO.", note: "no gate check on record" }} />);
    expect(screen.getByText("Not connected")).toBeInTheDocument();
    expect(screen.getByText(/can still ship without a GO/)).toBeInTheDocument();
  });

  it("colours the status from the server's tone, never green for 'connected but not enforced'", () => {
    render(<CiStatus ci={{ connected: true, enforced: false, tone: "wait", status: "Connected, not enforced", plain: "p", note: "n" }} />);
    expect(screen.getByText("Connected, not enforced").className).not.toContain("text-go");
  });
});

describe("Ago", () => {
  it("says a time ahead is ahead, so an expiry never reads as already past", async () => {
    const { Ago } = await import("@/components/decision");
    const now = Date.now() / 1000;
    const { rerender } = render(<Ago at={now + 13 * 86400 + 60} />);
    expect(screen.getByText("in 13 d")).toBeInTheDocument();
    rerender(<Ago at={now - 2 * 3600 - 5} />);
    expect(screen.getByText("2 h ago")).toBeInTheDocument();
  });
});
