// One test conversation, in three layers (UX §7.4; R12): what failed (business), the
// conversation and what changed in the agent's records (evidence), and the trace
// (engineering). Opens in a drawer from Runs, Traces and the result.
import { useQuery } from "@tanstack/react-query";
import { Lock, TriangleAlert } from "lucide-react";
import { useState } from "react";
import type { TranscriptStep, TrialDetail } from "@/api/gen/types.gen";
import { trialQuery } from "@/api/queries";
import { gatewayModelsQuery } from "@/api/ux";
import { OutcomeText, PracticeBadge } from "@/components/decision";
import { EmptyState, ErrorState, LoadingRows, TechnicalView } from "@/components/states";
import { callProblem, TraceView } from "@/components/trace-view";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

const WHO_STYLE: Record<string, string> = {
  user: "border-l-blue-500",
  agent: "border-l-go",
  harness: "border-l-muted-foreground border-dashed",
  skipped: "border-l-muted-foreground border-dashed opacity-80",
  error: "border-l-nogo",
};

export function Transcript({ steps }: { steps: TranscriptStep[] }) {
  return (
    <ol className="space-y-2">
      {steps.map((s, i) => (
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
  );
}

export type Layer = "checks" | "evidence" | "trace";

export function TrialView({ releaseId, trialId, layer }: { releaseId: string; trialId: string; layer?: Layer }) {
  const q = useQuery(trialQuery(releaseId, trialId));
  if (q.isPending) return <LoadingRows rows={5} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  return <Layers t={q.data} layer={layer} />;
}

function Layers({ t, layer }: { t: TrialDetail; layer?: Layer }) {
  const bad = t.outcomes.filter((o) => ["FAIL", "NEEDS_REVIEW", "INCOMPLETE"].includes(o.outcome));
  // Per-field access (W6, A2): some roles get the conversation without raw tool data.
  const restricted = ((t as { restricted?: string[] }).restricted ?? []).length > 0;
  const [tab, setTab] = useState<Layer>(layer ?? (bad.length || t.stopped ? "checks" : "trace"));
  const served = useQuery(gatewayModelsQuery).data ?? [];
  const trace = withAskedFor(t.trace, t.evidence);
  const refused = trace.model_calls.map((c) => callProblem(c, served)).find((w) => w?.startsWith("Refused")) ?? null;
  return (
    <div className="@container space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm">{t.scenario} · {t.id}</span>
        {t.practice && <PracticeBadge />}
        {t.stopped && <Badge variant="outline" className="border-wait text-wait"><TriangleAlert /> Stopped early</Badge>}
        {restricted && (
          <Tooltip>
            <TooltipTrigger asChild><Badge variant="outline" tabIndex={0}><Lock /> Raw details hidden</Badge></TooltipTrigger>
            <TooltipContent>Hidden for your role: raw evidence, record values and model text</TooltipContent>
          </Tooltip>
        )}
        {t.hidden && (
          <Tooltip>
            <TooltipTrigger asChild><Badge variant="outline" tabIndex={0}><Lock /> Holdout</Badge></TooltipTrigger>
            <TooltipContent>A holdout conversation: its content is only for people with holdout access</TooltipContent>
          </Tooltip>
        )}
        <Tooltip>
          <TooltipTrigger asChild><Badge variant="outline" tabIndex={0}>Test data</Badge></TooltipTrigger>
          <TooltipContent>Every person, email and card number here is made up</TooltipContent>
        </Tooltip>
      </div>
      <Tabs value={tab} onValueChange={(v) => setTab(v as Layer)}>
        <TabsList>
          <TabsTrigger value="checks">Checks{bad.length > 0 && <span className="ml-1 text-nogo tabular-nums">{bad.length}</span>}</TabsTrigger>
          <TabsTrigger value="evidence">Conversation</TabsTrigger>
          <TabsTrigger value="trace">Trace</TabsTrigger>
        </TabsList>
        <TabsContent value="checks" className="space-y-3 pt-3">
          {t.stopped && <p className="rounded-md border border-wait/50 bg-wait-bg p-3 text-sm"><span className="font-medium text-wait">Stopped early:</span> {t.stopped}
            {refused && <span className="mt-1 block">{refused}</span>}</p>}
          {t.per_trial ? (
            t.outcomes.length ? (
              <ul className="divide-y rounded-md border">
                {[...bad, ...t.outcomes.filter((o) => !bad.includes(o))].map((o, i) => (
                  <li key={i} className="space-y-1 p-3 text-sm">
                    <div className="flex items-start gap-2"><OutcomeText label={o.label} tone={o.tone} className="shrink-0" /><span>{o.statement}</span></div>
                    <dl className="grid grid-cols-[auto_1fr] gap-x-3 text-xs text-muted-foreground">
                      <dt>When</dt><dd>{o.trigger}</dd>
                      {o.requirement && <><dt>Needed</dt><dd>{o.requirement}</dd></>}
                    </dl>
                  </li>
                ))}
              </ul>
            ) : <p className="text-sm text-muted-foreground">No rule outcomes recorded</p>
          ) : (
            <>
              <Badge variant="outline">Scenario totals only</Badge>
              <ul className="space-y-0.5 text-sm">{t.scenario_totals.map(([o, n], i) => <li key={i}><OutcomeText label={o.label} tone={o.tone} /> × {n} · {o.statement}</li>)}</ul>
            </>
          )}
        </TabsContent>
        <TabsContent value="evidence" className="space-y-5 pt-3">
          {t.hidden ? <HiddenHoldout /> : <>
          <Transcript steps={t.transcript} />
          <section className="space-y-2">
            <h4 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Records changed</h4>
            {t.changes.length ? t.changes.map((c) => (
              <div key={c.table} className="rounded-md border p-3 text-sm">
                <p><b>{c.table}</b> <span className="text-muted-foreground tabular-nums">{c.added} added · {c.changed.length} changed · {c.removed} removed</span></p>
                {c.changed.map((x, i) => <p key={i} className="text-xs"><span className="font-mono">{x.key}.{x.field}</span>: {x.before} → <b>{x.after}</b></p>)}
              </div>
            )) : <p className="text-sm text-muted-foreground">None</p>}
          </section>
          </>}
        </TabsContent>
        <TabsContent value="trace" className="space-y-4 pt-3">
          {t.hidden ? <HiddenHoldout /> : <>
            <TraceView trace={trace} />
            {!restricted && <TechnicalView label="Raw evidence" data={t.evidence} />}
          </>}
        </TabsContent>
      </Tabs>
    </div>
  );
}

/** A refused model call has no `requested_model` in its record; the name the agent asked for is still in the
 *  raw request. Fill it in for display, so the refusal can say which name was refused (new-user test B1). */
export function withAskedFor(trace: TrialDetail["trace"], evidence: unknown): TrialDetail["trace"] {
  const records = (evidence as { records?: { type?: string; data?: { call_id?: string; request?: { model?: unknown } } }[] } | null)?.records ?? [];
  const asked = new Map(records.filter((r) => r.type === "ModelCall" && typeof r.data?.request?.model === "string")
    .map((r) => [r.data!.call_id, r.data!.request!.model as string]));
  if (!asked.size) return trace;
  return { ...trace, model_calls: trace.model_calls.map((c) => (c.asked_for ? c : { ...c, asked_for: asked.get(c.id) ?? null })) };
}

function HiddenHoldout() {
  return <EmptyState icon={<Lock />} title="Holdout">Only people with holdout access see its content</EmptyState>;
}
