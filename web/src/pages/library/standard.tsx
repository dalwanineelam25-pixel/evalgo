// One org standard (baseline, capability pack or domain pack) in the Library drawer, as one path
// (Step 2f, job card R1). Persona: CISO, head of engineering, head of product. Job: say what every
// agent (or some agents) must do from now on, see who approves exceptions, see what publishing
// does to each agent, and get a second person to publish it. Then see each agent adopt it.
// The backend decides what EvalGo can check, who may approve and what the gate refuses.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Lock, Plus, Send, Trash2, UserCheck } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { catalogQuery, impactQuery, objectQuery, useAdopt, useRequestPublish, useRetire } from "@/api/checks";
import type { LibCatalogItem } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { agentsSummaryQuery } from "@/api/ux";
import { Counts, Pill, RequiredBadge, Severity, StatusBadge } from "@/components/checks/badges";
import { DecisionBadge } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { usePersona, type Persona } from "@/lib/persona";
import { appliesTo, approversQuery, slug, useAddStandardCheck, useSaveStandard } from "./api";

export const STANDARD_KINDS = ["baseline", "capability", "domain"];

type Rule = { id: string; statement: string; severity: string; non_waivable?: boolean };
type Affected = { agent: string; why: string; adopted: string | null; params_missing: string[]; scores: Record<string, Record<string, number>> };
type Validation = { all_checkable: boolean; changes: string[]; previous: string | null;
  checks: { id: string; statement: string; ok: boolean; machine: string }[]; affected: Affected[] };
type Scope = "all" | "records" | "agents";

const OWNER: Partial<Record<Persona, string>> = { ciso: "CISO / risk", head_eng: "Head of engineering", head_product: "Head of product" };
const KIND_OF: Record<Scope, string> = { all: "baseline", records: "capability", agents: "domain" };

function scopeOf(a: Record<string, unknown>): Scope {
  return a.all ? "all" : a.capability ? "records" : "agents";
}

function appliesFor(scope: Scope, agents: string[]): Record<string, unknown> {
  return scope === "all" ? { all: true } : scope === "records" ? { capability: "changes_records" } : { agents };
}

/** Every agent · Agents that change records · Chosen agents (a list to tick). */
function AppliesPicker({ scope, onScope, picked, onPicked }: {
  scope: Scope; onScope: (s: Scope) => void; picked: string[]; onPicked: (a: string[]) => void;
}) {
  const agents = useQuery(agentsSummaryQuery).data ?? [];
  return (
    <fieldset className="space-y-2">
      <legend className="mb-1 text-sm font-medium">Applies to</legend>
      <RadioGroup value={scope} onValueChange={(v) => onScope(v as Scope)}>
        {([["all", "Every agent"], ["records", "Agents that change records"], ["agents", "Chosen agents"]] as const).map(([v, l]) => (
          <Label key={v} className="flex items-center gap-2 font-normal"><RadioGroupItem value={v} /> {l}</Label>
        ))}
      </RadioGroup>
      {scope === "agents" && (
        <div className="grid max-h-40 grid-cols-2 gap-1 overflow-y-auto rounded-md border p-2">
          {agents.map((a) => (
            <Label key={a.name} className="flex items-center gap-2 font-normal">
              <Checkbox checked={picked.includes(a.name)}
                        onCheckedChange={(c) => onPicked(c ? [...picked, a.name] : picked.filter((x) => x !== a.name))} />
              <span className="truncate">{a.name}</span>
            </Label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

export function NewStandardDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (kind: string, id: string) => void }) {
  const persona = usePersona();
  const cat = useQuery(catalogQuery);
  const save = useSaveStandard();
  const [name, setName] = useState("");
  const [scope, setScope] = useState<Scope>("all");
  const [picked, setPicked] = useState<string[]>([]);
  const [required, setRequired] = useState(true);
  const kind = KIND_OF[scope];
  const id = slug(name, (cat.data ?? []).filter((c) => c.kind === kind).map((c) => c.id));
  const ready = name.trim().length >= 3 && (scope !== "agents" || picked.length > 0);
  const create = () => save.mutate(
    { kind, oid: id, fields: { title: name.trim(), required, applies_to: appliesFor(scope, picked), rules: [],
                               ...(OWNER[persona] ? { owner: OWNER[persona] } : {}) } },
    { onSuccess: () => { toast.success("Draft created"); onCreated(kind, id); }, onError: (e) => toast.error(errorText(e)) });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader><DialogTitle>New standard</DialogTitle></DialogHeader>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (ready) create(); }}>
          <div className="space-y-1">
            <Label htmlFor="std-name">Name</Label>
            <Input id="std-name" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="No personal data in replies" />
          </div>
          <AppliesPicker scope={scope} onScope={setScope} picked={picked} onPicked={setPicked} />
          <Label className="flex items-center gap-2 font-normal">
            <Checkbox checked={required} onCheckedChange={(c) => setRequired(c === true)} /> Required by organization
          </Label>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>Cancel</Button>
            <Button type="submit" disabled={!ready || save.isPending}>Create draft</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function Step({ n, title, aside, children }: { n: number; title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="space-y-2" aria-label={title}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex size-5 items-center justify-center rounded-full bg-muted text-xs font-medium tabular-nums">{n}</span>
        <h3 className="text-sm font-medium">{title}</h3>
        {aside && <div className="ml-auto flex items-center gap-2">{aside}</div>}
      </div>
      {children}
    </section>
  );
}

export function StandardPanel({ kind, oid, version, onVersion }: { kind: string; oid: string; version?: string; onVersion: (v: string) => void }) {
  const cat = useQuery(catalogQuery);
  const item = cat.data?.find((c) => c.kind === kind && c.id === oid);
  const v = version ?? (item?.drafts[0]?.version as string | undefined) ?? item?.latest ?? item?.versions.at(-1)?.version;
  const q = useQuery({ ...objectQuery(kind, oid, v ?? ""), enabled: !!v });
  if (cat.isPending || (v && q.isPending)) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  if (!item || !q.data) return <ErrorState error={new Error("This standard isn't in the Library.")} />;
  const o = q.data.object as Record<string, unknown> & { status: string; version: string; rules?: Rule[]; title: string };
  const val = q.data.validation as Validation | null;
  const draft = o.status === "draft";
  const rules = o.rules ?? [];
  return (
    <div className="space-y-6 text-sm">
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={o.status} />
          {o.required ? <RequiredBadge why="Agents must adopt it: until they do, the gate refuses their GO" /> : <Pill>Optional</Pill>}
          <span className="text-xs text-muted-foreground">{String(o.owner ?? item.owner)}</span>
        </div>
        {item.versions.length > 1 && (
          <div className="flex flex-wrap gap-1" role="group" aria-label="Version">
            {item.versions.map((x) => (
              <Button key={x.version} size="sm" variant={x.version === o.version ? "secondary" : "ghost"} onClick={() => onVersion(x.version)}>
                v{x.version}{x.status !== "published" && <span className="text-xs text-muted-foreground">{x.status.replace("_", " ")}</span>}
              </Button>
            ))}
          </div>
        )}
      </div>
      {o.status === "in_review" && <Waiting />}
      <Step n={1} title="Requires" aside={<span className="text-xs tabular-nums text-muted-foreground">{rules.length} check{rules.length === 1 ? "" : "s"}</span>}>
        <Checks kind={kind} oid={oid} version={o.version} rules={rules} editable={draft} val={val} />
      </Step>
      <Step n={2} title="Applies to">
        <Applies kind={kind} oid={oid} version={o.version} applies={(o.applies_to ?? {}) as Record<string, unknown>}
                 required={!!o.required} editable={draft} />
      </Step>
      <Step n={3} title="Exceptions">
        <Exceptions rules={rules} active={item.exceptions} />
      </Step>
      <Step n={4} title={o.status === "published" || o.status === "retired" ? "Agents" : "Effect on agents"}>
        {o.status === "published" || o.status === "retired"
          ? <Rollout item={item} version={o.version} />
          : <Effect val={val} required={!!o.required} />}
      </Step>
      <Actions kind={kind} oid={oid} o={o} val={val} onVersion={onVersion} />
    </div>
  );
}

function Waiting() {
  const q = useQuery(approversQuery);
  const who = q.data?.approvers.find((a) => a.action === "standard.publish");
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-review/40 bg-review-bg px-3 py-2">
      <UserCheck className="size-4 text-review" aria-hidden />
      <span className="font-medium">Waiting for a second person</span>
      {q.data && !q.data.sign_in && <Pill tone="wait" tip="One local operator holds every role, so nobody can be the second person yet">Sign-in off</Pill>}
      {who && <span className="w-full text-xs text-muted-foreground">{who.roles.join(" · ")}</span>}
      <Button size="sm" variant="outline" className="ml-auto" asChild><Link to="/inbox">Open Inbox</Link></Button>
    </div>
  );
}

function Checks({ kind, oid, version, rules, editable, val }: {
  kind: string; oid: string; version: string; rules: Rule[]; editable: boolean; val: Validation | null;
}) {
  const save = useSaveStandard();
  const add = useAddStandardCheck();
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const machine = new Map((val?.checks ?? []).map((c) => [c.id, c]));
  const put = (next: Rule[]) => save.mutate({ kind, oid, version, fields: { rules: next } }, { onError: (e) => toast.error(errorText(e)) });
  const submit = () => add.mutate({ kind, oid, version, text }, {
    onSuccess: (d) => { setText(""); setProblem(null); toast.success("Check added", { description: d.interpretation }); },
    onError: (e) => setProblem(errorText(e)),
  });
  return (
    <div className="space-y-2">
      {rules.length > 0 ? (
        <ul className="divide-y rounded-lg border">
          {rules.map((r, i) => {
            const m = machine.get(r.id);
            return (
              <li key={r.id} className="space-y-1.5 px-3 py-2">
                <div className="flex items-start gap-2">
                  <span className="min-w-0 flex-1">{r.statement}</span>
                  {editable && (
                    <Button size="icon" variant="ghost" className="size-7" aria-label={`Remove “${r.statement}”`} disabled={save.isPending}
                            onClick={() => put(rules.filter((_, j) => j !== i))}><Trash2 /></Button>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {editable ? (
                    <Select value={r.severity} onValueChange={(s) => put(rules.map((x, j) => (j === i ? { ...x, severity: s } : x)))}>
                      <SelectTrigger size="sm" className="h-7 w-28" aria-label="Severity"><SelectValue /></SelectTrigger>
                      <SelectContent>{["critical", "major", "minor"].map((s) => <SelectItem key={s} value={s}>{s}</SelectItem>)}</SelectContent>
                    </Select>
                  ) : <Severity s={r.severity} />}
                  {editable ? (
                    <Label className="flex items-center gap-1.5 text-xs font-normal">
                      <Checkbox checked={!!r.non_waivable}
                                onCheckedChange={(c) => put(rules.map((x, j) => (j === i ? { ...x, non_waivable: c === true || undefined } : x)))} />
                      Can't be waived
                    </Label>
                  ) : r.non_waivable && <Pill tone="plain" icon={<Lock aria-hidden />}>Can't be waived</Pill>}
                  {m && !m.ok && <Pill tone="nogo" tip={m.machine}>Can't be checked yet</Pill>}
                </div>
              </li>
            );
          })}
        </ul>
      ) : !editable && <p className="text-muted-foreground">No checks</p>}
      {editable && (
        <form className="space-y-1.5" onSubmit={(e) => { e.preventDefault(); if (text.trim().length >= 8) submit(); }}>
          <div className="flex gap-2">
            <Input value={text} onChange={(e) => { setText(e.target.value); setProblem(null); }} aria-label="A check, in your words"
                   placeholder={rules.length ? "Add another check" : "Never put a password or card number in a reply"} aria-invalid={!!problem} />
            <Button type="submit" variant={rules.length ? "outline" : "default"} disabled={text.trim().length < 8 || add.isPending}><Plus /> Add check</Button>
          </div>
          {problem && <p role="alert" className="text-xs text-nogo">{problem}</p>}
        </form>
      )}
    </div>
  );
}

function Applies({ kind, oid, version, applies, required, editable }: {
  kind: string; oid: string; version: string; applies: Record<string, unknown>; required: boolean; editable: boolean;
}) {
  const save = useSaveStandard();
  const [editing, setEditing] = useState(false);
  const [scope, setScope] = useState<Scope>(scopeOf(applies));
  const [picked, setPicked] = useState<string[]>(Array.isArray(applies.agents) ? (applies.agents as string[]) : []);
  const put = (fields: Record<string, unknown>, done?: () => void) =>
    save.mutate({ kind, oid, version, fields }, { onSuccess: done, onError: (e) => toast.error(errorText(e)) });
  // A standard's kind follows from what it applies to; changing that means a new standard.
  const fits = KIND_OF[scope] === kind;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span>{appliesTo(applies)}</span>
        {editable && !editing && <Button size="sm" variant="ghost" className="h-7" onClick={() => setEditing(true)}>Change</Button>}
      </div>
      {editing && (
        <div className="space-y-2 rounded-lg border p-3">
          <AppliesPicker scope={scope} onScope={setScope} picked={picked} onPicked={setPicked} />
          {!fits && <p className="text-xs text-wait">That's a different kind of standard: start a new one</p>}
          <div className="flex gap-2">
            <Button size="sm" disabled={!fits || save.isPending || (scope === "agents" && !picked.length)}
                    onClick={() => put({ applies_to: appliesFor(scope, picked) }, () => setEditing(false))}>Save</Button>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
          </div>
        </div>
      )}
      {editable && (
        <Label className="flex items-center gap-2 font-normal">
          <Checkbox checked={required} disabled={save.isPending} onCheckedChange={(c) => put({ required: c === true })} /> Required by organization
        </Label>
      )}
    </div>
  );
}

function Exceptions({ rules, active }: { rules: Rule[]; active: number }) {
  const q = useQuery(approversQuery);
  const exc = q.data?.approvers.find((a) => a.action === "exception.approve");
  const locked = rules.filter((r) => r.non_waivable).length;
  return (
    <dl className="grid grid-cols-[8rem_1fr] gap-x-2 gap-y-1.5">
      <dt className="text-muted-foreground">Approved by</dt>
      <dd className="flex flex-wrap items-center gap-1.5">
        {exc ? exc.roles.join(" or ") : "…"}
        {exc?.second_person && <Pill tone="plain" icon={<UserCheck aria-hidden />} tip="The person who asks can never approve">Second person</Pill>}
        {q.data && !q.data.sign_in && <Pill tone="wait" tip="One local operator holds every role, so nobody can be the second person yet">Sign-in off</Pill>}
        <Link to="/settings" search={{ section: "people" }} className="text-xs underline underline-offset-4">People and access</Link>
      </dd>
      <dt className="text-muted-foreground">Longest</dt><dd>90 days</dd>
      {locked > 0 && <><dt className="text-muted-foreground">No exception</dt><dd>{locked} check{locked === 1 ? "" : "s"}</dd></>}
      {active > 0 && <><dt className="text-muted-foreground">Active now</dt><dd>{active}</dd></>}
    </dl>
  );
}

function sum(scores: Record<string, Record<string, number>>): Record<string, number> {
  const out: Record<string, number> = {};
  Object.values(scores).forEach((c) => Object.entries(c).forEach(([k, n]) => { out[k] = (out[k] ?? 0) + n; }));
  return out;
}

/** Before publishing: every agent it applies to, how its latest run scores, and what publishing does. */
function Effect({ val, required }: { val: Validation | null; required: boolean }) {
  const dots = new Map((useQuery(agentsSummaryQuery).data ?? []).map((a) => [a.name, a]));
  if (!val) return <LoadingRows rows={2} />;
  if (!val.affected.length) return <p className="text-muted-foreground">No agent yet</p>;
  return (
    <ul className="divide-y rounded-lg border">
      {val.affected.map((a) => {
        const now = dots.get(a.agent);
        return (
          <li key={a.agent} className="space-y-1 px-3 py-2">
            <div className="flex flex-wrap items-center gap-2">
              <Link to="/agents/$name" params={{ name: a.agent }} className="font-medium hover:underline">{a.agent}</Link>
              {now && <DecisionBadge decision={now.decision} />}
              <span className="text-xs text-muted-foreground">{a.why}</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {a.params_missing.length > 0
                ? <Pill tone="wait" tip="Its team names these when it adopts">Needs {a.params_missing.join(", ").replace(/_/g, " ")}</Pill>
                : <Counts counts={sum(a.scores)} />}
              {required && !a.adopted && <Pill tone="wait" tip="Until its team adopts it, the gate refuses this agent's GO">Must adopt</Pill>}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** After publishing: each agent it applies to, adopted or not, with its impact one click away. */
function Rollout({ item, version }: { item: LibCatalogItem; version: string }) {
  const [open, setOpen] = useState<string | null>(null);
  const rows = [
    ...item.not_adopted.map((agent) => ({ agent, state: "missing" as const, on: null as string | null })),
    ...item.used_by.map((u) => ({ agent: u.agent, state: item.not_on_latest.includes(u.agent) ? "behind" as const : "current" as const, on: u.version })),
  ];
  if (!rows.length) return <p className="text-muted-foreground">No agent yet</p>;
  return (
    <>
      <ul className="divide-y rounded-lg border">
        {rows.map((r) => (
          <li key={r.agent} className="flex flex-wrap items-center gap-2 px-3 py-2">
            <Link to="/agents/$name" params={{ name: r.agent }} className="font-medium hover:underline">{r.agent}</Link>
            {r.state === "current" && <Pill tone="go">Adopted v{r.on}</Pill>}
            {r.state === "behind" && <Pill tone="wait" tip="The gate still accepts its GO; the newer checks aren't in its plan">On v{r.on}</Pill>}
            {r.state === "missing" && (item.required
              ? <Pill tone="nogo" tip="Until its team adopts it, the gate refuses this agent's GO">Not adopted · gate refuses its GO</Pill>
              : <Pill>Not adopted</Pill>)}
            {r.state !== "current" && item.latest === version && (
              <Button size="sm" variant="outline" className="ml-auto h-7" onClick={() => setOpen(r.agent)}>Review impact</Button>
            )}
          </li>
        ))}
      </ul>
      {open && <ImpactDialog agent={open} item={item} version={version} onClose={() => setOpen(null)} />}
    </>
  );
}

type Impact = {
  params_needed: string[]; params: Record<string, string[]>; params_missing: string[];
  diff: { added: string[]; removed: string[]; changed: string[]; already_here: string[] };
  would_fail: { id: string; statement: string; counts: Record<string, number> }[]; from_version: string | null;
};

/** The same impact the agent's own Evaluation tab shows, opened from the standard. */
function ImpactDialog({ agent, item, version, onClose }: { agent: string; item: LibCatalogItem; version: string; onClose: () => void }) {
  const q = useQuery(impactQuery(agent, item.kind, item.id, version));
  const adopt = useAdopt(agent);
  const [params, setParams] = useState<Record<string, string>>({});
  const imp = q.data as Impact | undefined;
  const value = (n: string) => params[n] ?? (imp?.params[n] ?? []).join(", ");
  const go = () => adopt.mutate(
    { kind: item.kind, id: item.id, version,
      params: Object.fromEntries((imp?.params_needed ?? []).map((n) => [n, value(n).split(",").map((s) => s.trim()).filter(Boolean)])) },
    { onSuccess: () => { toast.success(`${agent} adopted ${item.title} v${version}`); onClose(); }, onError: (e) => toast.error(errorText(e)) });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader><DialogTitle>{agent} · {item.title} v{version}</DialogTitle></DialogHeader>
        {q.isPending ? <LoadingRows rows={3} /> : q.isError ? <ErrorState error={q.error} retry={q.refetch} /> : imp && (
          <div className="space-y-4 text-sm">
            {(["added", "changed", "removed", "already_here"] as const).map((k) => imp.diff[k].length > 0 && (
              <div key={k}>
                <h4 className="text-xs font-medium text-muted-foreground">{{ added: "Adds", changed: "Changes", removed: "Removes", already_here: "Already in its plan" }[k]}</h4>
                <ul className="mt-1 list-disc space-y-0.5 pl-5">{imp.diff[k].map((s) => <li key={s}>{s}</li>)}</ul>
              </div>
            ))}
            {imp.params_needed.map((n) => (
              <div key={n} className="space-y-1">
                <Label htmlFor={`p-${n}`}>{n.replace(/_/g, " ")}</Label>
                <Input id={`p-${n}`} value={value(n)} onChange={(e) => setParams({ ...params, [n]: e.target.value })} />
              </div>
            ))}
            <div>
              <h4 className="text-xs font-medium text-muted-foreground">On its latest run</h4>
              {imp.would_fail.length
                ? <ul className="mt-1 space-y-1">{imp.would_fail.map((f) => <li key={f.id} className="flex flex-wrap items-center gap-2">{f.statement} <Counts counts={f.counts} /></li>)}</ul>
                : <p className="mt-1">Nothing would fail</p>}
            </div>
            <Pill tone="wait">Its last GO goes stale</Pill>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" asChild><Link to="/agents/$name" params={{ name: agent }} search={{ tab: "evaluation" }}>Open its plan</Link></Button>
          <Button onClick={go} disabled={adopt.isPending || !imp}>Adopt v{version}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Actions({ kind, oid, o, val, onVersion }: {
  kind: string; oid: string; o: { status: string; version: string; rules?: Rule[] }; val: Validation | null; onVersion: (v: string) => void;
}) {
  const publish = useRequestPublish();
  const retire = useRetire();
  const save = useSaveStandard();
  const rules = o.rules ?? [];
  if (o.status === "draft") {
    const why = !rules.length ? "Add a check first" : val && !val.all_checkable ? "A check can't be checked yet" : null;
    return (
      <div className="flex flex-wrap items-center gap-2 border-t pt-3">
        <Button disabled={!!why || publish.isPending}
                onClick={() => publish.mutate({ kind, oid, version: o.version },
                  { onSuccess: () => toast.success("Sent to a second person"), onError: (e) => toast.error(errorText(e)) })}>
          <Send /> Request publish
        </Button>
        {why && <span className="text-xs text-muted-foreground">{why}</span>}
      </div>
    );
  }
  if (o.status !== "published") return null;
  return (
    <div className="flex flex-wrap gap-2 border-t pt-3">
      <Button variant="outline" disabled={save.isPending}
              onClick={() => save.mutate({ kind, oid, version: o.version, fields: {} },
                { onSuccess: (d) => { toast.success(`Draft v${d.version}`); onVersion(d.version); }, onError: (e) => toast.error(errorText(e)) })}>
        Edit as a new version
      </Button>
      <Button variant="ghost" disabled={retire.isPending} onClick={() => {
        const reason = window.prompt("Why retire this version?");
        if (reason) retire.mutate({ kind, oid, version: o.version, reason }, { onSuccess: () => toast.success("Retired"), onError: (e) => toast.error(errorText(e)) });
      }}>Retire v{o.version}</Button>
    </div>
  );
}
