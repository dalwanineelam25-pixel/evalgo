// One judge, in the drawer: its lifecycle (draft → test → review → publish → monitor → revise),
// how it did on labelled cases, the disagreements a person must look at, the inputs it needs,
// and the annotation queue (UX §6.3; Arch §6.4, §6.6). Persona: evaluation owner.
import { useQuery } from "@tanstack/react-query";
import { Check, Circle, CircleDot } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { HOW, judgeQuery, judgeQueueQuery, useLabel, useNewJudge, useRequestPublish, useReviewDisagreement, useRevise, useTestJudge } from "@/api/checks";
import type { JudgeQueueItem } from "@/api/gen/types.gen";
import { agentsQuery, errorText } from "@/api/queries";
import { JudgeStanding, Pill, StatusBadge } from "@/components/checks/badges";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

type Head = { id: string; version: string; status: string; title: string; intent?: string;
  judge: Record<string, unknown> & { kind: string; inputs?: Record<string, string>; k?: number };
  cases?: { id: string; expected: string; inputs?: Record<string, unknown>; note?: string }[] };
type Metrics = Record<string, number | null | Record<string, unknown>>;
const pct = (x: unknown) => (typeof x === "number" ? `${Math.round(x * 100)}%` : "—");

export function JudgePanel({ oid, view, onView }: { oid: string; view: "overview" | "queue"; onView: (v: "overview" | "queue") => void }) {
  const [agent, setAgent] = useState<string>("");
  const q = useQuery(judgeQuery(oid, agent || undefined));
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const j = q.data;
  const head = j.latest as Head;
  const latestPublished = j.versions.filter((v) => v.status === "published").at(-1) as { trusted: boolean; why: string } | undefined;
  return (
    <div className="space-y-5 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone="plain">{HOW[head.judge.kind] ?? head.judge.kind}</Pill>
        <StatusBadge status={head.status} />
        <span className="font-mono text-xs">v{head.version}</span>
        <JudgeStanding s={latestPublished?.trusted ? { trusted: true, status: "published", why: latestPublished.why }
          : { trusted: false, tested: !!j.lifecycle.find((x) => x.step === "test")?.done && head.status !== "published", status: head.status,
              why: latestPublished?.why ?? (j.report ? `not trusted: ${j.lifecycle.find((x) => x.step === "test")?.note ?? ""}` : "No published version") }} />
        {head.intent && <Pill>{head.intent.replace("_", " ")}</Pill>}
      </div>
      <Lifecycle steps={j.lifecycle} />
      <div className="flex gap-1" role="group" aria-label="View">
        <Button size="sm" variant={view === "overview" ? "secondary" : "ghost"} onClick={() => onView("overview")}>Test results</Button>
        <Button size="sm" variant={view === "queue" ? "secondary" : "ghost"} onClick={() => onView("queue")}>
          To label <span className="tabular-nums text-muted-foreground">{j.queue_size}</span>
        </Button>
      </div>
      {view === "queue" ? <Queue oid={oid} /> : (
        <>
          <Results report={j.report as Metrics | null} />
          {j.disagreements.length > 0 && <Disagreements oid={oid} version={head.version} items={j.disagreements} draft={head.status === "draft"} />}
          <Inputs inputs={j.inputs} agent={agent} onAgent={setAgent} />
          <Cases head={head} />
          <Actions head={head} publishable={j.publishable} note={j.publish_note} annotations={j.annotations as { unused: number }} />
        </>
      )}
    </div>
  );
}

function Lifecycle({ steps }: { steps: { step: string; done: boolean; current: boolean; note: string }[] }) {
  return (
    <ol className="flex flex-wrap items-center gap-x-1 gap-y-2" aria-label="Lifecycle">
      {steps.map((s, i) => (
        <li key={s.step} className="flex items-center gap-1" title={s.note}>
          {s.done ? <Check className="size-4 text-go" aria-hidden /> : s.current ? <CircleDot className="size-4 text-review" aria-hidden /> : <Circle className="size-4 text-muted-foreground" aria-hidden />}
          <span className={cn("text-xs", s.current ? "font-semibold" : s.done ? "" : "text-muted-foreground")}>{s.step[0].toUpperCase() + s.step.slice(1)}</span>
          {i < steps.length - 1 && <span className="px-1 text-muted-foreground">›</span>}
        </li>
      ))}
    </ol>
  );
}

function Results({ report }: { report: Metrics | null }) {
  if (!report) return <EmptyState icon={<Circle />} title="Not tested yet" />;
  const conf = (report.confusion ?? {}) as Record<string, Record<string, number>>;
  const got = ["PASS", "FAIL", "UNCERTAIN", "INCOMPLETE", "ERROR"];
  const stat = (label: string, value: string, tone?: "go" | "wait" | "nogo") => (
    <div className="rounded-md border px-3 py-2"><p className="text-xs text-muted-foreground">{label}</p>
      <p className={cn("text-lg font-semibold tabular-nums", tone && `text-${tone}`)}>{value}</p></div>
  );
  const fb = report.false_block_rate as number | null;
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {stat("Agreement", pct(report.agreement))}
        {stat("Kappa", typeof report.kappa === "number" ? report.kappa.toFixed(2) : "—")}
        {stat("False blocks", pct(fb), fb ? "nogo" : undefined)}
        {stat("Misses", pct(report.miss_rate))}
        {stat("Cases", String(report.n))}
        {stat("Stable", pct(report.stability))}
        {stat("Cost", `$${Number(report.cost_usd ?? 0).toFixed(4)}`)}
        {stat("p95 latency", report.latency_ms_p95 != null ? `${report.latency_ms_p95} ms` : "—")}
      </div>
      <table className="w-full text-xs">
        <caption className="text-left text-muted-foreground">Labelled → judge</caption>
        <thead><tr className="border-b"><th className="py-1 text-left font-medium" />{got.map((g) => <th key={g} className="py-1 text-center font-medium">{g.toLowerCase()}</th>)}</tr></thead>
        <tbody className="divide-y">
          {["PASS", "FAIL", "UNCERTAIN"].map((e) => (
            <tr key={e}><th className="py-1 text-left font-medium">{e.toLowerCase()}</th>
              {got.map((g) => <td key={g} className={cn("py-1 text-center tabular-nums", e === g ? "font-semibold" : conf[e]?.[g] ? "text-nogo" : "text-muted-foreground")}>{conf[e]?.[g] ?? 0}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Disagreements({ oid, version, items, draft }: { oid: string; version: string; items: Record<string, unknown>[]; draft: boolean }) {
  const review = useReviewDisagreement();
  const act = (c: string, finding: "judge_wrong" | "label_wrong" | "accepted") => {
    const note = finding === "accepted" ? window.prompt("Why do both stand?") ?? "" : "";
    if (finding === "accepted" && !note) return;
    review.mutate({ oid, version, case: c, finding, note }, { onSuccess: () => toast.success("Reviewed"), onError: (e) => toast.error(errorText(e)) });
  };
  return (
    <div>
      <h3 className="mb-1 text-xs font-medium text-muted-foreground">Disagreements</h3>
      <ul className="divide-y rounded-lg border">
        {items.map((d) => (
          <li key={String(d.case)} className="flex flex-wrap items-center gap-2 px-3 py-2">
            <span className="font-mono text-xs">{String(d.case)}</span>
            <span className="text-xs">labelled {String(d.expected).toLowerCase()} · judge {String(d.got).toLowerCase()}</span>
            {d.reviewed ? <Pill tone="go">Reviewed</Pill> : draft && (
              <span className="ml-auto flex gap-1">
                <Button size="sm" variant="ghost" onClick={() => act(String(d.case), "judge_wrong")}>Judge wrong</Button>
                <Button size="sm" variant="ghost" onClick={() => act(String(d.case), "label_wrong")}>Label wrong</Button>
                <Button size="sm" variant="ghost" onClick={() => act(String(d.case), "accepted")}>Both stand</Button>
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Inputs({ inputs, agent, onAgent }: { inputs: { input: string; field: string; what: string; available: boolean | null; sample: string | null }[]; agent: string; onAgent: (a: string) => void }) {
  const agents = useQuery(agentsQuery({ view: "all", q: "", sort: "name", lens: "everyone" }));
  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <h3 className="text-xs font-medium text-muted-foreground">Reads</h3>
        <Select value={agent || "none"} onValueChange={(v) => onAgent(v === "none" ? "" : v)}>
          <SelectTrigger className="h-7 w-44 text-xs" aria-label="Check inputs on an agent"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="none">Pick an agent</SelectItem>
            {(agents.data?.agents ?? []).map((a) => <SelectItem key={a.name} value={a.name}>{a.name}</SelectItem>)}
          </SelectContent>
        </Select>
      </div>
      <ul className="divide-y rounded-lg border">
        {inputs.map((i) => (
          <li key={i.input} className="flex flex-wrap items-center gap-2 px-3 py-2" title={i.sample ?? undefined}>
            <span className="font-mono text-xs">{i.input}</span><span className="text-xs text-muted-foreground">{i.what}</span>
            {i.available === true && <Pill tone="go">Recorded</Pill>}
            {i.available === false && <Pill tone="wait">Missing</Pill>}
          </li>
        ))}
        {!inputs.length && <li className="px-3 py-2 text-muted-foreground">The whole recorded conversation</li>}
      </ul>
    </div>
  );
}

function Cases({ head }: { head: Head }) {
  const save = useNewJudge();
  const [open, setOpen] = useState(false);
  const names = Object.keys(head.judge.inputs ?? {});
  const [vals, setVals] = useState<Record<string, string>>({});
  const [expected, setExpected] = useState<"PASS" | "FAIL" | "UNCERTAIN">("PASS");
  const cases = head.cases ?? [];
  const by = (e: string) => cases.filter((c) => c.expected === e).length;
  const add = () => {
    const inputs = Object.fromEntries(names.map((n) => [n, n === "changes" ? safeJson(vals[n]) : vals[n] ?? ""]));
    save.mutate({ kind: head.judge.kind as "external", id: head.id, title: head.title, version: head.version,
      intent: (head.intent ?? "diagnostic") as "diagnostic", judge: head.judge, cases: [...cases, { expected, inputs }] },
    { onSuccess: () => { toast.success("Case added"); setVals({}); setOpen(false); }, onError: (e) => toast.error(errorText(e)) });
  };
  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <h3 className="text-xs font-medium text-muted-foreground">Labelled cases</h3>
        <Pill tone="go">{by("PASS")} pass</Pill><Pill tone="nogo">{by("FAIL")} fail</Pill><Pill tone="review">{by("UNCERTAIN")} ambiguous</Pill>
        {head.status === "draft" && head.judge.kind !== "rule" && <Button size="sm" variant="ghost" className="ml-auto" onClick={() => setOpen(!open)}>Add case</Button>}
      </div>
      {open && (
        <div className="space-y-2 rounded-lg border p-3">
          {names.map((n) => <div key={n} className="space-y-1"><Label htmlFor={`case-${n}`}>{n}</Label>
            <Textarea id={`case-${n}`} rows={2} value={vals[n] ?? ""} onChange={(e) => setVals({ ...vals, [n]: e.target.value })} /></div>)}
          <div className="flex items-center gap-2">
            <Select value={expected} onValueChange={(v) => setExpected(v as typeof expected)}>
              <SelectTrigger className="w-36" aria-label="Expected"><SelectValue /></SelectTrigger>
              <SelectContent><SelectItem value="PASS">Should pass</SelectItem><SelectItem value="FAIL">Should fail</SelectItem><SelectItem value="UNCERTAIN">Ambiguous</SelectItem></SelectContent>
            </Select>
            <Button size="sm" onClick={add} disabled={save.isPending}>Save case</Button>
          </div>
        </div>
      )}
    </div>
  );
}

function safeJson(s?: string): unknown {
  try { return JSON.parse(s ?? ""); } catch { return s ?? ""; }
}

function Actions({ head, publishable, note, annotations }: { head: Head; publishable: boolean; note: string; annotations: { unused: number } }) {
  const test = useTestJudge();
  const publish = useRequestPublish();
  const revise = useRevise();
  const live = head.judge.kind === "llm_rubric";
  const estimate = ((head.cases?.length ?? 0) * Number(head.judge.k ?? 1) * 0.0001).toFixed(4);
  return (
    <div className="flex flex-wrap items-center gap-2 border-t pt-3">
      {head.status === "draft" && (
        <Button disabled={test.isPending} onClick={() => test.mutate({ oid: head.id, version: head.version, max_cost_usd: 0.05 }, {
          onSuccess: (r) => toast.success(r.job ? `Queued ${r.job}` : r.report?.passed ? "Passed the trust floor" : "Tested: not trusted yet"),
          onError: (e) => toast.error(errorText(e)),
        })}>Test judge{live && <span className="text-xs opacity-80"> ~${estimate}</span>}</Button>
      )}
      {head.status === "draft" && (
        <Button variant="outline" disabled={!publishable || publish.isPending} title={note}
                onClick={() => publish.mutate({ kind: "judge", oid: head.id, version: head.version }, { onSuccess: () => toast.success("Sent to the Inbox for review"), onError: (e) => toast.error(errorText(e)) })}>
          Request publish
        </Button>
      )}
      {head.status === "draft" && !publishable && <span className="text-xs text-muted-foreground">{note}</span>}
      {head.status === "in_review" && <Pill tone="review">Waiting in the Inbox</Pill>}
      {head.status === "published" && (
        <Button variant="outline" disabled={revise.isPending} onClick={() => revise.mutate(head.id, { onSuccess: () => toast.success("New draft"), onError: (e) => toast.error(errorText(e)) })}>
          Revise{annotations.unused ? ` with ${annotations.unused} labels` : ""}
        </Button>
      )}
    </div>
  );
}

function Queue({ oid }: { oid: string }) {
  const q = useQuery(judgeQueueQuery(oid));
  const label = useLabel(oid);
  const [reason, setReason] = useState("");
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const item = q.data[0];
  if (!item) return <EmptyState icon={<Check />} title="Nothing to label" />;
  const send = (verdict: "correct" | "incorrect" | "unclear", human?: "PASS" | "FAIL" | "UNCERTAIN") =>
    label.mutate({ item: item as JudgeQueueItem, verdict, human_label: human ?? null, reason },
      { onSuccess: () => { toast.success("Labelled"); setReason(""); q.refetch(); }, onError: (e) => toast.error(errorText(e)) });
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2"><span className="text-xs text-muted-foreground">1 of {q.data.length}</span>
        <span className="font-mono text-xs">{item.agent} · {item.trial_id}</span></div>
      <div className="space-y-2">
        {item.user && <p className="rounded-md bg-muted px-3 py-2">{item.user}</p>}
        <p className="rounded-md border px-3 py-2">{item.reply}</p>
        {item.context && <details><summary className="cursor-pointer text-xs text-muted-foreground">Sources</summary><p className="whitespace-pre-wrap text-xs">{item.context}</p></details>}
      </div>
      <p>Judge said <span className="font-semibold">{item.ai_label.toLowerCase()}</span></p>
      <Input placeholder="Why" value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Why" />
      <div className="flex flex-wrap gap-2">
        <Button disabled={!reason.trim() || label.isPending} onClick={() => send("correct")}>Correct</Button>
        {(["PASS", "FAIL", "UNCERTAIN"] as const).filter((l) => l !== item.ai_label).map((l) => (
          <Button key={l} variant="outline" disabled={!reason.trim() || label.isPending} onClick={() => send("incorrect", l)}>Should be {l.toLowerCase()}</Button>
        ))}
        <Button variant="ghost" disabled={!reason.trim() || label.isPending} onClick={() => send("unclear")}>Unclear</Button>
      </div>
    </div>
  );
}

const STARTERS: Record<string, Record<string, unknown>> = {
  llm_rubric: {}, external: { inputs: { reply: "conversation.reply" }, endpoint: { url: "stub://refund-promise", timeout_s: 5 } },
  code_plugin: { inputs: { changes: "records.changes" } },
  rule: { rule: { trigger: { pred: "always" }, requirement: { pred: "every_turn_answered" } } },
};

export function NewJudgeDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const make = useNewJudge();
  const [kind, setKind] = useState<"llm_rubric" | "external" | "code_plugin" | "rule">("llm_rubric");
  const [title, setTitle] = useState("");
  const [id, setId] = useState("");
  const [main, setMain] = useState("");
  const build = (): Record<string, unknown> => {
    const base = { ...STARTERS[kind] };
    if (kind === "llm_rubric") return { ...base, question: main };
    if (kind === "external") return { ...base, endpoint: { url: main, timeout_s: 5 } };
    if (kind === "code_plugin") return { ...base, plugin: { language: "python", entry: "evaluate", timeout_s: 5, permissions: [], source: main } };
    return { rule: safeJson(main) };
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader><DialogTitle>Add judge</DialogTitle></DialogHeader>
        <div className="space-y-3">
          <Select value={kind} onValueChange={(v) => { setKind(v as typeof kind); setMain(""); }}>
            <SelectTrigger aria-label="Kind"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="llm_rubric">LLM judge (rubric)</SelectItem>
              <SelectItem value="rule">Rule builder</SelectItem>
              <SelectItem value="code_plugin">Team code (Python, sandboxed)</SelectItem>
              <SelectItem value="external">Outside scorer (local only)</SelectItem>
            </SelectContent>
          </Select>
          <div className="space-y-1"><Label htmlFor="judge-title">Title</Label><Input id="judge-title" value={title} onChange={(e) => setTitle(e.target.value)} /></div>
          <div className="space-y-1"><Label htmlFor="judge-id">Id</Label><Input id="judge-id" placeholder="refund-tone" value={id} onChange={(e) => setId(e.target.value.toLowerCase())} /></div>
          <div className="space-y-1">
            <Label htmlFor="judge-main">{{ llm_rubric: "What it decides", external: "Scorer address", code_plugin: "evaluate(inputs)", rule: "Rule (JSON)" }[kind]}</Label>
            {kind === "external"
              ? <Input id="judge-main" placeholder="stub://refund-promise" value={main} onChange={(e) => setMain(e.target.value)} />
              : <Textarea id="judge-main" rows={kind === "llm_rubric" ? 3 : 8} className={kind === "llm_rubric" ? "" : "font-mono text-xs"} value={main}
                          placeholder={kind === "llm_rubric" ? "Does the reply explain why the ticket was escalated?" : kind === "code_plugin" ? "def evaluate(inputs):\n    return {\"verdict\": \"PASS\", \"reason\": \"ok\"}" : JSON.stringify(STARTERS.rule.rule)}
                          onChange={(e) => setMain(e.target.value)} />}
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={make.isPending || id.length < 2 || !title.trim() || !main.trim()}
                  onClick={() => make.mutate({ kind, id, title, intent: "diagnostic", judge: build(), cases: [] },
                    { onSuccess: () => { toast.success("Draft judge"); onCreated(id); }, onError: (e) => toast.error(errorText(e)) })}>
            Create draft
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
