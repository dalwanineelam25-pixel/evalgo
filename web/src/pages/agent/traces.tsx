// Traces: what EvalGo can see of the agent (the Integration Spec check, the fix for the
// team's coding assistant, re-check after the merge), then every test conversation, newest
// first; a row opens its trace in the drawer (Langfuse's traces table). Persona: engineer.
import { useQuery } from "@tanstack/react-query";
import { CircleCheck, CircleMinus, CircleX, FlaskConical, Search, Waypoints } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { AgentDetail } from "@/api/gen/types.gen";
import { agentQuery, errorText, jobsQuery, useStartJob } from "@/api/queries";
import { tracesQuery } from "@/api/ux";
import { Ago, OutcomeText } from "@/components/decision";
import { CopyButton, EmptyState, ErrorState, LoadingRows, TechnicalView } from "@/components/states";
import { ms } from "@/components/trace-view";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ObservedCoverage, SkillLink, SourceMapping } from "@/components/understand";
import { cn } from "@/lib/utils";
import { agentRoute, traceKey, useAgentNav } from "./nav";

export function TracesTab({ agent }: { agent: string }) {
  const q = useQuery(agentQuery(agent));
  return (
    <div className="space-y-6">
      {q.isPending ? <LoadingRows rows={2} /> : q.isError ? <ErrorState error={q.error} retry={q.refetch} /> : <Coverage a={q.data} />}
      <div className="grid gap-4 @4xl:grid-cols-2">
        <ObservedCoverage agent={agent} />
        <SourceMapping agent={agent} />
      </div>
      <TraceTable agent={agent} />
    </div>
  );
}

/** Re-run `evalgo verify` in the sandbox: after the tracing PR is merged, or the first time. */
export function RecheckButton({ agent, first = false, variant = "outline" }: { agent: string; first?: boolean; variant?: "outline" | "default" }) {
  const start = useStartJob();
  const jobs = useQuery(jobsQuery(agent));
  // A re-check of an agent connected from its own repository re-reads a newer commit: a connect job.
  const running = jobs.data?.some((j) => (j.kind === "verify" || j.kind === "connect") && j.active);
  return (
    <Button variant={variant} disabled={start.isPending || running}
            onClick={() => start.mutate({ kind: "verify", agent }, {
              onSuccess: () => toast.success("Checking"),
              onError: (e) => toast.error(`Not started: ${errorText(e)}`),
            })}>
      {running ? "Checking…" : first ? "Check what EvalGo can see" : "Re-check"}
    </Button>
  );
}

export function Coverage({ a, compact = false }: { a: AgentDetail; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  const c = a.coverage;
  if (!c) {
    return (
      <EmptyState icon={<Waypoints />} title="Not checked">
        {a.row.runnable ? <div className="mt-2"><RecheckButton agent={a.row.name} first variant="default" /></div> : "No code connected"}
      </EmptyState>
    );
  }
  const met = c.other.filter((m) => m.status.startsWith("met"));
  return (
    <section className="space-y-3 rounded-lg border p-4" aria-labelledby="coverage-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="coverage-title" className="font-semibold">What EvalGo can see</h2>
        <Badge variant="outline" className={c.full ? "text-go" : "text-wait"}>{c.full ? "Full coverage" : "Limited coverage"}</Badge>
        <span className="text-xs tabular-nums text-muted-foreground">{met.length}/{c.missing.length + c.other.length} · <Ago at={c.checked_at} /></span>
      </div>
      {c.missing.length > 0 && (
        <ul className="space-y-1.5">
          {c.missing.map((m) => (
            <li key={m.code} className="flex gap-2 text-sm">
              <CircleX className="mt-0.5 size-4 shrink-0 text-wait" aria-label="Missing" />
              <div className="min-w-0"><p className="font-medium">{m.title}</p>{!compact && <p className="text-xs text-muted-foreground">{m.detail}</p>}</div>
            </li>
          ))}
        </ul>
      )}
      {!compact && c.other.length > 0 && (
        <div>
          <Button variant="ghost" size="sm" className="-ml-2 h-7 text-muted-foreground" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
            {open ? "Hide" : "Show"} {c.other.length} met or not applicable
          </Button>
          {open && (
            <ul className="mt-1 space-y-1.5">
              {c.other.map((m) => (
                <li key={m.code} className="flex gap-2 text-sm">
                  {m.status.startsWith("met") ? <CircleCheck className="mt-0.5 size-4 shrink-0 text-go" aria-label="Met" /> : <CircleMinus className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-label="Not applicable" />}
                  <span className={cn(!m.status.startsWith("met") && "text-muted-foreground")}>{m.title}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2 border-t pt-3">
        {c.fixes.length > 0 && <CopyButton text={c.prompt} label="Copy fix for your coding assistant" className="h-9 border" />}
        <SkillLink />
        <RecheckButton agent={a.row.name} />
      </div>
      {!compact && c.fixes.length > 0 && <TechnicalView label={`Gap brief · ${c.fixes.length} fixes`} data={c.brief} />}
    </section>
  );
}

const SHOW = [["all", "All"], ["failed", "Failed"], ["stopped", "Stopped early"]] as const;

function TraceTable({ agent }: { agent: string }) {
  const { show, tq, trace } = agentRoute.useSearch();
  const set = useAgentNav();
  const [kind, setKind] = useState<"all" | "real" | "practice">("all");
  const q = useQuery(tracesQuery(agent, kind, show, tq));
  return (
    <section className="space-y-3" aria-labelledby="traces-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="traces-title" className="font-semibold">Conversations {q.data && <span className="font-normal tabular-nums text-muted-foreground">{q.data.total}</span>}</h2>
        <Tabs value={show} onValueChange={(v) => set({ show: v as typeof show }, true)}>
          <TabsList>{SHOW.map(([k, l]) => <TabsTrigger key={k} value={k}>{l}</TabsTrigger>)}</TabsList>
        </Tabs>
        <Tabs value={kind} onValueChange={(v) => setKind(v as typeof kind)}>
          <TabsList><TabsTrigger value="all">Any run</TabsTrigger><TabsTrigger value="real">Real model</TabsTrigger><TabsTrigger value="practice">Practice</TabsTrigger></TabsList>
        </Tabs>
        <div className="relative ml-auto w-full sm:w-52">
          <Search className="absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={tq} onChange={(e) => set({ tq: e.target.value }, true)} placeholder="S1-3, run ID" aria-label="Filter conversations" className="h-8 pl-8" />
        </div>
      </div>
      {q.isPending ? <LoadingRows /> : q.isError ? <ErrorState error={q.error} retry={q.refetch} /> : q.data.rows.length === 0 ? (
        <EmptyState icon={<Waypoints />} title={q.data.releases ? "None match" : "No conversations yet"}>
          {q.data.releases > 0 && <Button size="sm" variant="outline" className="mt-2" onClick={() => set({ show: "all", tq: "" }, true)}>Show all</Button>}
        </EmptyState>
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Conversation</TableHead><TableHead>Outcome</TableHead><TableHead className="hidden md:table-cell">Run</TableHead>
                <TableHead className="hidden text-right sm:table-cell">Spans · calls</TableHead><TableHead className="hidden text-right md:table-cell">Time</TableHead>
                <TableHead className="hidden text-right lg:table-cell">Cost</TableHead><TableHead className="text-right">When</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {q.data.rows.map((r) => {
                const key = traceKey(r.release_id, r.trial_id);
                return (
                  <TableRow key={key} tabIndex={0} data-state={trace === key ? "selected" : undefined} className="cursor-pointer"
                            onClick={() => set({ trace: key })} onKeyDown={(e) => e.key === "Enter" && set({ trace: key })}>
                    <TableCell><span className="font-mono text-xs">{r.trial_id}</span></TableCell>
                    <TableCell className="whitespace-normal">
                      {r.outcome ? <OutcomeText label={r.outcome.label} tone={r.outcome.tone} className="text-sm" /> : <span className="text-sm text-muted-foreground">Totals only</span>}
                      {r.stopped && <Badge variant="outline" className="ml-1.5 text-wait">Stopped</Badge>}
                    </TableCell>
                    <TableCell className="hidden md:table-cell">
                      <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                        {r.kind === "practice" && <FlaskConical className="size-3.5" aria-label="Practice run" />}
                        {r.kind === "selftest" ? "Self-test" : r.decision.label}<span className="font-mono">· {r.release_id.slice(-6)}</span>
                      </span>
                    </TableCell>
                    <TableCell className="hidden text-right text-sm tabular-nums text-muted-foreground sm:table-cell">{r.instrumented ? r.spans : "—"} · {r.model_calls}</TableCell>
                    <TableCell className="hidden text-right text-sm tabular-nums text-muted-foreground md:table-cell">{r.duration_ms ? ms(r.duration_ms) : "—"}</TableCell>
                    <TableCell className="hidden text-right text-sm tabular-nums text-muted-foreground lg:table-cell">{r.cost_usd != null ? `$${r.cost_usd.toFixed(4)}` : "—"}</TableCell>
                    <TableCell className="text-right text-xs text-muted-foreground"><Ago at={r.at} /></TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}
