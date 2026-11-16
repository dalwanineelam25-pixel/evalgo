// What a job row says it is (found by the new-agent acceptance test, 16 Nov: the brief-and-rules
// draft, which calls the real model, was listed as a "Practice run"). Practice and real-model work
// must always look different (PRODUCT_LENS, Honesty).
export function jobLabel(j: { kind: string; mode?: string | null }): { label: string; realModel: boolean } {
  switch (j.kind) {
    case "release": return j.mode === "live" ? { label: "Real-model run", realModel: true } : { label: "Practice run", realModel: false };
    case "verify": return { label: "Integration check", realModel: false };
    case "connect": return { label: "Connection", realModel: false };
    case "discover": return { label: "Brief and rules draft", realModel: true };
    case "live": return { label: "Simulated production", realModel: true };
    case "rescore": return { label: "Judges re-run", realModel: true };
    case "judge": return { label: "Judge test", realModel: true };
    default: return { label: j.kind.charAt(0).toUpperCase() + j.kind.slice(1), realModel: j.mode === "live" };
  }
}
