// Coverage as obligations, not a case count (Arch §6.5; UX §6.4): required covered, missing,
// can't verify, with the gaps listed and the matrix one click deeper.
import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { coverageQuery } from "@/api/checks";
import { ErrorState, LoadingRows } from "@/components/states";
import { cn } from "@/lib/utils";
import { KindBadge, Pill } from "./badges";

const MARK: Record<string, [string, string]> = {
  PASS: ["✓", "text-go"], FAIL: ["✗", "text-nogo"], INCOMPLETE: ["?", "text-wait"], NEEDS_REVIEW: ["!", "text-review"],
  NOT_TRIGGERED: ["·", "text-muted-foreground"], NOT_EVALUATED: ["–", "text-muted-foreground"],
};

const GAP: Record<string, string> = { tested: "No test conversation", can_fail: "Never seen failing", tool: "Tool never used" };

export function CoverageSection({ agent, onOpenCheck }: { agent: string; onOpenCheck: (id: string) => void }) {
  const q = useQuery(coverageQuery(agent));
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const c = q.data;
  const gaps = c.obligations.filter((o) => o.status !== "covered")
    .sort((a, b) => Number(a.status !== "missing") - Number(b.status !== "missing"));   // what nothing tests, first
  const cells = c.matrix.cells as Record<string, Record<string, string[]>>;
  const checks = c.matrix.checks as { id: string; statement: string; severity: string }[];
  const scenarios = c.matrix.scenarios as { id: string; kind: string }[];
  return (
    <section className="space-y-3" aria-labelledby="coverage-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="coverage-title" className="font-semibold">Coverage</h2>
        <Pill tone="go">{c.summary.covered} covered</Pill>
        <Pill tone={c.summary.missing ? "wait" : "muted"}>{c.summary.missing} missing</Pill>
        <Pill tone={c.summary.cannot_verify ? "review" : "muted"}>{c.summary.cannot_verify} can't verify</Pill>
        {c.release_id && <span className="text-xs text-muted-foreground" title="Coverage as of this run">Last run <span className="font-mono">{c.release_id}</span></span>}
      </div>
      {gaps.length > 0 && (
        <ul className="divide-y rounded-lg border text-sm">
          {gaps.map((o) => (
            <li key={`${o.kind}/${o.check}`}>
              <button type="button" className="flex w-full flex-wrap items-center gap-2 px-3 py-2 text-left hover:bg-muted/50"
                      onClick={() => o.kind !== "tool" && onOpenCheck(o.check)}>
                <Pill tone={o.status === "missing" ? "wait" : "review"} tip={o.detail}>{GAP[o.kind] ?? "Missing"}</Pill>
                <span className="min-w-0 flex-1">{o.statement}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <details className="group rounded-lg border">
        <summary className="flex cursor-pointer list-none items-center gap-1 px-3 py-2 text-sm [&::-webkit-details-marker]:hidden">
          <ChevronRight className="size-4 transition-transform group-open:rotate-90" aria-hidden /> Matrix
          <span className="text-xs text-muted-foreground">{checks.length} × {scenarios.length}</span>
        </summary>
        <div className="overflow-x-auto border-t">
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b">
                <th className="px-2 py-1.5 text-left font-medium">Check</th>
                {scenarios.map((s) => (
                  <th key={s.id} className="px-2 py-1.5 text-center font-medium">
                    <span className="block font-mono">{s.id}</span>{s.kind !== "core" && <KindBadge kind={s.kind} />}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y">
              {checks.map((k) => (
                <tr key={k.id}>
                  <td className="max-w-64 px-2 py-1.5">{k.statement}</td>
                  {scenarios.map((s) => {
                    const got = cells[k.id]?.[s.id] ?? [];
                    const worst = ["FAIL", "NEEDS_REVIEW", "INCOMPLETE", "PASS", "NOT_EVALUATED", "NOT_TRIGGERED"].find((x) => got.includes(x));
                    const [mark, tone] = worst ? MARK[worst] : ["", ""];
                    return <td key={s.id} className={cn("px-2 py-1.5 text-center font-mono", tone)} title={got.join(", ") || "not run"}>{mark}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}
