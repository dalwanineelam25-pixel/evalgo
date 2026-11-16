import { jobLabel } from "./job-label";

describe("jobLabel", () => {
  it("never calls real-model work a practice run", () => {
    expect(jobLabel({ kind: "discover" })).toEqual({ label: "Brief and rules draft", realModel: true });
    expect(jobLabel({ kind: "live" }).realModel).toBe(true);
    expect(jobLabel({ kind: "release", mode: "live" })).toEqual({ label: "Real-model run", realModel: true });
  });

  it("keeps practice runs and checks with scripted replies apart from real-model runs", () => {
    expect(jobLabel({ kind: "release", mode: "sim" })).toEqual({ label: "Practice run", realModel: false });
    expect(jobLabel({ kind: "verify" }).label).toBe("Integration check");
    expect(jobLabel({ kind: "connect" }).label).toBe("Connection");
  });
});
