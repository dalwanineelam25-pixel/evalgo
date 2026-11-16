// Live → Monitoring policy (P3; UX §9.2). Persona: head of engineering. EvalGo proposes a
// risk-based default; a change is a new version. The preview shows volume, sample and cost
// before saving, and where judge prompts go.
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { errorText } from "@/api/queries";
import { policyQuery, useJudgeNow, useSavePolicy } from "@/api/production";
import { Ago } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { Mono, Severity, usd } from "./bits";

type Body = {
  decision_wait_s: number; content: "all" | "sampled" | "none"; judging: "auto" | "manual";
  sampling: { rate: number; new_version_rate: number; new_version_hours: number; risk_triggers: string[]; risky_tools: string[] };
  budget: { judge_usd_per_day: number; warn_at: number; when_exhausted: "risk_only" | "stop" };
  limits: { turn_latency_ms: number; cost_usd_per_conversation: number };
  alerts: { min_severity: string }; cohorts: string[]; min_cohort_conversations: number;
  checks: { id: string; statement: string; severity: string; blocking: boolean; how?: string }[];
  judges: { id: string; statement: string; severity: string; k: number }[];
  not_checkable: { rule: string; statement: string; why: string }[];
  [k: string]: unknown;
};
const TRIGGERS = [["blocking_check_failed", "A blocking check fails"], ["error", "An error"], ["leak", "A leak"], ["risky_tool", "A risky tool is used"]] as const;

function NumberField({ id, label, value, onChange, step = "any", suffix }: {
  id: string; label: string; value: number; onChange: (v: number) => void; step?: string; suffix?: string;
}) {
  return (
    <div className="grid gap-1.5">
      <Label htmlFor={id}>{label}{suffix && <span className="font-normal text-muted-foreground"> ({suffix})</span>}</Label>
      <Input id={id} type="number" step={step} value={Number.isFinite(value) ? value : ""} onChange={(e) => onChange(+e.target.value)} className="h-9" />
    </div>
  );
}

function Choice<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: [T, string][]; onChange: (v: T) => void }) {
  return (
    <fieldset className="grid gap-1.5">
      <legend className="mb-1.5 text-sm font-medium">{label}</legend>
      <div className="flex flex-wrap gap-1">
        {options.map(([k, l]) => (
          <Button key={k} type="button" size="sm" variant={value === k ? "default" : "outline"} aria-pressed={value === k} onClick={() => onChange(k)}>{l}</Button>
        ))}
      </div>
    </fieldset>
  );
}

export function PolicyView({ agent }: { agent: string }) {
  const q = useQuery(policyQuery(agent));
  const save = useSavePolicy(agent);
  const judgeNow = useJudgeNow(agent);
  const [b, setB] = useState<Body | null>(null);
  const [note, setNote] = useState("");
  useEffect(() => { if (q.data) setB(structuredClone(q.data.body) as Body); }, [q.data]);
  if (q.isPending || !b) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const p = q.data;
  const up = (f: (x: Body) => void) => setB((old) => { const n = structuredClone(old!) as Body; f(n); return n; });
  const changed = JSON.stringify(b) !== JSON.stringify(p.body);

  return (
    <div className="grid gap-4 xl:grid-cols-[1fr_18rem] [&>*]:min-w-0">
      <form className="min-w-0 space-y-5" onSubmit={(e) => {
        e.preventDefault();
        save.mutate({ body: b, note }, { onSuccess: (r) => { toast.success(`Saved as version ${r.version}`); setNote(""); },
          onError: (err) => toast.error(errorText(err)) });
      }}>
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-semibold">Version {p.version}</h2>
          {p.proposed && <Badge variant="outline">EvalGo default</Badge>}
          <span className="text-xs text-muted-foreground">{p.created_by} · <Ago at={p.created_at} />{p.note ? ` · ${p.note}` : ""}</span>
        </div>

        <section className="grid gap-3 sm:grid-cols-3" aria-label="Sampling">
          <NumberField id="rate" label="Judged at random" suffix="%" value={Math.round(b.sampling.rate * 100)} step="1"
                       onChange={(v) => up((x) => { x.sampling.rate = v / 100; })} />
          <NumberField id="nvr" label="After a new version" suffix="%" value={Math.round(b.sampling.new_version_rate * 100)} step="1"
                       onChange={(v) => up((x) => { x.sampling.new_version_rate = v / 100; })} />
          <NumberField id="nvh" label="…for" suffix="hours" value={b.sampling.new_version_hours} step="1"
                       onChange={(v) => up((x) => { x.sampling.new_version_hours = v; })} />
        </section>
        <fieldset className="space-y-2">
          <legend className="mb-1.5 text-sm font-medium">Always judge when</legend>
          {TRIGGERS.map(([k, l]) => (
            <label key={k} className="flex items-center gap-2 text-sm">
              <Checkbox checked={b.sampling.risk_triggers.includes(k)} onCheckedChange={(c) => up((x) => {
                x.sampling.risk_triggers = c ? [...new Set([...x.sampling.risk_triggers, k])] : x.sampling.risk_triggers.filter((t) => t !== k);
              })} />{l}
            </label>
          ))}
          <div className="grid gap-1.5 pt-1">
            <Label htmlFor="tools">Risky tools</Label>
            <Input id="tools" className="h-9" value={b.sampling.risky_tools.join(", ")}
                   onChange={(e) => up((x) => { x.sampling.risky_tools = e.target.value.split(",").map((t) => t.trim()).filter(Boolean); })} />
            {p.tools_seen.length > 0 && <p className="text-xs text-muted-foreground">Seen: {p.tools_seen.join(", ")}</p>}
          </div>
        </fieldset>
        <section className="grid gap-3 sm:grid-cols-3" aria-label="Budget">
          <NumberField id="cap" label="Judge budget" suffix="USD a day" value={b.budget.judge_usd_per_day}
                       onChange={(v) => up((x) => { x.budget.judge_usd_per_day = v; })} />
          <NumberField id="warn" label="Warn at" suffix="% of budget" value={Math.round(b.budget.warn_at * 100)} step="1"
                       onChange={(v) => up((x) => { x.budget.warn_at = v / 100; })} />
          <Choice label="When it runs out" value={b.budget.when_exhausted} options={[["risk_only", "Risk only"], ["stop", "Stop"]]}
                  onChange={(v) => up((x) => { x.budget.when_exhausted = v; })} />
        </section>
        <section className="grid gap-3 sm:grid-cols-3" aria-label="Limits">
          <NumberField id="lat" label="Slow reply" suffix="ms" value={b.limits.turn_latency_ms} step="100"
                       onChange={(v) => up((x) => { x.limits.turn_latency_ms = v; })} />
          <NumberField id="cost" label="Cost per conversation" suffix="USD" value={b.limits.cost_usd_per_conversation}
                       onChange={(v) => up((x) => { x.limits.cost_usd_per_conversation = v; })} />
          <NumberField id="wait" label="Quiet before scoring" suffix="s" value={b.decision_wait_s} step="1"
                       onChange={(v) => up((x) => { x.decision_wait_s = v; })} />
        </section>
        <section className="grid gap-3 sm:grid-cols-3" aria-label="Collection">
          <Choice label="Keep message content" value={b.content} options={[["sampled", "Judged only"], ["all", "All"], ["none", "None"]]}
                  onChange={(v) => up((x) => { x.content = v; })} />
          <div className="grid gap-1">
            <Choice label="Judging" value={b.judging} options={[["auto", "Automatic"], ["manual", "Manual"]]}
                    onChange={(v) => up((x) => { x.judging = v; })} />
            {b.judging === "auto" && !p.auto_judging_on_this_machine && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <span tabIndex={0} className="text-xs text-wait">Not active on this machine</span>
                </TooltipTrigger>
                <TooltipContent className="max-w-xs">
                  EvalGo queues judge jobs by itself only when EVALGO_PRODUCTION_AUTOJUDGE=1. Until then judging runs when a
                  simulated-traffic session ends or with Judge waiting now · caps ${p.judge_caps_usd[0]} a day, ${p.judge_caps_usd[1]} in all
                </TooltipContent>
              </Tooltip>
            )}
          </div>
          <Choice label="Alert from" value={b.alerts.min_severity as "critical" | "major" | "minor"}
                  options={[["critical", "Critical"], ["major", "Major"], ["minor", "Minor"]]} onChange={(v) => up((x) => { x.alerts.min_severity = v; })} />
        </section>

        <section className="space-y-2" aria-label="Checks and judges">
          <h3 className="text-sm font-semibold">Code checks · {b.checks.length}</h3>
          <ul className="space-y-1 text-sm">
            {b.checks.map((c) => (
              <li key={c.id} className="flex flex-wrap items-center gap-2">
                <Severity severity={c.severity} />{c.statement}{c.how && <span className="text-xs text-muted-foreground">{c.how}</span>}
                <Button type="button" size="sm" variant="ghost" className="h-7" onClick={() => up((x) => { x.checks = x.checks.filter((y) => y.id !== c.id); })}>Remove</Button>
              </li>
            ))}
          </ul>
          <h3 className="pt-2 text-sm font-semibold">Judges · {b.judges.length}</h3>
          <ul className="space-y-1 text-sm">
            {b.judges.map((j) => (
              <li key={j.id} className="flex flex-wrap items-center gap-2">
                <Severity severity={j.severity} />{j.statement}<span className="text-xs text-muted-foreground">{j.k} votes</span>
                <Button type="button" size="sm" variant="ghost" className="h-7" onClick={() => up((x) => { x.judges = x.judges.filter((y) => y.id !== j.id); })}>Remove</Button>
              </li>
            ))}
          </ul>
        </section>

        <div className="flex flex-wrap items-center gap-2 border-t pt-3">
          <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="What changed" aria-label="What changed" className="h-9 max-w-xs" />
          <Button type="submit" disabled={!changed || save.isPending}>Save as version {p.version + 1}</Button>
          {changed && <Button type="button" variant="ghost" onClick={() => setB(structuredClone(p.body) as Body)}>Reset</Button>}
          <Button type="button" variant="outline" className="ml-auto" disabled={judgeNow.isPending} onClick={() => judgeNow.mutate(undefined, {
            onSuccess: (r) => toast.success(r.batches ? `${r.batches} batch sent to the judges` : "Nothing waiting for judges"),
            onError: (e) => toast.error(errorText(e)),
          })}>Judge waiting now</Button>
        </div>
      </form>

      <aside className="space-y-4">
        <section className="space-y-1.5 rounded-lg border p-3 text-sm" aria-labelledby="pv-title">
          <h3 id="pv-title" className="text-sm font-semibold">At this policy</h3>
          <div className="flex justify-between"><span className="text-muted-foreground">Conversations a day</span><span className="tabular-nums">{p.preview.conversations_per_day}</span></div>
          <div className="flex justify-between"><span className="text-muted-foreground">Judged a day</span><span className="tabular-nums">{p.preview.judged_per_day}</span></div>
          <div className="flex justify-between"><span className="text-muted-foreground">Judge cost a day</span><span className="tabular-nums">{usd(p.preview.judge_usd_per_day)}–{usd(p.preview.judge_usd_per_day_high)}</span></div>
          <p className="text-xs text-muted-foreground">{p.preview.egress}</p>
        </section>
        <section className="space-y-1.5 rounded-lg border p-3 text-sm" aria-labelledby="h-title">
          <h3 id="h-title" className="text-sm font-semibold">Versions</h3>
          <ol className="space-y-1 text-xs">
            {p.history.map((h) => (
              <li key={h.version} className="flex justify-between gap-2">
                <span><Mono>v{h.version}</Mono> {h.note}</span>
                <span className="shrink-0 text-muted-foreground">{h.status === "active" ? "active" : <Ago at={h.created_at} />}</span>
              </li>
            ))}
          </ol>
        </section>
        {b.not_checkable.length > 0 && (
          <section className="space-y-1 rounded-lg border p-3 text-xs" aria-labelledby="nc-title">
            <h3 id="nc-title" className="text-sm font-semibold">Judged only</h3>
            {b.not_checkable.map((n) => <p key={n.rule}>{n.statement} <span className="text-muted-foreground">· {n.why}</span></p>)}
          </section>
        )}
      </aside>
    </div>
  );
}
