// Live → Overview: which checks ran and triggered, which judges fired, the trend and drift
// against the baseline, the versions seen, and the protection state (UX §9.1, §9.3).
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, CircleAlert, CircleCheck, CircleMinus, Info, ShieldCheck, TrendingUp } from "lucide-react";
import type { ProductionHome } from "@/api/gen/types.gen";
import { findingsQuery } from "@/api/production";
import { Button } from "@/components/ui/button";
import { Ago } from "@/components/decision";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { useAgentNav } from "@/pages/agent/nav";
import { BlockingRule, Mono, pct, RateText, Severity, usd } from "./bits";
import { FindingTable } from "./findings";

/** The worst open alerts first, so acting on one is a click from the Live tab (Step 2f D8). */
function TopAlerts({ agent, open }: { agent: string; open: number }) {
  const set = useAgentNav();
  const q = useQuery(findingsQuery(agent, "open"));
  if (!q.data?.length) return null;
  const rank = (sev: string) => ({ critical: 0, major: 1, minor: 2 }[sev] ?? 3);
  const worst = [...q.data].sort((a, b) => rank(a.severity) - rank(b.severity) || b.count - a.count).slice(0, 3);
  return (
    <section className="space-y-2" aria-labelledby="alerts-title">
      <div className="flex items-center justify-between gap-2">
        <h2 id="alerts-title" className="font-semibold">Open alerts <span className="font-normal tabular-nums text-muted-foreground">{open}</span></h2>
        {open > worst.length && <Button variant="ghost" size="sm" className="h-7" onClick={() => set({ lview: "findings", finding: undefined }, true)}>All alerts <ArrowRight /></Button>}
      </div>
      <FindingTable rows={worst} onOpen={(id) => set({ lview: "findings", finding: String(id) })} />
    </section>
  );
}

type Drift = {
  enough: boolean; baseline_n: number; current_n: number; min_n: number; baseline_version?: string | null;
  signals: { metric: string; direction: string; psi?: number; baseline?: unknown; current?: unknown }[];
  explanations: { cause: string; detail: string }[];
};

export function Overview({ d, agent }: { d: ProductionHome; agent: string }) {
  const set = useAgentNav();
  const blocking = d.checks.filter((c) => c.blocking || c.kind === "code");
  const monitors = d.checks.filter((c) => !c.blocking && c.kind === "monitor");
  return (
    <div className="grid gap-4 xl:grid-cols-[1fr_18rem] [&>*]:min-w-0">
      <div className="min-w-0 space-y-4">
        {d.findings.open > 0 && <TopAlerts agent={agent} open={d.findings.open} />}
        <section className="space-y-2" aria-labelledby="checks-title">
          <h2 id="checks-title" className="font-semibold">Checks <span className="font-normal text-muted-foreground">every conversation</span></h2>
          <CheckTable rows={[...blocking, ...monitors]} onOpen={(id) => set({ lview: "conversations", finding: undefined, item: id })} />
          {d.not_checkable.length > 0 && (
            <ul className="space-y-1 text-sm">
              {d.not_checkable.map((n) => (
                <li key={n.rule} className="flex gap-2 text-muted-foreground">
                  <CircleMinus className="mt-0.5 size-4 shrink-0" aria-hidden />
                  <span><span className="text-foreground">{n.statement}</span> · can't check in production: {n.why}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
        <section className="space-y-2" aria-labelledby="judges-title">
          <h2 id="judges-title" className="font-semibold">Judges <span className="font-normal text-muted-foreground">on a sample</span></h2>
          <div className="rounded-lg border">
            <Table>
              <TableHeader><TableRow>
                <TableHead>Judge</TableHead><TableHead className="text-right">Fired</TableHead><TableHead className="text-right">Failed</TableHead>
                <TableHead className="hidden text-right sm:table-cell">Unsure</TableHead><TableHead className="hidden text-right md:table-cell">Cost</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {d.judges.map((j) => (
                  <TableRow key={j.id}>
                    <TableCell className="whitespace-normal">
                      <div className="text-sm">{j.statement}</div>
                      <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                        <Severity severity={j.severity} />
                        <Tooltip><TooltipTrigger asChild><span tabIndex={0}>{j.trusted ? "Tested" : "Not tested"}</span></TooltipTrigger>
                          <TooltipContent>{j.trusted ? "Calibrated in the Library" : "Not calibrated: treat a fail as a lead, not a fact"}</TooltipContent></Tooltip>
                        <Mono>{j.version}</Mono>
                      </div>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{j.fired}</TableCell>
                    <TableCell className={cn("text-right tabular-nums", j.failed && "font-semibold text-nogo")}>{j.failed}</TableCell>
                    <TableCell className={cn("hidden text-right tabular-nums sm:table-cell", j.needs_review && "text-review")}>{j.needs_review}</TableCell>
                    <TableCell className="hidden text-right tabular-nums md:table-cell">{usd(j.cost_usd)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </section>
        <Trend d={d} />
      </div>
      <aside className="space-y-4">
        {d.ground_truth && d.ground_truth.violations > 0 && (
          <section className="space-y-1 rounded-lg border p-3 text-sm" aria-labelledby="gt-title">
            <Tooltip>
              <TooltipTrigger asChild>
                <h2 id="gt-title" tabIndex={0} className="text-sm font-semibold">Monitoring caught</h2>
              </TooltipTrigger>
              <TooltipContent className="max-w-xs">Simulated traffic only: the sandbox's own view of each conversation, against what production monitoring flagged</TooltipContent>
            </Tooltip>
            <p className={cn("tabular-nums", d.ground_truth.caught < d.ground_truth.violations ? "text-wait" : "text-go")}>
              {d.ground_truth.caught} of {d.ground_truth.violations} rule violations
            </p>
          </section>
        )}
        <DriftCard drift={d.drift as unknown as Drift} />
        <Cohorts d={d} />
        <section className="space-y-2 rounded-lg border p-3" aria-labelledby="versions-title">
          <h2 id="versions-title" className="text-sm font-semibold">Versions</h2>
          <ul className="space-y-1.5 text-sm">
            {d.versions.map((v) => (
              <li key={v.version} className="flex items-center justify-between gap-2">
                <Mono>{v.version}</Mono>
                <span className="tabular-nums text-muted-foreground"><RateText k={v.failed} n={v.conversations} /> failed</span>
              </li>
            ))}
          </ul>
        </section>
        <section className="space-y-1.5 rounded-lg border p-3 text-sm" aria-labelledby="protect-title">
          <h2 id="protect-title" className="flex items-center gap-1.5 text-sm font-semibold"><ShieldCheck className="size-4" aria-hidden /> Protection</h2>
          <Fact label="Release gate" value={d.protection.release_gate} />
          <Fact label="Pre-action guard" value={d.protection.observed_not_blocked ? "Observed, not blocked" : d.protection.guard}
                tone={d.protection.guard === "Enforced" ? "text-go" : d.protection.guard === "Off" ? undefined : "text-wait"} />
          <Fact label="Containment" value={d.protection.containment} />
          <button type="button" className="text-xs text-muted-foreground underline-offset-2 hover:underline" onClick={() => set({ lview: "safeguards" })}>Safeguards</button>
        </section>
        <section className="space-y-1.5 rounded-lg border p-3 text-sm" aria-labelledby="intake-title">
          <h2 id="intake-title" className="text-sm font-semibold">Intake</h2>
          <Fact label="Last received" value={<Ago at={d.intake.last_at} />} />
          <Fact label="Spans in 24 h" value={`${d.intake.accepted}`} />
          <Fact label="Rejected" value={`${d.intake.rejected}`} tone={d.intake.rejected ? "text-wait" : undefined} />
          {d.intake.last_problem && <p className="text-xs text-wait">{d.intake.last_problem.note}</p>}
          <Fact label="Judge budget today" value={`${usd(d.judge_budget.spent_today_usd)} of ${usd(d.judge_budget.cap_usd)}`}
                tone={d.judge_budget.near_cap ? "text-wait" : undefined} />
          {d.judge_budget.degraded.map((x) => <p key={x} className="text-xs text-wait">Monitoring degraded · {x}</p>)}
          <Fact label="Content kept" value={`${d.content_kept} of ${d.scored}`} />
          <Fact label="Policy" value={`v${d.policy.version}${d.policy.proposed ? " · EvalGo default" : ""} · ${pct(d.policy.rate)} random + risk`} />
        </section>
      </aside>
    </div>
  );
}

function Fact({ label, value, tone }: { label: string; value: React.ReactNode; tone?: string }) {
  return <div className="flex justify-between gap-2"><span className="text-muted-foreground">{label}</span><span className={cn("text-right", tone)}>{value}</span></div>;
}

function CheckTable({ rows }: { rows: ProductionHome["checks"]; onOpen: (id: string) => void }) {
  const set = useAgentNav();
  return (
    <div className="rounded-lg border">
      <Table>
        <TableHeader><TableRow>
          <TableHead>Check</TableHead><TableHead className="text-right">Triggered</TableHead>
          <TableHead className="hidden text-right sm:table-cell">Checked</TableHead><TableHead className="hidden text-right md:table-cell">Can't check</TableHead>
        </TableRow></TableHeader>
        <TableBody>
          {rows.map((c) => (
            <TableRow key={c.id} className={cn(c.triggered && "cursor-pointer")} tabIndex={c.triggered ? 0 : undefined}
                      onClick={() => c.triggered && set({ lview: "findings" })}>
              <TableCell className="whitespace-normal">
                <div className="flex items-start gap-2">
                  {c.id === "prod.model" ? <Info className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-label="A note, not a failure" />
                    : c.triggered ? <CircleAlert className="mt-0.5 size-4 shrink-0 text-nogo" aria-label="Triggered" />
                      : <CircleCheck className="mt-0.5 size-4 shrink-0 text-go" aria-label="Not triggered" />}
                  <div className="min-w-0">
                    <div className="text-sm">{c.statement}</div>
                    <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                      {c.blocking && <BlockingRule />}
                      <Severity severity={c.severity} />
                      {c.how && <span>{c.how}</span>}
                    </div>
                  </div>
                </div>
              </TableCell>
              <TableCell className={cn("text-right tabular-nums", c.triggered && c.id !== "prod.model" && "font-semibold text-nogo")}>{c.triggered}</TableCell>
              <TableCell className="hidden text-right tabular-nums sm:table-cell">{c.checked}</TableCell>
              <TableCell className={cn("hidden text-right tabular-nums md:table-cell", c.incomplete && "text-wait")}>{c.incomplete}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function Trend({ d }: { d: ProductionHome }) {
  const max = Math.max(1, ...d.trend.map((b) => b.conversations));
  return (
    <section className="space-y-2" aria-labelledby="trend-title">
      <h2 id="trend-title" className="flex items-center gap-1.5 font-semibold"><TrendingUp className="size-4" aria-hidden /> Trend</h2>
      <div className="flex h-28 items-end gap-1 rounded-lg border p-3" role="img"
           aria-label={`Conversations and failures over ${d.hours} hours`}>
        {d.trend.map((b) => (
          <Tooltip key={b.start}>
            <TooltipTrigger asChild>
              <div tabIndex={0} className="flex h-full flex-1 flex-col justify-end">
                <div className="w-full rounded-t-sm bg-nogo" style={{ height: `${(b.failed / max) * 100}%` }} />
                <div className="w-full bg-muted-foreground/30" style={{ height: `${((b.conversations - b.failed) / max) * 100}%` }} />
              </div>
            </TooltipTrigger>
            <TooltipContent>{new Date(b.start * 1000).toLocaleString()} · {b.conversations} conversations · {b.failed} with a failure · {usd(b.cost_usd)}</TooltipContent>
          </Tooltip>
        ))}
      </div>
    </section>
  );
}

function DriftCard({ drift }: { drift: Drift }) {
  return (
    <section className="space-y-2 rounded-lg border p-3 text-sm" aria-labelledby="drift-title">
      <h2 id="drift-title" className="text-sm font-semibold">Against the baseline</h2>
      <p className="text-xs text-muted-foreground">
        {drift.baseline_version ? <>Baseline <Mono>{drift.baseline_version}</Mono></> : "Earlier half against later half"}
      </p>
      {!drift.enough ? (
        <p className="text-wait">Insufficient data · {drift.baseline_n} and {drift.current_n} of {drift.min_n} needed</p>
      ) : drift.signals.length === 0 ? (
        <p className="text-go">No change</p>
      ) : (
        <>
          <ul className="space-y-1">
            {drift.signals.map((s, i) => (
              <li key={i} className="text-nogo">{s.metric} {s.direction}{s.psi != null ? ` (PSI ${s.psi})` : ""}</li>
            ))}
          </ul>
          <ul className="space-y-1 text-xs">
            {drift.explanations.map((e, i) => <li key={i}><span className="font-medium">{e.cause}</span> · {e.detail}</li>)}
          </ul>
        </>
      )}
    </section>
  );
}

function Cohorts({ d }: { d: ProductionHome }) {
  const shown = d.cohorts.filter((c) => c.groups.length > 1 || c.groups.some((g) => g.value !== "not reported"));
  if (!shown.length) return null;
  return (
    <section className="space-y-2 rounded-lg border p-3 text-sm" aria-labelledby="cohort-title">
      <h2 id="cohort-title" className="text-sm font-semibold">Cohorts · failure rate</h2>
      {shown.map((c) => (
        <div key={c.key} className="space-y-1">
          <div className="text-xs text-muted-foreground">{c.key.replace("app.", "")}</div>
          <ul className="space-y-0.5">
            {c.groups.map((g) => (
              <li key={g.value} className="flex justify-between gap-2">
                <span className="min-w-0 truncate">{g.value}</span>
                <span className={cn("shrink-0 tabular-nums", !g.enough && "text-muted-foreground")}>
                  {g.enough ? <RateText k={g.k} n={g.n} ci={g.ci} /> : `Insufficient data · ${g.n}`}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}
