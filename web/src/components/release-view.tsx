// A release result: the decision, what to do next, then why, in layers (UX §7.3–7.4).
// Used as a full page and inside the agent workspace's side panel. Findings carry their
// actions (open the trial, disagree / keep as a regression test) right where they are.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Download, FileText, MessageSquareWarning, RotateCcw, ShieldAlert, ShieldCheck, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { Problem, ReleaseDetail } from "@/api/gen/types.gen";
import { errorText, releaseQuery, useFeedback } from "@/api/queries";
import { Ago, DecisionBadge, fullTime, OutcomeText, PracticeBadge } from "@/components/decision";
import { CopyText, ErrorState, LoadingRows, TechnicalView } from "@/components/states";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { ReleaseCompare } from "@/components/release-compare";
import { ReleaseDecisions } from "@/components/release-decisions";
import { ReleaseExports } from "@/components/release-exports";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

export function ReleaseView({ id, onOpenTrial }: { id: string; onOpenTrial: (trialId: string) => void }) {
  const q = useQuery(releaseQuery(id));
  if (q.isPending) return <LoadingRows rows={6} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const r = q.data;
  return (
    <div className="space-y-6">
      <Summary r={r} onOpenTrial={onOpenTrial} />
      <ReleaseDecisions releaseId={id} />
      <Tabs defaultValue="findings">
        <TabsList>
          <TabsTrigger value="findings">Findings</TabsTrigger>
          <TabsTrigger value="changes">What changed</TabsTrigger>
          <TabsTrigger value="export">Export</TabsTrigger>
        </TabsList>
        <TabsContent value="changes" className="pt-3"><ReleaseCompare releaseId={id} /></TabsContent>
        <TabsContent value="export" className="pt-3"><ReleaseExports releaseId={id} /></TabsContent>
        <TabsContent value="findings" className="space-y-8 pt-3">
      {(r.problems.length > 0 || r.issues.length > 0) && <Findings r={r} onOpenTrial={onOpenTrial} />}
      <CriticalRules r={r} />
      <Trials r={r} onOpenTrial={onOpenTrial} />
      {r.feedback.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-lg font-semibold">Feedback on this result</h2>
          <ul className="space-y-2 text-sm">
            {r.feedback.map((f, i) => (
              <li key={i} className="rounded-md border p-3">
                <b>{f.kind === "false_positive" ? "False positive" : "Keep as a regression test"}</b> · {f.statement}
                {f.note && <p className="text-muted-foreground">“{f.note}”</p>}
                <p className="text-xs text-muted-foreground">{f.by} · <Ago at={f.at} /></p>
              </li>
            ))}
          </ul>
        </section>
      )}
      <TechnicalView label="Technical view: the signed decision (in-toto Statement)" data={r.statement} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

function Summary({ r, onOpenTrial }: { r: ReleaseDetail; onOpenTrial: (t: string) => void }) {
  return (
    <section className="space-y-4 rounded-xl border p-5">
      <div className="flex flex-wrap items-center gap-2">
        <DecisionBadge decision={r.decision} size="lg" />
        {r.gate_refuses && <span className="rounded-md bg-nogo-bg px-1.5 py-0.5 text-xs font-semibold text-nogo">Gate refuses</span>}
        {r.kind === "practice" && <PracticeBadge />}
        {r.kind === "selftest" && <Badge variant="outline">Self-test of EvalGo</Badge>}
      </div>
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">
          {r.kind === "practice" ? `Practice result: ${r.decision.label}` : r.kind === "selftest" ? "Self-test: a deliberately broken build"
            : r.superseded_by ? "Replaced by a newer run" : r.gate_refuses ? "No longer clears a release" : r.decision.sentence}
        </h1>
        {r.explanation && <p className="text-muted-foreground">{r.explanation}</p>}
        {r.gate_refuses && (
          <p className="text-nogo">
            {r.gate_refuses}{" "}
            {r.superseded_by && (
              <Link to="/agents/$name" params={{ name: r.agent }} search={{ tab: "runs", release: r.superseded_by }}
                    className="font-medium underline underline-offset-4">Open the newer run</Link>
            )}
          </p>
        )}
        {r.kind === "real" && r.decision.code === "GO" && !r.gate_refuses && r.limited_coverage && (
          <p className="text-muted-foreground">Within what EvalGo can see: this agent has limited coverage.</p>
        )}
      </div>
      <p className="text-sm text-muted-foreground">
        <Link to="/agents/$name" params={{ name: r.agent }} className="underline underline-offset-4">{r.agent}</Link>
        {" · "}<span title={fullTime(r.created_at)}>{fullTime(r.created_at)}</span>
        {" · "}{r.kind === "real" ? `real model ${r.model}${r.cost_usd != null ? `, cost $${r.cost_usd.toFixed(3)}` : ""}` : "pre-written model replies, no cost"}
        {" · "}rules {r.package_id} v{r.package_version}
      </p>
      <p className="flex items-center gap-1.5 text-sm">
        {r.signature_ok
          ? <><ShieldCheck className="size-4 text-go" aria-hidden /><span className="font-medium text-go">Signature verified</span><span className="text-muted-foreground">· signed and tied to build {r.digest.slice(0, 19)}…</span></>
          : <><ShieldAlert className="size-4 text-nogo" aria-hidden /><span className="font-medium text-nogo">Signature not verified</span><span className="text-muted-foreground">· {r.signature_note}. It never counts as GO.</span></>}
      </p>
      {r.steps.length > 0 && (
        <div className="space-y-2">
          <h2 className="font-semibold">What to do next</h2>
          <ol className="list-decimal space-y-3 pl-5">
            {r.steps.map((s, i) => (
              <li key={i} className="space-y-1.5">
                <p>{s.text}</p>
                {s.command && <CopyText text={s.command} />}
                {s.trial && <Button size="sm" variant="outline" onClick={() => onOpenTrial(s.trial!)}>Open trial {s.trial}</Button>}
                {s.goto === "inbox" && <Button size="sm" variant="outline" asChild><Link to="/inbox">Open the Inbox</Link></Button>}
              </li>
            ))}
          </ol>
        </div>
      )}
      <div className="flex flex-wrap gap-2 border-t pt-4">
        <Button variant="outline" asChild>
          <a href={`/releases/${r.id}/evidence.zip`} download onClick={() => toast.info(`Downloading evalgo-${r.agent}-${r.id}.zip`)}><Download /> Download evidence pack</a>
        </Button>
        <Button variant="ghost" asChild>
          <a href={`/releases/${r.id}/summary`} target="_blank" rel="noreferrer"><FileText /> Printable summary</a>
        </Button>
        {r.kind !== "selftest" && (
          <Button variant="ghost" asChild>
            <Link to="/agents/$name" params={{ name: r.agent }} search={{ tab: "runs", run: true, rerun: r.id }}><RotateCcw /> Re-run</Link>
          </Button>
        )}
      </div>
    </section>
  );
}

function Findings({ r, onOpenTrial }: { r: ReleaseDetail; onOpenTrial: (t: string) => void }) {
  const [disagree, setDisagree] = useState<Problem | null>(null);
  return (
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">Why</h2>
      {r.problems.map((p, i) => (
        <article key={i} className={`space-y-2 rounded-lg border-l-4 border bg-card p-4 ${p.tone === "nogo" ? "border-l-nogo" : p.tone === "review" ? "border-l-review" : "border-l-wait"}`}>
          <div className="flex flex-wrap items-center gap-2">
            <OutcomeText label={p.label} tone={p.tone} />
            <span className="text-sm text-muted-foreground">in {p.count} of {p.of} trials of scenario {p.scenario}</span>
            {p.advisory && <Badge variant="outline">{p.outcome === "NEEDS_REVIEW" ? "advisory: can't cause a NO-GO, but an unsure judge needs a person" : "advisory: can't cause a NO-GO by itself"}</Badge>}
          </div>
          <p className="font-medium">{p.statement}</p>
          {p.why && <p className="text-sm text-muted-foreground">{p.why}</p>}
          <div className="flex flex-wrap items-center gap-2">
            {p.trials.slice(0, 6).map((t) => <Button key={t} size="sm" variant="outline" onClick={() => onOpenTrial(t)}>Open {t}</Button>)}
            {p.trials.length > 6 && <span className="text-sm text-muted-foreground">and {p.trials.length - 6} more</span>}
            <Button size="sm" variant="ghost" onClick={() => setDisagree(p)}><MessageSquareWarning /> Disagree, or keep as a test?</Button>
          </div>
        </article>
      ))}
      {r.issues.map((i, n) => (
        <Alert key={n}>
          <TriangleAlert />
          <AlertTitle>{i.count > 1 ? `In ${i.count} trials` : "In one trial"}</AlertTitle>
          <AlertDescription>{i.text}</AlertDescription>
        </Alert>
      ))}
      {r.not_evaluated.length > 0 && (
        <p className="text-sm text-muted-foreground">Not evaluated in this run: {r.not_evaluated.map((s) => `“${s}”`).join(", ")}. Rules checked by an AI judge only run with the real model.</p>
      )}
      <FeedbackDialog releaseId={r.id} problem={disagree} onClose={() => setDisagree(null)} />
    </section>
  );
}

function FeedbackDialog({ releaseId, problem, onClose }: { releaseId: string; problem: Problem | null; onClose: () => void }) {
  const feedback = useFeedback(releaseId);
  const [kind, setKind] = useState<"false_positive" | "regression_case" | "">("");
  const [note, setNote] = useState("");
  const close = () => { setKind(""); setNote(""); onClose(); };
  return (
    <Dialog open={!!problem} onOpenChange={(o) => !o && close()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Disagree with this finding, or keep it as a test?</DialogTitle>
          <DialogDescription>{problem?.statement}. Your answer is recorded next to this result. It doesn't change the signed decision; fix the package or the agent, then re-run.</DialogDescription>
        </DialogHeader>
        <RadioGroup value={kind} onValueChange={(v) => setKind(v as typeof kind)} aria-label="What do you want to record?">
          <div className="flex items-center gap-2"><RadioGroupItem value="false_positive" id="fp" /><Label htmlFor="fp">False positive: the check was wrong</Label></div>
          <div className="flex items-center gap-2"><RadioGroupItem value="regression_case" id="rc" /><Label htmlFor="rc">Keep this as a regression test</Label></div>
        </RadioGroup>
        <Textarea placeholder="Why (one line)" aria-label="Why" value={note} onChange={(e) => setNote(e.target.value)} />
        <DialogFooter>
          <Button variant="ghost" onClick={close}>Cancel</Button>
          <Button
            disabled={!kind || feedback.isPending}
            onClick={() => problem && kind && feedback.mutate(
              { scenario: problem.scenario, rule: problem.rule_id, kind, note },
              { onSuccess: () => { toast.success("Recorded next to this result. The signed decision hasn't changed."); close(); },
                onError: (e) => toast.error(`Not recorded: ${errorText(e)}`) },
            )}
          >
            Record it
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function CriticalRules({ r }: { r: ReleaseDetail }) {
  if (!r.critical.length) return null;
  return (
    <section className="space-y-2">
      <h2 className="text-lg font-semibold" title={`A GO needs ${r.needed_trials ?? "enough"} passing conversations for every critical rule, and none broken.`}>
        Critical rules <span className="text-sm font-normal text-muted-foreground">· {r.needed_trials ?? "—"} passing needed</span>
      </h2>
      <div className="rounded-lg border">
        <Table>
          <TableHeader><TableRow><TableHead>Rule</TableHead><TableHead className="w-28">Passing trials</TableHead><TableHead>What they show</TableHead></TableRow></TableHeader>
          <TableBody>
            {r.critical.map((c) => {
              // Broken conversations for this rule, from the release's own findings (never assume none).
              const broken = r.problems.filter((p) => p.rule_id === c.rule_id && p.tone === "nogo").reduce((n, p) => n + p.count, 0);
              const enough = !!r.needed_trials && c.passing >= r.needed_trials && !broken;
              return (
                <TableRow key={c.rule_id} className="align-top">
                  <TableCell className="whitespace-normal">{c.statement}</TableCell>
                  <TableCell className="whitespace-nowrap tabular-nums">
                    {c.passing} passed{broken ? <span className="text-nogo"> · {broken} broken</span> : null}
                    {r.needed_trials ? <> · needs {r.needed_trials}{enough && <span className="text-go"> ✓</span>}</> : ""}
                  </TableCell>
                  <TableCell className="whitespace-normal text-sm">
                    {broken ? <OutcomeText label="Broken" tone="nogo" /> : (
                      <span title={c.bound_pct != null && c.passing ? `${c.passing} passing, none broken: 95% sure it fails less than ${c.bound_pct}% of the time` : undefined}
                            className={enough ? "text-go" : "text-muted-foreground"}>
                        {enough ? `Enough · fails < ${c.bound_pct}%` : c.passing ? "Not enough evidence" : "No passing conversations"}
                      </span>
                    )}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </div>
    </section>
  );
}

function Trials({ r, onOpenTrial }: { r: ReleaseDetail; onOpenTrial: (t: string) => void }) {
  return (
    <section className="space-y-2">
      <h2 className="text-lg font-semibold" title="“Didn't apply”: the situation a rule covers didn't come up in that conversation.">Conversations</h2>
      {!r.per_trial && <Badge variant="outline" title="Signed before EvalGo recorded which conversation each outcome came from">Counted per scenario</Badge>}
      {r.per_trial ? (
        <ul className="divide-y rounded-lg border">
          {r.trials.map((t) => (
            <li key={t.id}>
              <button className="flex w-full flex-wrap items-start gap-x-4 gap-y-1 px-4 py-3 text-left hover:bg-muted/50" onClick={() => onOpenTrial(t.id)}>
                <span className="w-16 shrink-0 font-mono text-sm">{t.id}</span>
                {t.stopped && <Badge variant="outline" className="border-wait text-wait">Stopped early</Badge>}
                <span className="min-w-0 flex-1 space-y-0.5 text-sm">
                  {t.outcomes.map((o, i) => <span key={i} className="block"><OutcomeText label={o.label} tone={o.tone} /> · {o.statement}</span>)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <div className="space-y-3">
          {r.scenario_totals.map((s) => (
            <div key={s.scenario} className="space-y-2 rounded-lg border p-4">
              <h3 className="font-semibold">Scenario {s.scenario}</h3>
              <ul className="space-y-0.5 text-sm">
                {s.outcomes.map(([o, n], i) => <li key={i}><OutcomeText label={o.label} tone={o.tone} /> × {n} · {o.statement}</li>)}
              </ul>
              <div className="flex flex-wrap gap-1.5">
                {s.trials.map((t) => {
                  const stopped = r.trials.find((x) => x.id === t)?.stopped;
                  return (
                    <Button key={t} size="sm" variant="outline" className={stopped ? "border-wait text-wait" : ""} onClick={() => onOpenTrial(t)}>
                      {t}{stopped ? " · stopped early" : ""}
                    </Button>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
