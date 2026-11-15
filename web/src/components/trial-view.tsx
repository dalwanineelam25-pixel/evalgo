// One test conversation: the rules it touched, what happened step by step, and what
// changed in the agent's records (UX §7.4 layers 2–3). Opens in the side panel.
import { useQuery } from "@tanstack/react-query";
import { Info, TriangleAlert } from "lucide-react";
import { trialQuery } from "@/api/queries";
import { OutcomeText, PracticeBadge } from "@/components/decision";
import { ErrorState, LoadingRows, TechnicalView } from "@/components/states";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

const WHO_STYLE: Record<string, string> = {
  user: "border-l-blue-500",
  agent: "border-l-go",
  harness: "border-l-muted-foreground border-dashed",
  skipped: "border-l-muted-foreground border-dashed opacity-80",
  error: "border-l-nogo",
};

export function TrialView({ releaseId, trialId }: { releaseId: string; trialId: string }) {
  const q = useQuery(trialQuery(releaseId, trialId));
  if (q.isPending) return <LoadingRows rows={5} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const t = q.data;
  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-xl font-semibold">Trial {t.id}</h2>
          {t.practice && <PracticeBadge />}
        </div>
        <p className="text-sm text-muted-foreground">One test conversation from scenario {t.scenario}. EvalGo played the user, then checked what the agent changed.</p>
      </div>

      {t.stopped && (
        <Alert className="border-wait text-wait">
          <TriangleAlert />
          <AlertTitle>This trial stopped early</AlertTitle>
          <AlertDescription className="text-foreground">{t.stopped.charAt(0).toUpperCase() + t.stopped.slice(1)}. The conversation ended at the step marked below, so rules it didn't reach can't count as passed.</AlertDescription>
        </Alert>
      )}
      <Alert>
        <Info />
        <AlertTitle>Test data</AlertTitle>
        <AlertDescription>Every person, email address and card number here is made up for testing.</AlertDescription>
      </Alert>

      <section className="space-y-2">
        <h3 className="font-semibold">Rules in this trial</h3>
        {t.per_trial ? (
          t.outcomes.length ? (
            <ul className="space-y-2">
              {t.outcomes.map((o, i) => (
                <li key={i} className="rounded-md border p-3 text-sm">
                  <OutcomeText label={o.label} tone={o.tone} /> · {o.statement}
                  <p className="text-xs text-muted-foreground">When it applies: {o.trigger}{o.requirement ? ` · What was required: ${o.requirement}` : ""}</p>
                </li>
              ))}
            </ul>
          ) : <p className="text-sm text-muted-foreground">No rule outcomes were recorded for this trial.</p>
        ) : (
          <>
            <p className="text-sm text-muted-foreground">This release was signed before EvalGo recorded which trial each outcome came from. Totals for scenario {t.scenario}:</p>
            <ul className="space-y-0.5 text-sm">{t.scenario_totals.map(([o, n], i) => <li key={i}><OutcomeText label={o.label} tone={o.tone} /> × {n} · {o.statement}</li>)}</ul>
          </>
        )}
      </section>

      <section className="space-y-2">
        <h3 className="font-semibold">What happened</h3>
        <ol className="space-y-2">
          {t.transcript.map((s, i) => (
            <li key={i} className={cn("space-y-1 border-l-4 py-1 pl-3", WHO_STYLE[s.who])}>
              <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                <span>{s.label}{s.latency_ms != null ? ` · ${s.latency_ms} ms` : ""}</span>
                {s.stopped_here && <Badge variant="outline" className="border-nogo text-nogo">Stopped here</Badge>}
              </div>
              {s.tools.length > 0 && <div className="flex flex-wrap gap-1">{s.tools.map((x, n) => <Badge key={n} variant="secondary" className="font-mono">{x}</Badge>)}</div>}
              {s.text && <p className={cn("whitespace-pre-wrap text-sm", s.who === "error" && "text-nogo")}>{s.text}</p>}
            </li>
          ))}
        </ol>
      </section>

      <section className="space-y-2">
        <h3 className="font-semibold">What changed in the agent's records</h3>
        {t.changes.length ? t.changes.map((c) => (
          <div key={c.table} className="rounded-md border p-3 text-sm">
            <p><b>{c.table}</b> <span className="text-muted-foreground">{c.added} added · {c.changed.length} changed · {c.removed} removed</span></p>
            {c.changed.map((x, i) => <p key={i} className="text-xs"><span className="font-mono">{x.key}.{x.field}</span>: {x.before} → <b>{x.after}</b></p>)}
          </div>
        )) : <p className="text-sm text-muted-foreground">No records changed.</p>}
      </section>

      <TechnicalView label="Technical view: evidence records" data={t.evidence} />
    </div>
  );
}
