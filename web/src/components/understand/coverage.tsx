// Observed vs discovered-but-unobserved paths, shown apart (UX §5.3; Arch §5.6; tracker I8).
// Persona: engineer. A tool EvalGo only found in the code is never shown as tested.
import { useQuery } from "@tanstack/react-query";
import { Eye, EyeOff, Radar, ScanSearch, TriangleAlert } from "lucide-react";
import type { ObservedCoverageRow } from "@/api/gen/types.gen";
import { coverageQuery } from "@/api/understand";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { CiteChip } from "./truth";

const GROUPS = [
  { key: "observed", label: "Observed", icon: Eye, tone: "text-go", tip: "Seen in a sandbox run, a live session or imported traces" },
  { key: "not_observed", label: "Not observed yet", icon: ScanSearch, tone: "text-muted-foreground", tip: "In the code and observable; no test conversation used it" },
  { key: "unavailable", label: "Can't see", icon: EyeOff, tone: "text-wait", tip: "This connection doesn't show tool calls" },
  { key: "required_missing", label: "Required, missing", icon: TriangleAlert, tone: "text-nogo", tip: "A rule needs evidence of it and nothing can provide it" },
] as const;

export function ObservedCoverage({ agent }: { agent: string }) {
  const q = useQuery(coverageQuery(agent));
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const c = q.data;
  if (!c.tools_in_code && !c.seen_not_in_code.length) return <EmptyState icon={<Radar />} title="No tools found yet" />;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium tabular-nums">{c.observed_share} tools observed</span>
        <span className="text-xs text-muted-foreground tabular-nums">{c.runs_read} runs read</span>
        {c.black_box && <Badge variant="outline" className="text-wait">Black box</Badge>}
        {!c.black_box && !c.traces && <Badge variant="outline" className="text-wait">No traces yet</Badge>}
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        {GROUPS.map((g) => {
          const rows = c[g.key] as ObservedCoverageRow[];
          const Icon = g.icon;
          return (
            <section key={g.key} className="space-y-1.5" aria-label={g.label}>
              <Tooltip>
                <TooltipTrigger asChild>
                  <h3 tabIndex={0} className={`flex w-fit items-center gap-1.5 text-xs font-medium uppercase tracking-wide ${g.tone}`}>
                    <Icon className="size-3.5" />{g.label} <span className="tabular-nums">{rows.length}</span>
                  </h3>
                </TooltipTrigger>
                <TooltipContent>{g.tip}</TooltipContent>
              </Tooltip>
              {rows.length > 0 && (
                <ul className="divide-y rounded-md border text-sm">
                  {rows.map((r) => (
                    <li key={r.tool} className="flex flex-wrap items-center gap-2 px-3 py-1.5">
                      <span className="font-mono text-xs">{r.tool}</span>
                      {r.count != null && <span className="text-xs tabular-nums text-muted-foreground">×{r.count}</span>}
                      {r.code && <CiteChip c={{ kind: "code", file: (r.code as Record<string, string>).file, line: Number((r.code as Record<string, number>).line),
                                                quote: (r.code as Record<string, string>).quote ?? "", verified: true }} />}
                      {r.rules.map((x) => <Badge key={x} variant="outline" className="font-mono text-[10px]">{x}</Badge>)}
                      {(r.where?.[0] || r.why) && <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{r.where?.[0] ?? r.why}</span>}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          );
        })}
      </div>
      {c.events.length > 0 && (
        <section className="space-y-1.5">
          <h3 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Events</h3>
          <ul className="flex flex-wrap gap-1.5">
            {c.events.map((e) => (
              <li key={e.event}>
                <Badge variant="outline" className={e.status === "observed" ? "text-go" : e.status.startsWith("required") ? "text-nogo" : "text-muted-foreground"}>
                  <span className="font-mono">{e.event}</span>&nbsp;· {e.status}{e.seen ? ` ×${e.seen}` : ""}
                </Badge>
              </li>
            ))}
          </ul>
        </section>
      )}
      {c.seen_not_in_code.length > 0 && (
        <section className="space-y-1.5">
          <h3 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Seen in runs, not in the code</h3>
          <ul className="flex flex-wrap gap-1.5">{c.seen_not_in_code.map((r) => <li key={r.tool}><Badge variant="outline" className="font-mono">{r.tool} ×{r.count}</Badge></li>)}</ul>
        </section>
      )}
    </div>
  );
}
