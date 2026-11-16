// Runs in progress and just finished, with honest stages (UX §7.2; decision 007).
// Progress is reported by the harness and is informational: the decision shown when a
// run completes comes from its signed, verified release.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { FlaskConical, Loader2, Sparkles } from "lucide-react";
import { useEffect, useRef } from "react";
import { toast } from "sonner";
import type { JobOut } from "@/api/gen/types.gen";
import { errorText, jobsQuery, useCancelJob } from "@/api/queries";
import { Ago, DecisionBadge } from "@/components/decision";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { jobLabel } from "@/lib/job-label";

const STAGES = ["queued", "preparing", "running", "scoring", "deciding"] as const;
const LABEL: Record<string, string> = {
  queued: "Queued", preparing: "Preparing", running: "Running", scoring: "Scoring", deciding: "Deciding",
  completed: "Completed", failed: "Failed", canceled: "Canceled", timed_out: "Timed out", refused: "Refused",
  fetching: "Fetching the code", building: "Building", checking: "Checking what EvalGo can see",
};

/** A harness error in plain words; the raw text stays in a tooltip (minimal copy, UX §15.2). */
function plainError(e: string): string {
  if (/Traceback|\b[A-Z][a-zA-Z]+Error\b|docker compose|Exception/.test(e)) return "Internal error in EvalGo's harness, not the agent";
  const first = e.split("\n")[0];
  return first.length > 160 ? `${first.slice(0, 157)}…` : first;
}

export function JobsList({ agent, onOpenRelease }: { agent: string; onOpenRelease: (id: string) => void }) {
  const q = useQuery(jobsQuery(agent));
  const qc = useQueryClient();
  const seen = useRef<Record<string, string>>({});

  // When a run finishes while you watch: say so, and refresh the decision everywhere.
  useEffect(() => {
    for (const j of q.data ?? []) {
      const before = seen.current[j.id];
      if (before && before !== j.state && !j.active) {
        if (j.state === "completed") {
          toast.success(`Run finished${j.decision ? `: ${j.decision.label}` : ""}`, {
            action: j.release_id ? { label: "Open", onClick: () => onOpenRelease(j.release_id!) } : undefined,
          });
          ["agent", "agents", "agents-summary", "home", "setup", "traces", "agent-releases", "inbox", "inbox-count"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
        } else toast.error(`Run ${LABEL[j.state].toLowerCase()}${j.error ? `: ${j.error_plain ?? plainError(j.error)}` : ""}`);
      }
      seen.current[j.id] = j.state;
    }
  }, [q.data, qc, onOpenRelease]);

  const jobs = (q.data ?? []).filter((j) => j.active || (j.finished_at && Date.now() / 1000 - j.finished_at < 86400));
  if (!jobs.length) return null;
  return (
    <section className="space-y-2" aria-label="Runs started from the app">
      <Tooltip>
        <TooltipTrigger asChild><h3 tabIndex={0} className="w-fit text-sm font-semibold">Started from the app</h3></TooltipTrigger>
        <TooltipContent>Progress is reported by the harness; only the signed result counts</TooltipContent>
      </Tooltip>
      <ul className="divide-y rounded-lg border">
        {jobs.map((j) => <JobRow key={j.id} j={j} onOpenRelease={onOpenRelease} />)}
      </ul>
    </section>
  );
}

function JobRow({ j, onOpenRelease }: { j: JobOut; onOpenRelease: (id: string) => void }) {
  const cancel = useCancelJob();
  const what = jobLabel(j);
  const step = STAGES.indexOf(j.state as (typeof STAGES)[number]);
  const pct = j.state === "running" && j.total ? Math.round(((j.done ?? 0) / j.total) * 100) : j.active ? Math.max(5, step * 20) : 100;
  return (
    <li className="space-y-2 px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        {what.realModel ? <Sparkles className="size-4" aria-label="Real model" /> : <FlaskConical className="size-4" aria-label="Scripted replies" />}
        <span className="text-sm font-medium">{what.label}</span>
        <span className="text-sm text-muted-foreground">{j.scenarios?.join(", ")}{j.trials ? ` × ${j.trials}` : ""}</span>
        <Badge variant={j.state === "failed" || j.state === "refused" ? "destructive" : j.active ? "secondary" : "outline"}>
          {j.active && <Loader2 className="animate-spin" aria-hidden />}
          {LABEL[j.state] ?? j.state}{j.state === "queued" && j.position ? ` · #${j.position} in line` : ""}{j.canceling ? " · stopping after this trial" : ""}
        </Badge>
        <span className="ml-auto text-xs text-muted-foreground"><Ago at={j.finished_at ?? j.requested_at} /></span>
      </div>
      {j.active && (
        <div className="space-y-1">
          <Progress value={pct} aria-label="Progress" />
          <p className="text-xs text-muted-foreground">
            {j.state === "running" && j.total ? `Trial ${j.done ?? 0} of ${j.total}` : LABEL[j.state]}
            {j.mode === "live" && j.spent_usd != null ? ` · spent $${j.spent_usd.toFixed(3)}${j.max_cost_usd ? ` of at most $${j.max_cost_usd.toFixed(3)}` : ""}` : ""}
          </p>
        </div>
      )}
      {j.error && (
        <Tooltip>
          <TooltipTrigger asChild><p tabIndex={0} className="line-clamp-2 text-sm text-nogo">{j.error_plain ?? plainError(j.error)}</p></TooltipTrigger>
          <TooltipContent className="max-w-96 whitespace-pre-wrap break-all font-mono text-xs">{j.error.slice(0, 1200)}</TooltipContent>
        </Tooltip>
      )}
      <div className="flex flex-wrap gap-2">
        {j.active && !j.canceling && (
          <Button size="sm" variant="outline" disabled={cancel.isPending}
                  onClick={() => cancel.mutate(j.id, { onError: (e) => toast.error(`Not canceled: ${errorText(e)}`) })}>
            Cancel run
          </Button>
        )}
        {j.state === "completed" && j.release_id && (
          <Button size="sm" variant="outline" onClick={() => onOpenRelease(j.release_id!)}>
            {j.decision && <DecisionBadge decision={j.decision} />} Open the result
          </Button>
        )}
        {j.state === "completed" && j.kind === "verify" && <Button size="sm" variant="ghost" asChild><Link to="/agents/$name" params={{ name: j.agent }} search={{ tab: "traces" }}>See what EvalGo can see</Link></Button>}
      </div>
    </li>
  );
}
