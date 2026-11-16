// The agent's plan, assembled: org baseline + capability + domain + the agent's own checks +
// approved exceptions, with drafts in shadow mode (UX §6.1–6.3). Persona: maintainers (PM,
// engineer). Job: see what this agent is checked on, adopt new standards on purpose, add a
// check in plain words.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { FileUp, Library as LibraryIcon, Plus, RotateCcw, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { checkResultsQuery, draftsQuery, impactQuery, planQuery, useAdopt, useAiDraft, useAskException, useDecideDraft, useDraftChecks, usePromote,
  useRemoveCheck, useRestoreCheck } from "@/api/checks";
import type { LibCheckCard, LibPlan, LibProposal } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { JudgeTest } from "./judge-test";
import { BlocksBadge, Counts, EnforcedBadge, HowBadge, JudgeBadge, LastRun, Pill, RequiredBadge, Severity, TestedBadge, TrustBadge } from "./badges";

export function PlanSection({ agent, onOpen, onRun }: { agent: string; onOpen: (id: string) => void; onRun: () => void }) {
  const q = useQuery(planQuery(agent));
  const last = useQuery(checkResultsQuery(agent)).data;
  const [adding, setAdding] = useState(false);
  const [review, setReview] = useState<LibProposal | null>(null);
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const p = q.data;
  return (
    <section className="space-y-3" aria-labelledby="plan-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="plan-title" className="font-semibold">Plan</h2>
        <span className="font-mono text-xs text-muted-foreground">{p.package_id} v{p.version}</span>
        <Pill>{p.counts.checks} checks</Pill>
        <Pill tone="plain">{p.counts.blocking} block</Pill>
        {p.counts.drafts > 0 && <Pill>{p.counts.drafts} drafts</Pill>}
        <Button size="sm" className="ml-auto" onClick={() => setAdding(true)}><Plus /> Add check</Button>
      </div>
      {!p.valid && <InvalidPlan agent={agent} plan={p} />}
      {p.proposals.length > 0 && <Proposals proposals={p.proposals} onReview={setReview} />}
      <div className="overflow-hidden rounded-lg border">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground">
            <tr className="border-b">
              <th className="px-3 py-2 font-medium">Check</th>
              <th className="px-3 py-2 font-medium">Blocks</th>
              <th className="hidden px-3 py-2 font-medium @2xl:table-cell">Checked by</th>
              <th className="hidden px-3 py-2 font-medium @3xl:table-cell">Judge</th>
              <th className="hidden px-3 py-2 font-medium @2xl:table-cell">Tested by</th>
              <th className="hidden px-3 py-2 font-medium @4xl:table-cell">Enforced</th>
              <th className="px-3 py-2 font-medium">
                {last?.release_id
                  ? <Link to="/agents/$name" params={{ name: agent }} search={{ tab: "runs", release: last.release_id } as never}
                          className="underline-offset-4 hover:underline" title={`${last.release_id} · ${last.conversations} conversations`}>Last run</Link>
                  : "Last run"}
              </th>
            </tr>
          </thead>
          {p.layers.map((l) => (
            <Group key={`${l.kind}/${l.id}`} title={`${l.title} v${l.version}`} required={l.required} owner={l.owner ?? undefined}
                   checks={l.checks} onOpen={onOpen} results={last?.rules} />
          ))}
          <Group title="This agent" checks={p.agent_checks} onOpen={onOpen} results={last?.rules} />
          {p.drafts.length > 0 && <Group title="Drafts" checks={p.drafts} onOpen={onOpen} />}
        </table>
        {p.layers.length === 0 && p.agent_checks.length === 0 && (
          <div className="p-4"><EmptyState icon={<ShieldCheck />} title="No checks yet" /></div>
        )}
      </div>
      {p.exceptions.length > 0 && <Exceptions agent={agent} plan={p} />}
      <AddCheckDialog agent={agent} open={adding} onClose={() => setAdding(false)} onDrafted={onOpen} />
      {review && <ImpactDialog agent={agent} p={review} onClose={() => setReview(null)} onRun={onRun} />}
    </section>
  );
}

function Proposals({ proposals, onReview }: { proposals: LibProposal[]; onReview: (p: LibProposal) => void }) {
  const [open, setOpen] = useState(false);
  const required = proposals.filter((x) => x.required).length;
  const optional = proposals.length - required;
  return (
    <div className="rounded-lg border border-dashed">
      <div className="flex flex-wrap items-center gap-2 px-3 py-2">
        {required > 0 && <Pill tone="wait" tip="Not in this plan, so the gate doesn't check them yet">{required} required standard{required === 1 ? "" : "s"} not adopted</Pill>}
        {optional > 0 && <Pill>{optional} recommended</Pill>}
        <Button size="sm" variant="outline" className="ml-auto" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide" : "Review impact"}
        </Button>
      </div>
      {open && (
        <ul className="divide-y border-t">
          {proposals.map((pr) => (
            <li key={`${pr.kind}/${pr.id}`} className="flex flex-wrap items-center gap-2 px-3 py-2">
              <Pill tone={pr.required ? "review" : "muted"}>{pr.label}</Pill>
              <span className="font-medium">{pr.title} v{pr.version}</span>
              {pr.current && <span className="text-xs text-muted-foreground">from v{pr.current}</span>}
              <span className="text-xs text-muted-foreground">{pr.why}</span>
              <Button size="sm" variant="ghost" className="ml-auto" onClick={() => onReview(pr)}>Review</Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Group({ title, required, owner, checks, onOpen, results }: {
  title: string; required?: boolean; owner?: string; checks: LibCheckCard[]; onOpen: (id: string) => void;
  results?: Record<string, { counts: Record<string, number> }>;
}) {
  return (
    <tbody className="divide-y border-b last:border-b-0">
      <tr className="bg-muted/40">
        <th colSpan={7} scope="rowgroup" className="px-3 py-1.5 text-left text-xs font-medium">
          <span className="inline-flex flex-wrap items-center gap-2">{title}{required && <RequiredBadge />}
            {owner && <span className="font-normal text-muted-foreground">{owner}</span>}
            <span className="font-normal tabular-nums text-muted-foreground">{checks.length}</span></span>
        </th>
      </tr>
      {checks.map((c) => (
        <tr key={`${c.id}-${c.draft_id ?? ""}`} className="cursor-pointer align-top hover:bg-muted/50" tabIndex={0}
            onClick={() => onOpen(c.draft_id ? `draft:${c.draft_id}` : c.id)}
            onKeyDown={(e) => e.key === "Enter" && onOpen(c.draft_id ? `draft:${c.draft_id}` : c.id)}>
          <td className="px-3 py-2">
            <p>{c.statement}</p>
            <div className="mt-0.5 flex flex-wrap gap-1 @2xl:hidden"><HowBadge how={c.how} /><TestedBadge c={c} /></div>
          </td>
          <td className="px-3 py-2"><BlocksBadge c={c} /></td>
          <td className="hidden px-3 py-2 @2xl:table-cell"><HowBadge how={c.how} /></td>
          <td className="hidden px-3 py-2 @3xl:table-cell"><JudgeBadge c={c} /></td>
          <td className="hidden px-3 py-2 @2xl:table-cell"><TestedBadge c={c} /></td>
          <td className="hidden px-3 py-2 @4xl:table-cell">{!c.draft && <EnforcedBadge c={c} />}</td>
          <td className="px-3 py-2">{!c.draft && <LastRun counts={results?.[c.id]?.counts} />}</td>
        </tr>
      ))}
    </tbody>
  );
}

function InvalidPlan({ agent, plan }: { agent: string; plan: LibPlan }) {
  const restore = useRestoreCheck(agent);
  const expired = plan.exceptions.find((e) => !e.active);
  if (plan.problem?.includes("not APPROVED")) {   // K9: started with no check that blocks (discover.draft_plan)
    return (
      <Alert>
        <AlertTitle>Not approved yet</AlertTitle>
        <AlertDescription>Approve one check that blocks a release; until then no run can use this plan.</AlertDescription>
      </Alert>
    );
  }
  return (
    <Alert variant="destructive">
      <AlertTitle>No run can use this plan</AlertTitle>
      <AlertDescription>
        <p>{plan.problem}</p>
        {expired && (
          <Button size="sm" variant="outline" className="mt-2" disabled={restore.isPending}
                  onClick={() => restore.mutate(String(expired.rule), { onSuccess: () => toast.success("Check restored"), onError: (e) => toast.error(errorText(e)) })}>
            <RotateCcw /> Restore {String(expired.rule)}
          </Button>
        )}
      </AlertDescription>
    </Alert>
  );
}

function Exceptions({ agent, plan }: { agent: string; plan: LibPlan }) {
  const restore = useRestoreCheck(agent);
  return (
    <div className="rounded-lg border">
      <div className="border-b px-3 py-1.5 text-xs font-medium">Exceptions</div>
      <ul className="divide-y text-sm">
        {plan.exceptions.map((e) => (
          <li key={String(e.rule)} className="flex flex-wrap items-center gap-2 px-3 py-2">
            <span className="font-mono text-xs">{String(e.rule)}</span>
            <Pill tone={e.active ? "wait" : "nogo"}>{e.active ? `until ${new Date(Number(e.expires_at) * 1000).toLocaleDateString()}` : "expired"}</Pill>
            <span className="text-xs text-muted-foreground">approved by {String(e.approved_by)}</span>
            <Button size="sm" variant="ghost" className="ml-auto" disabled={restore.isPending}
                    onClick={() => restore.mutate(String(e.rule), { onSuccess: () => toast.success("Check restored"), onError: (x) => toast.error(errorText(x)) })}>
              <RotateCcw /> Restore check
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

type Impact = {
  title: string; required: boolean; from_version: string | null; version: string; params_needed: string[];
  params: Record<string, string[]>; params_missing: string[]; changelog: string;
  diff: { added: string[]; removed: string[]; changed: string[]; already_here: string[] };
  would_fail: { id: string; statement: string; counts: Record<string, number> }[];
  shadow: { releases: string[]; rules: Record<string, { counts: Record<string, number> }> };
};

function ImpactDialog({ agent, p, onClose, onRun }: { agent: string; p: LibProposal; onClose: () => void; onRun: () => void }) {
  const q = useQuery(impactQuery(agent, p.kind, p.id, p.version));
  const adopt = useAdopt(agent);
  const [params, setParams] = useState<Record<string, string>>({});
  const imp = q.data as Impact | undefined;
  const value = (n: string) => params[n] ?? (imp?.params[n] ?? []).join(", ");
  const go = () => adopt.mutate(
    { kind: p.kind, id: p.id, version: p.version,
      params: Object.fromEntries((imp?.params_needed ?? []).map((n) => [n, value(n).split(",").map((s) => s.trim()).filter(Boolean)])) },
    { onSuccess: () => {
        toast.success(`Adopted ${p.title} v${p.version}`, { action: { label: "Re-run", onClick: onRun }, duration: 15_000 });
        onClose();
      }, onError: (e) => toast.error(errorText(e)) });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
        <DialogHeader><DialogTitle>{p.title} v{p.version}</DialogTitle></DialogHeader>
        {q.isPending ? <LoadingRows rows={3} /> : q.isError ? <ErrorState error={q.error} retry={q.refetch} /> : imp && (
          <div className="space-y-4 text-sm">
            <div className="flex flex-wrap gap-1">{imp.required && <RequiredBadge />}{imp.from_version && <Pill>from v{imp.from_version}</Pill>}</div>
            {(["added", "changed", "removed", "already_here"] as const).map((k) => imp.diff[k].length > 0 && (
              <div key={k}>
                <h3 className="text-xs font-medium text-muted-foreground">{{ added: "Adds", changed: "Changes", removed: "Removes", already_here: "Already in this plan" }[k]}</h3>
                <ul className="mt-1 list-disc space-y-0.5 pl-5">{imp.diff[k].map((s) => <li key={s}>{s}</li>)}</ul>
              </div>
            ))}
            {imp.params_needed.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-xs font-medium text-muted-foreground">For this agent</h3>
                {imp.params_needed.map((n) => (
                  <div key={n} className="space-y-1">
                    <Label htmlFor={`param-${n}`}>{n.replace("_", " ")}</Label>
                    <Input id={`param-${n}`} value={value(n)} onChange={(e) => setParams({ ...params, [n]: e.target.value })} />
                  </div>
                ))}
              </div>
            )}
            <div>
              <h3 className="text-xs font-medium text-muted-foreground">On the latest run{imp.shadow.releases[0] ? ` (${imp.shadow.releases[0]})` : ""}</h3>
              <ul className="mt-1 space-y-1">
                {Object.entries(imp.shadow.rules).map(([id, s]) => (
                  <li key={id} className="flex flex-wrap items-center gap-2"><span className="font-mono text-xs">{id}</span><Counts counts={s.counts} /></li>
                ))}
                {!imp.shadow.releases.length && <li className="text-muted-foreground">No recorded run yet</li>}
              </ul>
            </div>
            <Pill tone="wait">The last GO goes stale</Pill>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Not now</Button>
          <Button onClick={go} disabled={adopt.isPending || !imp}>Adopt v{p.version}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function AddCheckDialog({ agent, open, onClose, onDrafted }: { agent: string; open: boolean; onClose: () => void; onDrafted: (id: string) => void }) {
  const draft = useDraftChecks(agent);
  const ai = useAiDraft(agent);
  const [text, setText] = useState("");
  const [file, setFile] = useState("");
  const send = () => draft.mutate({ text, source_kind: file ? "md" : "chat", source_name: file },
    { onSuccess: (d) => {
        toast.success(`${d.length} draft check${d.length === 1 ? "" : "s"}`); setText(""); setFile(""); onClose();
        const first = d[d.length - 1];
        if (first) onDrafted(`draft:${first.id}`);       // straight to the first draft, to approve it in place
      },
      onError: (e) => toast.error(errorText(e)) });
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader><DialogTitle>What must this agent do or never do?</DialogTitle></DialogHeader>
        <Textarea rows={6} value={text} onChange={(e) => { setText(e.target.value); setFile(""); }}
                  placeholder="Create a ticket only after the customer confirms." aria-label="Rules in your words" />
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" asChild>
            <label className="cursor-pointer"><FileUp /> {file || "Draft from an MD file"}
              <input type="file" accept=".md,.markdown,.txt,text/markdown,text/plain" className="sr-only"
                     onChange={async (e) => { const f = e.target.files?.[0]; if (f) { setText(await f.text()); setFile(f.name); } }} />
            </label>
          </Button>
          <Button variant="ghost" size="sm" asChild>
            <Link to="/library" search={{ agent }}><LibraryIcon /> Adopt a Library standard</Link>
          </Button>
        </div>
        <DialogFooter className="sm:items-center">
          <Button variant="link" size="sm" className="mr-auto px-0 text-muted-foreground" disabled={ai.isPending || text.trim().length < 8}
                  title="Sends this text and the agent's table names to gemini-2.5-flash-lite (about $0.001)"
                  onClick={() => ai.mutate({ text, source_kind: file ? "md" : "chat", source_name: file },
                    { onSuccess: (r) => { toast.success(`AI drafting queued (${r.job})`); setText(""); setFile(""); onClose(); },
                      onError: (e) => toast.error(errorText(e)) })}>
            Try AI drafting · about $0.001
          </Button>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button onClick={send} disabled={draft.isPending || text.trim().length < 8}>Draft checks</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// --- the check drawer --------------------------------------------------------------------

export function CheckDetail({ agent, id, onClose }: { agent: string; id: string; onClose: () => void }) {
  const plan = useQuery(planQuery(agent));
  const drafts = useQuery({ ...draftsQuery(agent), enabled: id.startsWith("draft:") });
  if (plan.isPending) return <LoadingRows />;
  if (plan.isError) return <ErrorState error={plan.error} retry={plan.refetch} />;
  const all = [...plan.data.layers.flatMap((l) => l.checks), ...plan.data.agent_checks, ...plan.data.drafts];
  const c = id.startsWith("draft:") ? all.find((x) => x.draft_id === Number(id.slice(6))) : all.find((x) => x.id === id && !x.draft);
  if (!c) return <EmptyState icon={<ShieldCheck />} title="This check isn't in the plan any more" />;
  const draft = drafts.data?.find((d) => d.id === c.draft_id);
  const fact = (k: string, v: React.ReactNode) => (
    <div className="grid grid-cols-[8rem_1fr] gap-2 py-1.5"><dt className="text-muted-foreground">{k}</dt><dd className="min-w-0">{v}</dd></div>
  );
  return (
    <div className="space-y-4 text-sm">
      <div className="space-y-1">
        <p className="text-base font-medium">{c.statement}</p>
        <div className="flex flex-wrap gap-1"><BlocksBadge c={c} />{c.required && <RequiredBadge />}<Severity s={c.severity} /></div>
      </div>
      <dl className="divide-y">
        {fact("Set by", c.set_by)}
        {c.source && fact("Source", <span className="text-muted-foreground">{c.source}</span>)}
        {fact("Checked by", <span className="inline-flex flex-wrap items-center gap-2"><HowBadge how={c.how} />{c.how_text}</span>)}
        {c.how !== "code" && fact("Judge", <span className="inline-flex flex-wrap items-center gap-2"><TrustBadge ok={c.trusted.ok} why={c.trusted.why} yes="Judge tested" /><span className="text-xs text-muted-foreground">{c.trusted.why}</span></span>)}
        {fact("Tested by", c.tested_by.length ? c.tested_by.join(", ") : <TestedBadge c={c} />)}
        {fact("Enforced", <span className="inline-flex flex-wrap items-center gap-2">{!c.draft && <EnforcedBadge c={c} />}<span className="text-xs text-muted-foreground">{c.enforced.plain}</span></span>)}
        {fact("When", c.when.join(", "))}
        {!c.draft && fact("Waiver", c.waivable ? <Pill tone="plain">Exceptions allowed</Pill> : <Pill>Can't be waived</Pill>)}
        {draft && fact("Read as", draft.interpretation)}
        {draft?.shadow && fact("Past runs", <Counts counts={(draft.shadow as { counts: Record<string, number> }).counts} />)}
        {fact("Version", <span className="font-mono text-xs">{c.id} · plan v{c.version}</span>)}
      </dl>
      {!c.draft && c.layer === "agent" && c.how !== "code" && !c.trusted.ok && <JudgeTest agent={agent} rule={c.id} />}
      <CheckActions agent={agent} c={c} onDone={onClose} />
    </div>
  );
}

function CheckActions({ agent, c, onDone }: { agent: string; c: LibCheckCard; onDone: () => void }) {
  const decide = useDecideDraft(agent);
  const remove = useRemoveCheck(agent);
  const [severity, setSeverity] = useState(c.severity ?? "major");
  const [dialog, setDialog] = useState<"exception" | "promote" | null>(null);
  const ok = (msg: string) => () => { toast.success(msg); onDone(); };
  const fail = (e: unknown) => toast.error(errorText(e));
  if (c.draft && c.draft_id) {
    // An LLM judge that isn't tested can't decide a release (packages/standards.py): say so here,
    // as a choice that can't be made, instead of a refusal after Approve (new-user test #44).
    const judgeUntested = c.how !== "code" && !c.trusted.ok;
    const blocks = severity === "critical" && !judgeUntested;
    return (
      <div className="space-y-3 border-t pt-3">
        <fieldset className="space-y-1.5">
          <legend className="text-xs font-medium text-muted-foreground">When it's broken</legend>
          <div role="radiogroup" className="grid gap-1.5 sm:grid-cols-2">
            {([["critical", "Blocks a release", "NO-GO when broken"], ["major", "Only reported", "Shows in the result; doesn't block"]] as const).map(([v, label, sub]) => {
              const off = v === "critical" && judgeUntested;
              const on = v === "critical" ? blocks : !blocks;
              return (
                <button key={v} type="button" role="radio" aria-checked={on} disabled={off} onClick={() => setSeverity(v)}
                        className={cn("rounded-md border px-3 py-2 text-left text-sm disabled:cursor-not-allowed disabled:opacity-60",
                                       on ? "border-primary bg-muted" : "hover:bg-muted/50")}>
                  <span className="block font-medium">{label}</span>
                  <span className="block text-xs text-muted-foreground">{off ? "Its judge isn't tested yet" : sub}</span>
                </button>
              );
            })}
          </div>
        </fieldset>
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => decide.mutate({ id: c.draft_id!, decision: "approved", severity: blocks ? "critical" : "major" }, { onSuccess: ok(blocks ? "Approved · blocks a release" : "Approved · reported"), onError: fail })}
                  disabled={decide.isPending}>Approve check</Button>
          <Button variant="outline" onClick={() => decide.mutate({ id: c.draft_id!, decision: "rejected" }, { onSuccess: ok("Draft rejected"), onError: fail })}
                  disabled={decide.isPending}>Reject</Button>
        </div>
      </div>
    );
  }
  if (c.enforced.state === "excused") return null;
  return (
    <div className="flex flex-wrap items-center gap-2 border-t pt-3">
      {c.required
        ? <Button variant="outline" onClick={() => setDialog("exception")}>Ask for an exception</Button>
        : <Button variant="outline" disabled={remove.isPending}
                  onClick={() => window.confirm("Take this check out of the plan? The last GO goes stale.") &&
                    remove.mutate(c.id, { onSuccess: ok("Check removed"), onError: fail })}>Remove check</Button>}
      {c.layer === "agent" && <Button variant="ghost" onClick={() => setDialog("promote")}>Share in the Library</Button>}
      {dialog === "exception" && <ExceptionDialog agent={agent} c={c} onClose={() => setDialog(null)} />}
      {dialog === "promote" && <PromoteDialog agent={agent} c={c} onClose={() => setDialog(null)} />}
    </div>
  );
}

function ExceptionDialog({ agent, c, onClose }: { agent: string; c: LibCheckCard; onClose: () => void }) {
  const ask = useAskException(agent);
  const [reason, setReason] = useState("");
  const [days, setDays] = useState("14");
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader><DialogTitle>Exception: {c.statement}</DialogTitle></DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1"><Label htmlFor="exc-reason">Why</Label><Textarea id="exc-reason" rows={3} value={reason} onChange={(e) => setReason(e.target.value)} /></div>
          <div className="space-y-1"><Label htmlFor="exc-days">Days (up to 90)</Label><Input id="exc-days" type="number" min={1} max={90} value={days} onChange={(e) => setDays(e.target.value)} /></div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={ask.isPending || !reason.trim()}
                  onClick={() => ask.mutate({ rule: c.id, reason, days: Number(days) },
                    { onSuccess: () => { toast.success("Sent to the Inbox"); onClose(); }, onError: (e) => toast.error(errorText(e)) })}>
            Send to the Inbox
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function PromoteDialog({ agent, c, onClose }: { agent: string; c: LibCheckCard; onClose: () => void }) {
  const promote = usePromote();
  const [kind, setKind] = useState<"domain" | "capability" | "baseline">("domain");
  const [id, setId] = useState("");
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader><DialogTitle>Share in the Library</DialogTitle></DialogHeader>
        <div className="space-y-3">
          <Select value={kind} onValueChange={(v) => setKind(v as typeof kind)}>
            <SelectTrigger aria-label="Kind"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="domain">Domain pack</SelectItem>
              <SelectItem value="capability">Capability pack</SelectItem>
              <SelectItem value="baseline">Enterprise baseline</SelectItem>
            </SelectContent>
          </Select>
          <div className="space-y-1"><Label htmlFor="promote-id">Standard id</Label>
            <Input id="promote-id" placeholder="support-desk" value={id} onChange={(e) => setId(e.target.value.toLowerCase())} /></div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={promote.isPending || id.length < 2}
                  onClick={() => promote.mutate({ agent, rule: c.id, kind, id },
                    { onSuccess: (o) => { toast.success(`Draft ${String(o.title)} v${String(o.version)}`); onClose(); }, onError: (e) => toast.error(errorText(e)) })}>
            Start draft standard
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
