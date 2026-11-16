import { showRepoSuggestions } from "./suggestions";

describe("showRepoSuggestions", () => {
  it("lists repositories before anything is typed", () => {
    expect(showRepoSuggestions("", "", { pending: false })).toBe(true);
  });

  it("hides the list while a path is being typed or checked, so the form doesn't jump", () => {
    expect(showRepoSuggestions("~/Documents/Code/ref", "~/Documents/Code/re", { pending: false, ok: false })).toBe(false);
    expect(showRepoSuggestions("~/Documents/Code/refund", "~/Documents/Code/refund", { pending: true })).toBe(false);
  });

  it("hides it for a repository and shows it again for a path that isn't one", () => {
    expect(showRepoSuggestions("~/x/agent", "~/x/agent", { pending: false, ok: true })).toBe(false);
    expect(showRepoSuggestions("~/x/nope", "~/x/nope", { pending: false, ok: false })).toBe(true);
  });
});
