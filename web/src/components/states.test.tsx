import { render, screen } from "@testing-library/react";
import { ErrorState } from "@/components/states";

describe("ErrorState", () => {
  it("shows a refused request as denied, never as a failure, and says why", () => {
    render(<ErrorState error={{ status: 403, detail: "Approving a rule needs the product manager or CISO role." }} retry={() => {}} />);
    expect(screen.getByText("You don't have access to this")).toBeInTheDocument();
    expect(screen.getByText(/needs the product manager or CISO role/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("asks to sign in when nobody is signed in", () => {
    render(<ErrorState error={{ status: 401, detail: "Sign in to do this." }} />);
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
  });

  it("says what failed, that nothing changed, and offers a retry", () => {
    render(<ErrorState error={{ status: 500, detail: "The store isn't answering." }} retry={() => {}} />);
    expect(screen.getByText("EvalGo couldn't load this")).toBeInTheDocument();
    expect(screen.getByText(/Nothing was changed/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});
