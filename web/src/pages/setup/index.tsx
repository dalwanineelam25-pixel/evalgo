// Add agent (UX §5; pick 2A): a full page, resumable at any step, ten steps from a path or a
// link to a first go/no-go and a gate (Vercel's import → configure → deploy). Persona:
// engineer; the PM confirms the brief and reviews rules and conversations.
// Every step's status comes from /api/agents/{name}/setup; nothing is done on a click alone.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link, useNavigate, useRouterState } from "@tanstack/react-router";
import {
  ArrowLeft, ArrowRight, Check, Loader2, Play,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import type { InboxItem, SetupState, SetupStep } from "@/api/gen/types.gen";
import { agentQuery, errorText, inboxQuery, jobsQuery, preflightQuery, useDecide, useStartJob } from "@/api/queries";
import { setupQuery, useSkipStep } from "@/api/ux";
import { ConnectCi, PipelineCode } from "@/components/connect-ci";
import { DecisionBadge } from "@/components/decision";
import { JobsList } from "@/components/jobs-list";
import { PageHeader } from "@/components/layout";
import { STEP_ICON, STEP_WORD } from "@/components/setup-strip";
import { ConnectionLimits, ConsentPanel } from "@/components/understand";
import { briefQuery } from "@/api/understand";
import { RunDialog } from "@/components/run-dialog";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { BriefView } from "@/pages/agent/brief";
import { PassCount } from "@/pages/agent/overview";
import { Coverage, RecheckButton } from "@/pages/agent/traces";
import { ConnectProgress, SourceForm } from "./source";

type Key = SetupStep["key"];
const ORDER: [Key, string][] = [
  ["source", "Source"], ["read", "Read"], ["brief", "Brief"], ["tracing", "Tracing"], ["conversations", "Conversations"],
  ["rules", "Rules"], ["first_run", "First run"], ["result", "Result"], ["gate", "Gate"], ["done", "Done"],
];

const ICON = STEP_ICON;
const WORD = STEP_WORD;

const newRoute = getRouteApi("/agents/new");
const setupRoute = getRouteApi("/agents/$name/setup");

export function SetupPage() {
  const isNew = useRouterState({ select: (s) => s.location.pathname === "/agents/new" });
  return isNew ? <NewAgent /> : <ExistingSetup />;
}

function NewAgent() {
  newRoute.useSearch();
  const steps: SetupStep[] = ORDER.map(([key, label], i) => ({ key, n: i + 1, label, status: i === 0 ? "todo" : "waiting", detail: "" }));
  return (
    <Shell crumbs={[{ label: "Agents", to: "/agents" }, { label: "Add agent" }]} steps={steps} current="source" onPick={() => {}}>
      <StepTitle label="Source" />
      <SourceForm />
    </Shell>
  );
}

function ExistingSetup() {
  const { name } = setupRoute.useParams();
  const search = setupRoute.useSearch();
  const navigate = setupRoute.useNavigate();
  const q = useQuery(setupQuery(name));
  const go = (step: Key) => navigate({ search: { step }, replace: false });
  const crumbs = [{ label: "Agents", to: "/agents" }, { label: name, to: "/agents/$name", params: { name } }, { label: "Setup" }];
  if (q.isPending) return <Shell crumbs={crumbs}><LoadingRows /></Shell>;
  if (q.isError) return <Shell crumbs={crumbs}><ErrorState error={q.error} retry={q.refetch} /></Shell>;
  const s = q.data;
  const key = search.step ?? s.current;
  const step = s.steps.find((x) => x.key === key)!;
  const i = ORDER.findIndex(([k]) => k === key);
  const next = () => go(ORDER[Math.min(i + 1, ORDER.length - 1)][0]);
  return (
    <Shell crumbs={crumbs} steps={s.steps} current={key} onPick={go} done={s.done}
           actions={<Button size="sm" variant="outline" asChild><Link to="/agents/$name" params={{ name }}>Open agent</Link></Button>}>
      <StepTitle label={step.label} status={step.status} detail={step.detail} />
      <StepBody state={s} step={step} onNext={next} />
      {key !== "done" && (
        <div className="flex items-center justify-between border-t pt-4">
          <Button variant="ghost" disabled={i === 0} onClick={() => go(ORDER[i - 1][0])}><ArrowLeft /> Back</Button>
          <Button variant={["done", "partial", "skipped"].includes(step.status) ? "default" : "ghost"} onClick={next}>
            {["done", "partial", "skipped"].includes(step.status) ? "Continue" : "Skip for now"} <ArrowRight />
          </Button>
        </div>
      )}
    </Shell>
  );
}

function Shell({ crumbs, steps, current, onPick, done, actions, children }: {
  crumbs: { label: string; to?: string; params?: Record<string, string> }[]; steps?: SetupStep[]; current?: Key;
  onPick?: (k: Key) => void; done?: number; actions?: ReactNode; children: ReactNode;
}) {
  return (
    <>
      <PageHeader crumbs={crumbs} actions={actions} />
      <div className="mx-auto grid w-full max-w-5xl gap-6 p-4 md:grid-cols-[13rem_minmax(0,1fr)] md:p-6">
        {steps && (
          <nav aria-label="Setup steps" className="md:sticky md:top-20 md:self-start">
            {done != null && <p className="mb-2 text-xs tabular-nums text-muted-foreground">{done}/9 done</p>}
            <ol className="grid grid-cols-5 gap-1 md:flex md:flex-col md:gap-0.5">
              {steps.filter((s) => s.key !== "done" || s.key === current).map((s) => {
                const reachable = s.status !== "waiting" || s.key === current;
                return (
                  <li key={s.key}>
                    <button type="button" disabled={!reachable} onClick={() => onPick?.(s.key)}
                            aria-current={s.key === current ? "step" : undefined} aria-label={`${s.n}. ${s.label}: ${WORD[s.status]}`}
                            className={cn("flex w-full items-center justify-center gap-2 rounded-md px-2 py-1.5 text-left text-sm pointer-coarse:min-h-11 md:justify-start",
                              s.key === current ? "bg-muted font-medium" : "hover:bg-muted/50", !reachable && "cursor-default opacity-60 hover:bg-transparent")}>
                      {ICON[s.status]}
                      <span className="max-md:sr-only md:inline">{s.label}</span>
                      <span className="tabular-nums text-xs text-muted-foreground md:hidden">{s.n}</span>
                    </button>
                  </li>
                );
              })}
            </ol>
          </nav>
        )}
        <main className="min-w-0 space-y-5">{children}</main>
      </div>
    </>
  );
}

function StepTitle({ label, status, detail }: { label: string; status?: SetupStep["status"]; detail?: string }) {
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-2xl font-semibold tracking-tight">{label}</h1>
        {status && status !== "waiting" && status !== "todo" && (
          <Badge variant="outline" className={cn({ done: "text-go", partial: "text-wait", failed: "text-nogo", skipped: "", running: "", todo: "", waiting: "" }[status])}>
            {status === "running" && <Loader2 className="animate-spin" />}{detail || WORD[status]}
          </Badge>
        )}
        {status === "todo" && detail && <span className="text-sm text-muted-foreground">{detail}</span>}
      </div>
    </div>
  );
}

function Waiting({ on }: { on: string }) {
  return <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">Waits for {on}</p>;
}

function StepBody({ state, step, onNext }: { state: SetupState; step: SetupStep; onNext: () => void }) {
  const name = state.agent;
  switch (step.key) {
    case "source": return <SourceStep name={name} step={step} />;
    case "read": return <ReadStep name={name} step={step} />;
    case "brief": return step.status === "waiting" ? <Waiting on="the draft" /> : step.status === "skipped" && step.detail === "No code to read"
      ? <Waiting on="its code" /> : <BriefView agent={name} onConfirmed={onNext} />;
    case "tracing": return <TracingStep name={name} step={step} />;
    case "conversations": return <ReviewStep name={name} kind="scenario" step={step} />;
    case "rules": return <ReviewStep name={name} kind="rule" step={step} />;
    case "first_run": return <FirstRunStep name={name} step={step} />;
    case "result": return <ResultStep name={name} step={step} />;
    case "gate": return <GateStep name={name} step={step} />;
    case "done": return <DoneStep state={state} />;
  }
}

function SourceStep({ name, step }: { name: string; step: SetupStep }) {
  const jobs = useQuery(jobsQuery(name));
  const job = jobs.data?.find((j) => j.kind === "connect");
  if (step.status === "running") return <ConnectProgress job={job} />;
  if (step.status === "failed") {
    return (
      <div className="space-y-3">
        <p className="text-sm text-nogo">{step.detail}</p>
        <Button variant="outline" asChild><Link to="/agents/new">Try again</Link></Button>
      </div>
    );
  }
  return (
    <div className="space-y-4">
      {job && <ConnectProgress job={job} />}
      <ConnectionLimits agent={name} />
    </div>
  );
}

function StartJob({ name, kind, label, hint }: { name: string; kind: "discover" | "verify"; label: string; hint?: string }) {
  const start = useStartJob();
  return (
    <div className="flex flex-wrap items-center gap-3">
      <Button disabled={start.isPending} onClick={() => start.mutate({ kind, agent: name }, {
        onSuccess: () => toast.success(kind === "discover" ? "Reading the code" : "Checking"),
        onError: (e) => toast.error(`Not started: ${errorText(e)}`),
      })}><Play /> {label}</Button>
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
    </div>
  );
}

function ReadStep({ name, step }: { name: string; step: SetupStep }) {
  if (step.status === "waiting") return <Waiting on="the connection" />;
  if (step.status === "skipped") return <Waiting on="its code" />;
  if (step.status === "running") return <JobsList agent={name} onOpenRelease={() => {}} />;
  if (step.status === "done") return <ReadSummary name={name} />;
  return (
    <div className="space-y-3">
      {step.status === "failed" && <p className="text-sm text-nogo">{step.detail}</p>}
      <ConsentPanel agent={name} />
    </div>
  );
}

/** What the read produced, in numbers; the brief itself is the next step. */
function ReadSummary({ name }: { name: string }) {
  const a = useQuery(agentQuery(name));
  const w2 = useQuery(briefQuery(name)).data?.readiness;   // one "open" count everywhere (W2)
  const navigate = setupRoute.useNavigate();
  const b = a.data?.brief;
  if (a.isPending) return <LoadingRows rows={1} />;
  if (!b) return <p className="text-sm text-muted-foreground">Rules written by hand</p>;
  return (
    <div className="flex flex-wrap items-center gap-4">
      <dl className="flex gap-6 text-sm">
        {[["Tools", b.tools.length], ["Rules drafted", b.rules_drafted], ["Conversations drafted", b.scenarios_drafted],
          ["Open", w2 ? `${w2.open}${w2.critical_open ? ` · ${w2.critical_open} critical` : ""}` : "…"]].map(([k, n]) => (
          <div key={k}><dt className="text-xs text-muted-foreground">{k}</dt><dd className="text-xl font-semibold tabular-nums">{n}</dd></div>
        ))}
      </dl>
      <Button variant="outline" onClick={() => navigate({ search: { step: "brief" } })}>Review the brief <ArrowRight /></Button>
    </div>
  );
}

function TracingStep({ name, step }: { name: string; step: SetupStep }) {
  const a = useQuery(agentQuery(name));
  const skip = useSkipStep(name);
  if (step.status === "waiting") return <Waiting on="the connection" />;
  if (step.status === "running") return <JobsList agent={name} onOpenRelease={() => {}} />;
  if (a.isPending) return <LoadingRows rows={2} />;
  if (a.isError) return <ErrorState error={a.error} retry={a.refetch} />;
  return (
    <div className="space-y-3">
      {a.data.coverage ? <Coverage a={a.data} /> : <StartJob name={name} kind="verify" label="Check what EvalGo can see" hint="One scripted conversation · free" />}
      {step.status === "todo" && a.data.coverage && !a.data.coverage.full && (
        <Button variant="ghost" disabled={skip.isPending} onClick={() => skip.mutate({ step: "tracing" }, {
          onSuccess: () => toast.success("Going on with limited coverage", { action: { label: "Undo", onClick: () => skip.mutate({ step: "tracing", undo: true }) } }),
          onError: (e) => toast.error(errorText(e)),
        })}>Go on with limited coverage</Button>
      )}
      {step.recorded?.decision === "limited" && (
        <Button variant="ghost" size="sm" onClick={() => skip.mutate({ step: "tracing", undo: true })}>Undo limited coverage</Button>
      )}
      {a.data.coverage && step.status === "failed" && <RecheckButton agent={name} />}
    </div>
  );
}

/** Drafted rules or conversations, one decision each, right here. */
function ReviewStep({ name, kind, step }: { name: string; kind: "rule" | "scenario"; step: SetupStep }) {
  const inbox = useQuery(inboxQuery);
  const a = useQuery(agentQuery(name));
  const decide = useDecide();
  if (inbox.isPending || a.isPending) return <LoadingRows rows={3} />;
  if (inbox.isError) return <ErrorState error={inbox.error} retry={inbox.refetch} />;
  if (a.isError) return <ErrorState error={a.error} retry={a.refetch} />;
  const items = inbox.data.open.filter((i) => i.agent === name && i.kind === kind);
  const sc = (i: InboxItem) => i.scenario as { goal?: string | null; user_turns: string[]; expected?: string | null } | null;
  const act = (i: InboxItem, decision: "approved" | "rejected") => decide.mutate({ id: i.id, decision }, {
    onSuccess: () => toast.success(decision === "approved" ? "Approved" : "Rejected"),
    onError: (e) => toast.error(`Not saved: ${errorText(e)}`),
  });
  return (
    <div className="space-y-4">
      {items.length > 0 && (
        <ul className="divide-y rounded-lg border">
          {items.map((i) => (
            <li key={i.id} className="space-y-2 p-3">
              <div className="flex flex-wrap items-start gap-2">
                <p className="min-w-0 flex-1 text-sm font-medium">{kind === "scenario" ? sc(i)?.goal ?? i.question : i.question}</p>
                {i.severity && <Badge variant="outline" className={i.severity === "critical" ? "text-nogo" : ""}>{i.severity === "critical" ? "Blocking" : "Reported"}</Badge>}
                {i.checkable === false && <Badge variant="outline" className="text-wait">Can't be checked yet</Badge>}
              </div>
              {kind === "scenario" && sc(i) && (
                <ol className="space-y-1">{sc(i)!.user_turns.map((t, n) => <li key={n} className="border-l-2 border-l-blue-500 pl-2 text-sm">{t}</li>)}</ol>
              )}
              {(i.why || sc(i)?.expected) && <p className="text-xs text-muted-foreground">{kind === "scenario" ? `Expected: ${sc(i)?.expected}` : i.why}</p>}
              <div className="flex gap-2">
                <Button size="sm" disabled={decide.isPending || i.checkable === false} title={i.checkable === false ? "It can't be checked as written: reject it, or add it in your own words with Add check" : undefined}
                        onClick={() => act(i, "approved")}><Check /> {kind === "rule" ? "Approve rule" : "Add to golden set"}</Button>
                <Button size="sm" variant="outline" disabled={decide.isPending} onClick={() => act(i, "rejected")}>Reject</Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {kind === "scenario" ? (
        a.data.golden.length > 0 && (
          <div className="space-y-1.5">
            <h2 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Golden set <span className="tabular-nums">{a.data.golden.length}</span></h2>
            <ul className="divide-y rounded-lg border text-sm">{a.data.golden.map((g) => <li key={g.id} className="flex gap-2 px-3 py-2"><span className="font-mono text-xs text-muted-foreground">{g.id}</span>{g.goal ?? `${g.turns.length} messages`}</li>)}</ul>
          </div>
        )
      ) : (
        a.data.rules.length > 0 && (
          <div className="space-y-1.5">
            <h2 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Approved <span className="tabular-nums">{a.data.rules.length}</span></h2>
            <ul className="divide-y rounded-lg border text-sm">
              {a.data.rules.map((r) => (
                <li key={r.id} className="flex flex-wrap items-center gap-2 px-3 py-2">
                  <span className="min-w-0 flex-1">{r.statement}</span>
                  <Badge variant="outline">{r.advisory ? "Reported" : "Blocking"}</Badge>
                  <Badge variant="secondary">{{ code: "Code", llm_judge: "LLM judge", code_and_judge: "Code + LLM judge" }[r.checked_by]}</Badge>
                </li>
              ))}
            </ul>
          </div>
        )
      )}
      {!items.length && step.status !== "done" && <Waiting on={kind === "rule" ? "drafted rules" : "drafted conversations"} />}
    </div>
  );
}

function FirstRunStep({ name, step }: { name: string; step: SetupStep }) {
  const [open, setOpen] = useState(false);
  const pre = useQuery({ ...preflightQuery(name), enabled: step.status !== "skipped" });
  if (step.status === "waiting") return <Waiting on="the connection" />;
  if (step.status === "skipped") return <Waiting on="its code: EvalGo can't run a black box" />;
  return (
    <div className="space-y-4">
      <JobsList agent={name} onOpenRelease={() => {}} />
      {step.status !== "running" && (
        <div className="flex flex-wrap items-center gap-3">
          <Button onClick={() => setOpen(true)}><Play /> {step.status === "done" ? "Run again" : "Run evaluation"}</Button>
          {pre.data && <span className="text-xs text-muted-foreground">{pre.data.practice_available ? "Practice run free · " : ""}real model ≈ ${pre.data.per_trial_usd.toFixed(3)} per conversation</span>}
        </div>
      )}
      <RunDialog agent={name} open={open} onClose={() => setOpen(false)} onStarted={() => setOpen(false)} />
    </div>
  );
}

function ResultStep({ name, step }: { name: string; step: SetupStep }) {
  const a = useQuery(agentQuery(name));
  const navigate = useNavigate();
  if (step.status === "waiting") return <Waiting on="a run" />;
  if (a.isPending) return <LoadingRows rows={2} />;
  if (a.isError) return <ErrorState error={a.error} retry={a.refetch} />;
  const r = a.data.row;
  const shown = r.release_id ? r.decision : r.practice?.decision;
  const release = r.release_id ?? r.practice?.release_id;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 rounded-lg border p-4">
        {shown && <DecisionBadge decision={shown} size="lg" />}
        {!r.release_id && <Badge variant="outline">Practice run: can't approve</Badge>}
        {r.release_id && <PassCount r={r} />}
        <div className="min-w-0 basis-full space-y-0.5 sm:basis-auto sm:flex-1">
          <p className="font-medium">{r.next_step}</p>
          {r.reason && <p className="text-sm text-muted-foreground">{r.reason}</p>}
        </div>
        {release && (
          <Button variant="outline" onClick={() => navigate({ to: "/agents/$name", params: { name }, search: { tab: "runs", release } })}>
            Open result <ArrowRight />
          </Button>
        )}
      </div>
    </div>
  );
}

function GateStep({ name, step }: { name: string; step: SetupStep }) {
  const skip = useSkipStep(name);
  return (
    <div className="space-y-5">
      <ConnectCi agent={name} />
      <PipelineCode agent={name} />
      {step.status === "todo" && (
        <Button variant="ghost" disabled={skip.isPending} onClick={() => skip.mutate({ step: "gate" }, {
          onSuccess: () => toast("Gate not enforced", { action: { label: "Undo", onClick: () => skip.mutate({ step: "gate", undo: true }) } }),
          onError: (e) => toast.error(errorText(e)),
        })}>Wire it later</Button>
      )}
      {step.status === "skipped" && <Button variant="ghost" size="sm" onClick={() => skip.mutate({ step: "gate", undo: true })}>Undo “later”</Button>}
    </div>
  );
}

function DoneStep({ state }: { state: SetupState }) {
  const open = state.steps.filter((s) => s.key !== "done" && !["done", "partial", "skipped"].includes(s.status));
  return (
    <div className="space-y-4">
      <ul className="divide-y rounded-lg border">
        {state.steps.filter((s) => s.key !== "done").map((s) => (
          <li key={s.key} className="flex items-center gap-2 px-3 py-2 text-sm">{ICON[s.status]}<span className="flex-1">{s.label}</span><span className="text-muted-foreground">{s.detail || WORD[s.status]}</span></li>
        ))}
      </ul>
      {open.length > 0 && <p className="text-sm text-wait">{open.length} step{open.length > 1 ? "s" : ""} left</p>}
      <Button asChild><Link to="/agents/$name" params={{ name: state.agent }}>Open {state.agent} <ArrowRight /></Link></Button>
    </div>
  );
}
