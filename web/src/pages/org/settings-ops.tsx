// Operations, service targets and cost (UX §13.2; Arch §15.1). Persona: head of engineering.
// Jobs: is evaluation healthy, and if not what can't happen; are targets met (measured, with sample
// sizes); where does the spend go. Every number is read from what EvalGo recorded, never estimated.
import { useQuery } from "@tanstack/react-query";
import { CircleCheck, Download, TriangleAlert } from "lucide-react";
import { costQuery, opsQuery } from "@/api/org";
import { Ago } from "@/components/decision";
import { LoadingRows } from "@/components/states";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";
import { LoadError, money, StatCard } from "./bits";

/* eslint-disable @typescript-eslint/no-explicit-any */
const SLO_LABEL: Record<string, string> = {
  job_completion: "Jobs complete", attestation_verification: "Signatures verify", trace_ingest: "Production spans accepted",
  api_availability: "API answers without server error",
};

export function OperationsSection() {
  const q = useQuery(opsQuery);
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Needs head of engineering or CISO." />;
  const h = q.data.health as any;
  const slo = q.data.slo as any;
  const runners = q.data.runners as any[];
  return (
    <div className="space-y-8">
      {h.status === "ok" ? (
        <p className="flex items-center gap-2 font-medium text-go"><CircleCheck className="size-5" aria-hidden />Evaluation service healthy</p>
      ) : (
        <Alert variant="destructive">
          <TriangleAlert />
          <AlertTitle>Degraded evaluation service</AlertTitle>
          <AlertDescription><ul className="list-disc pl-4">{h.degraded.map((d: string) => <li key={d}>{d}</li>)}</ul></AlertDescription>
        </Alert>
      )}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <StatCard label="Harness worker" value={h.worker.status} tone={h.worker.status === "up" ? "go" : "nogo"} />
        <StatCard label="Jobs queued" value={h.jobs.queued} />
        <StatCard label="Jobs running" value={h.jobs.running} />
        <StatCard label="Failed or timed out, 24 h" value={(h.jobs.last_24h.failed ?? 0) + (h.jobs.last_24h.timed_out ?? 0)}
                  tone={(h.jobs.last_24h.failed ?? 0) + (h.jobs.last_24h.timed_out ?? 0) ? "wait" : undefined} />
        <StatCard label="Results waiting to load" value={h.ingest.waiting_on_disk} tone={h.ingest.waiting_on_disk ? "wait" : undefined} />
        <StatCard label="Signature problems" value={h.ingest.signature_problems} tone={h.ingest.signature_problems ? "nogo" : undefined} />
        <StatCard label="Evaluator errors and integrity issues, 30 d" value={h.evaluator_errors_30d} tone={h.evaluator_errors_30d ? "wait" : undefined} />
        <StatCard label="Notifications failed" value={h.notifications.failed} tone={h.notifications.failed ? "nogo" : undefined} />
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        <div className="rounded-lg border p-4 text-sm">
          <h2 className="mb-1 font-semibold">Production trace intake, 24 h</h2>
          {h.trace_intake.connected ? (
            <p className="tabular-nums">{h.trace_intake.otelcol_receiver_accepted_spans} accepted ·{" "}
              <span className={cn(h.trace_intake.otelcol_receiver_refused_spans && "text-nogo")}>{h.trace_intake.otelcol_receiver_refused_spans} dropped</span>
              {h.trace_intake.last_at && <span className="text-muted-foreground"> · last <Ago at={h.trace_intake.last_at} /></span>}</p>
          ) : <p className="text-muted-foreground">Not connected</p>}
        </div>
        <div className="rounded-lg border p-4 text-sm">
          <h2 className="mb-1 font-semibold">Real-model budget</h2>
          {h.budget ? <p className="tabular-nums">{money(h.budget.left_usd)} left of {money(h.budget.cap_usd)} · {h.budget.model}</p>
            : <p className="text-muted-foreground">No ledger yet</p>}
        </div>
      </div>

      <section className="space-y-2">
        <h2 className="font-semibold">Service targets</h2>
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Target</TableHead><TableHead>Goal</TableHead><TableHead>Measured</TableHead><TableHead>Sample</TableHead><TableHead /></TableRow></TableHeader>
            <TableBody>
              {Object.entries(SLO_LABEL).map(([k, label]) => {
                const s = slo[k];
                return (
                  <TableRow key={k}>
                    <TableCell className="text-sm">{label}</TableCell>
                    <TableCell className="text-sm tabular-nums">{(s.target * 100).toFixed(1)}%</TableCell>
                    <TableCell className="text-sm tabular-nums">{s.measured == null ? "—" : `${(s.measured * 100).toFixed(1)}%`}</TableCell>
                    <TableCell className="text-sm tabular-nums">{s.sample}</TableCell>
                    <TableCell><Badge variant="outline" className={cn(s.verdict === "meets target" && "border-go text-go", s.verdict === "below target" && "border-nogo text-nogo")}>{s.verdict}</Badge></TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
        {Object.keys(slo.decision_latency).length > 0 && (
          <p className="text-sm text-muted-foreground">Time to a result: {Object.entries(slo.decision_latency).map(([k, v]: [string, any]) =>
            `${k} median ${Math.round(v.median_s)} s, slowest 5% ${Math.round(v.p95_s)} s (${v.sample})`).join(" · ")}</p>
        )}
      </section>

      <section className="space-y-2">
        <h2 className="font-semibold">Runners</h2>
        {runners.map((r) => (
          <div key={r.id} className="space-y-1 rounded-lg border p-4 text-sm">
            <div className="flex flex-wrap items-center gap-2"><span className="font-medium">{r.name}</span><Badge variant="outline">{r.kind}</Badge>
              <Badge variant="outline" className={r.status === "up" ? "border-go text-go" : "border-nogo text-nogo"}>{r.status}</Badge></div>
            <p>{r.data_stays}</p><p>{r.leaves}</p><p className="text-muted-foreground">{r.egress}</p>
          </div>
        ))}
      </section>

      <section className="space-y-2">
        <h2 className="font-semibold">Background</h2>
        <ul className="space-y-1 text-sm">
          {Object.entries(h.background).map(([k, v]: [string, any]) => (
            <li key={k} className="flex flex-wrap gap-2"><span className="w-56">{k}</span>
              {v ? <span className={v.ok ? "text-muted-foreground" : "text-nogo"}>{v.ok ? <>ran <Ago at={v.at} /></> : v.error}</span> : <span className="text-muted-foreground">not yet</span>}</li>
          ))}
        </ul>
        {h.unmapped_changes.length > 0 && (
          <p className="text-sm text-wait">Changes with no permission set (refused when sign-in is on): {h.unmapped_changes.join(", ")}</p>
        )}
        <Button size="sm" variant="outline" asChild><a href="/api/ops/metrics"><Download /> Metrics (OpenMetrics)</a></Button>
      </section>
    </div>
  );
}

export function CostSection() {
  const q = useQuery(costQuery);
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Needs head of engineering, release owner, product manager or CISO." />;
  const c = q.data as any;
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <StatCard label="Release tests (real model)" value={money(c.totals.offline_usd)} />
        <StatCard label="Live judging and simulated traffic" value={money(c.totals.live_usd)} />
        <StatCard label="Per evaluated release" value={money(c.totals.per_release_usd)} />
        <StatCard label="Budget left" value={c.budget ? money(c.budget.left_usd) : "—"} />
      </div>
      <div className="overflow-x-auto rounded-lg border">
        <Table>
          <TableHeader><TableRow><TableHead>Agent</TableHead><TableHead>Team</TableHead><TableHead>Release tests</TableHead><TableHead>Real runs</TableHead><TableHead>Per release</TableHead><TableHead>Live</TableHead></TableRow></TableHeader>
          <TableBody>
            {c.agents.map((r: any) => (
              <TableRow key={r.agent}>
                <TableCell className="font-medium">{r.agent}</TableCell><TableCell className="text-sm">{r.team}</TableCell>
                <TableCell className="tabular-nums">{money(r.offline_usd)}</TableCell><TableCell className="tabular-nums">{r.real_runs}</TableCell>
                <TableCell className="tabular-nums">{money(r.per_release_usd)}</TableCell>
                <TableCell className="tabular-nums">{money(r.live_sessions_usd + r.live_judging_usd)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {c.teams.length > 1 && (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Team</TableHead><TableHead>Release tests</TableHead><TableHead>Live</TableHead><TableHead>Real runs</TableHead></TableRow></TableHeader>
            <TableBody>{c.teams.map((t: any) => (
              <TableRow key={t.team}><TableCell>{t.team}</TableCell><TableCell className="tabular-nums">{money(t.offline_usd)}</TableCell>
                <TableCell className="tabular-nums">{money(t.live_usd)}</TableCell><TableCell className="tabular-nums">{t.real_runs}</TableCell></TableRow>
            ))}</TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
