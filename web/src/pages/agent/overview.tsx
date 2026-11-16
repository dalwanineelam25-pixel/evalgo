// Overview: the decision and its one next action, where the agent is on the journey,
// four facts that open their tab, the brief, and the latest runs. Persona: everyone.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, ChevronRight, FlaskConical, ListChecks } from "lucide-react";
import type { AgentDetail } from "@/api/gen/types.gen";
import { agentQuery, agentReleasesQuery } from "@/api/queries";
import { Ago, DecisionBadge } from "@/components/decision";
import { JobsList } from "@/components/jobs-list";
import { SetupStrip } from "@/components/setup-strip";
import { changesQuery } from "@/api/release";
import { ChangeList } from "@/components/release-compare";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { ConnectionLimits } from "@/components/understand";
import { cn } from "@/lib/utils";
import { useAgentNav } from "./nav";

export function OverviewTab({ agent }: { agent: string }) {
  const q = useQuery(agentQuery(agent));
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const a = q.data;
  return (
    <div className="grid gap-4 @5xl:grid-cols-[minmax(0,1fr)_20rem]">
      <div className="min-w-0 space-y-4">
        <DecisionPanel a={a} />
        <SetupStrip agent={agent} />
        <Facts a={a} />
        <SinceApproved agent={agent} />
        <RecentRuns agent={agent} runnable={a.row.runnable ?? true} />
      </div>
      <div className="space-y-4">
        <BriefCard a={a} />
        <section className="space-y-2 rounded-lg border p-4" aria-labelledby="connection-title">
          <h2 id="connection-title" className="text-sm font-semibold">Connection</h2>
          <ConnectionLimits agent={agent} />
        </section>
      </div>
    </div>
  );
}

function DecisionPanel({ a }: { a: AgentDetail }) {
  const r = a.row;
  const set = useAgentNav();
  const code = r.decision.code;
  const action =
    r.superseded_by ? <Button onClick={() => set({ tab: "runs", release: r.superseded_by! })}>Open result <ArrowRight /></Button>
    : r.gate_refuses ? <Button onClick={() => set({ tab: "evaluation" })}>Adopt standards <ArrowRight /></Button>
    : code === "NEEDS_REVIEW" ? <Button asChild><Link to="/inbox" search={{ agent: r.name }}>Review in Inbox <ArrowRight /></Link></Button>
    : (code === "NO_GO" || code === "INCOMPLETE") && r.release_id ? (
      <Button onClick={() => set({ tab: "runs", release: r.release_id!, trial: r.next_trial ?? undefined })}>
        {r.next_trial ? `Open ${r.next_trial}` : "Open result"} <ArrowRight />
      </Button>)
    : !r.runnable ? null
    : code === null || code === "EXPIRED" || code === "OUTDATED" ? <Button onClick={() => set({ run: true, rerun: undefined })}>Run evaluation</Button>
    : !r.ci.enforced ? <Button variant="outline" onClick={() => set({ tab: "gate" })}>Wire the gate <ArrowRight /></Button>
    : null;
  return (
    <section className="flex flex-wrap items-center gap-4 rounded-lg border p-4" aria-label="Release decision">
      <div className="min-w-0 grow basis-64 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <DecisionBadge decision={r.decision} size="lg" />
          {r.gate_refuses && <GateRefuses reason={r.gate_refuses} />}
          <span className="text-xs text-muted-foreground">
            {r.evaluated_at ? <>Real model · <Ago at={r.evaluated_at} /></> : "No real-model run"}
          </span>
          <PassCount r={r} />
          {r.practice && <span className="inline-flex items-center gap-1 text-xs text-muted-foreground"><FlaskConical className="size-3.5" aria-hidden />Practice {r.practice.decision.label}</span>}
        </div>
        <p className="font-medium">{r.next_step}</p>
        {r.reason && <p className="text-sm text-muted-foreground">{r.reason}</p>}
      </div>
      {action}
    </section>
  );
}

/** Decision 012: the signed decision is GO, but the gate refuses it (a required standard isn't covered). */
export function GateRefuses({ reason }: { reason: string }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="inline-flex items-center gap-1 rounded-md bg-nogo-bg px-1.5 py-0.5 text-xs font-semibold text-nogo">Gate refuses</span>
      </TooltipTrigger>
      <TooltipContent className="max-w-80">{reason}</TooltipContent>
    </Tooltip>
  );
}

/** "34/36 checks passed" beside the decision: a high pass rate can still be NO-GO (R15). */
export function PassCount({ r }: { r: AgentDetail["row"] }) {
  if (r.checks_run == null || !r.checks_run) return null;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="text-xs tabular-nums text-muted-foreground">{r.checks_passed}/{r.checks_run} checks passed</span>
      </TooltipTrigger>
      <TooltipContent>One broken blocking rule is enough for a NO-GO</TooltipContent>
    </Tooltip>
  );
}

function Fact({ label, value, tone, onClick }: { label: string; value: string; tone?: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} className="group rounded-lg border p-3 text-left hover:bg-muted/50">
      <div className="flex items-center justify-between text-xs font-medium text-muted-foreground">{label}<ChevronRight className="size-3.5 opacity-0 group-hover:opacity-100" aria-hidden /></div>
      <div className={cn("mt-1 font-semibold", tone)}>{value}</div>
    </button>
  );
}

function Facts({ a }: { a: AgentDetail }) {
  const set = useAgentNav();
  const r = a.row;
  return (
    <div className="grid grid-cols-2 gap-3 @3xl:grid-cols-4">
      <Fact label="Coverage" onClick={() => set({ tab: "traces" })}
            value={a.coverage ? (a.coverage.full ? "Full" : `Limited · ${a.coverage.missing.length} missing`) : "Not checked"}
            tone={a.coverage ? (a.coverage.full ? "text-go" : "text-wait") : "text-muted-foreground"} />
      <Fact label="Rules" onClick={() => set({ tab: "evaluation" })} value={`${r.rules_must} blocking · ${r.rules_reported} reported`} />
      <Fact label="Golden set" onClick={() => set({ tab: "evaluation" })} value={`${a.golden.length} conversations`} />
      <Fact label="Gate" onClick={() => set({ tab: "gate" })} value={r.ci.status}
            tone={{ go: "text-go", nogo: "text-nogo", wait: "text-wait" }[r.ci.tone]} />
    </div>
  );
}

/** What changed since the last approved release (journey step 5; W4's /changes). */
function SinceApproved({ agent }: { agent: string }) {
  const q = useQuery(changesQuery(agent));
  const set = useAgentNav();
  if (q.isPending || q.isError || !q.data) return null;
  const c = q.data;
  return (
    <section className="space-y-2 rounded-lg border p-4" aria-labelledby="since-title">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="since-title" className="text-sm font-semibold">Since the last approved release</h2>
        {c.baseline_id && <Button variant="ghost" size="sm" className="h-7" onClick={() => set({ tab: "runs", release: c.baseline_id!, trial: undefined })}>
          <span className="font-mono text-xs">{c.baseline_id.slice(-6)}</span> <ArrowRight /></Button>}
      </div>
      {c.since_baseline ? <ChangeList changed={c.since_baseline} /> : <p className="text-sm text-muted-foreground">No approved release yet</p>}
    </section>
  );
}

function RecentRuns({ agent, runnable }: { agent: string; runnable: boolean }) {
  const runs = useQuery(agentReleasesQuery(agent, "all"));
  const set = useAgentNav();
  return (
    <section className="space-y-2" aria-labelledby="recent-title">
      <div className="flex items-center justify-between">
        <h2 id="recent-title" className="font-semibold">Latest runs</h2>
        <Button variant="ghost" size="sm" onClick={() => set({ tab: "runs" })}>All runs <ArrowRight /></Button>
      </div>
      <JobsList agent={agent} onOpenRelease={(release) => set({ tab: "runs", release, trial: undefined })} />
      {runs.isPending ? <LoadingRows rows={2} /> : runs.isError ? <ErrorState error={runs.error} retry={runs.refetch} /> : runs.data.length === 0 ? (
        <EmptyState icon={<ListChecks />} title="No runs yet">
          {runnable ? <Button size="sm" className="mt-2" onClick={() => set({ run: true, rerun: undefined })}>Run evaluation</Button> : "Connect its code to run it"}
        </EmptyState>
      ) : (
        <ul className="divide-y rounded-lg border">
          {runs.data.slice(0, 5).map((r) => (
            <li key={r.id}>
              <button type="button" onClick={() => set({ release: r.id, trial: undefined })} className="flex w-full items-center gap-3 px-3 py-2 text-left hover:bg-muted/50 pointer-coarse:min-h-11">
                <DecisionBadge decision={r.decision} />
                <span className="min-w-0 flex-1 truncate text-sm">
                  {r.kind === "real" ? r.model : r.kind === "practice" ? "Practice run" : `Self-test: ${r.broken_on_purpose}`}
                </span>
                {!r.signature_ok && <Badge variant="outline" className="text-nogo">Not verified</Badge>}
                <span className="shrink-0 text-xs text-muted-foreground"><Ago at={r.at} /></span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function BriefCard({ a }: { a: AgentDetail }) {
  const set = useAgentNav();
  const b = a.brief;
  return (
    <section className="h-fit space-y-3 rounded-lg border p-4" aria-labelledby="brief-title">
      <div className="flex items-center justify-between">
        <h2 id="brief-title" className="text-sm font-semibold">Brief</h2>
        <Button variant="ghost" size="sm" className="h-7" onClick={() => set({ brief: true })}>Open <ArrowRight /></Button>
      </div>
      {b ? (
        <>
          {b.purpose && <p className="line-clamp-4 text-sm">{b.purpose}</p>}
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
            <dt className="text-muted-foreground">Tools</dt><dd className="tabular-nums">{b.tools.length}</dd>
            <dt className="text-muted-foreground">Change records</dt><dd className="tabular-nums">{b.tools.filter((t) => t.changes_records).length}</dd>
            <dt className="text-muted-foreground">Open questions</dt><dd className="tabular-nums">{b.questions.length}</dd>
          </dl>
        </>
      ) : (
        <p className="text-sm text-muted-foreground">No AI draft</p>
      )}
    </section>
  );
}
