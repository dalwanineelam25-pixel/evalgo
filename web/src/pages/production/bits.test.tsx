import { render, screen } from "@testing-library/react";
import { TooltipProvider } from "@/components/ui/tooltip";
import { BlockingRule, convName, FindingStatus, Outcome, usd } from "./bits";

test("money never rounds a real cost down to $0", () => {
  expect(usd(0)).toBe("$0");
  expect(usd(0.00002)).toBe("<$0.0001");
  expect(usd(0.0043)).toBe("$0.0043");
  expect(usd(1.2)).toBe("$1.20");
  expect(usd(null)).toBe("—");
});

test("a conversation's short name", () => {
  expect(convName("20261116-003214-3d5cea-c004")).toBe("c004");
  expect(convName("replay-20261115-194815-3e0eba-c001-confirm-ticket-creation")).toBe("c001-confirm-ticket-creation");
  expect(convName("sdk-proof-1794762001")).toBe("f-1794762001");   // no "-cNNN": the last 12 characters
});

test("statuses are words, and a production failure on a blocking rule says rule, not block", () => {
  render(<TooltipProvider><Outcome outcome="INCOMPLETE" /><FindingStatus status="fix_proposed" /><BlockingRule /></TooltipProvider>);
  expect(screen.getByText("Can't check")).toBeInTheDocument();
  expect(screen.getByText("Fix proposed")).toBeInTheDocument();
  expect(screen.getByText("Blocking rule")).toBeInTheDocument();
  expect(screen.queryByText(/Blocks releases/)).toBeNull();
});
