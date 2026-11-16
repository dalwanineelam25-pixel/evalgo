// One Library standard, scenario pack or release policy, in the drawer: versions, checks,
// who adopted it, and for a draft the validation a reviewer needs before publishing (UX §11.2).
import { useQuery } from "@tanstack/react-query";
import { Lock } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { catalogQuery, objectQuery, useRequestPublish, useRetire, useSaveDraft } from "@/api/checks";
import { errorText } from "@/api/queries";
import { Counts, Pill, RequiredStatus, Severity, StatusBadge } from "@/components/checks/badges";
import { ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

type Rule = { id: string; statement: string; severity: string; non_waivable?: boolean; source?: string };
type Scenario = { id: string; goal: string; user_turns: string[]; expected: string };
type Validation = {
  all_checkable: boolean; changes: string[]; previous: string | null; migration: string;
  checks: { id: string; statement: string; ok: boolean; machine: string }[];
  affected: { agent: string; why: string; adopted: string | null; params_missing: string[]; scores: Record<string, Record<string, number>> }[];
};

function appliesTo(a: Record<string, unknown>): string {
  if (a.all) return "Every agent";
  const parts = [];
  if (a.capability) parts.push(`Agents that can ${String(a.capability).replace(/_/g, " ")}`);
  if (a.domain) parts.push(String(a.domain).replace(/-/g, " "));
  if (Array.isArray(a.agents) && a.agents.length) parts.push(a.agents.join(", "));
  return parts.join(" · ") || "No agent yet";
}

const POLICY: Record<string, [string, boolean]> = {
  min_critical_trials: ["Passing trials per critical check, at least", true],
  non_waivable: ["Can't be waived", true],
  judge_trust_floor: ["Judge trust floor", true],
  waiver_approver: ["Who approves waivers", false],
  review_within_days: ["Days to decide a review", false],
};

export function ObjectPanel({ kind, oid, version, onVersion }: { kind: string; oid: string; version?: string; onVersion: (v: string) => void }) {
  const cat = useQuery(catalogQuery);
  const item = cat.data?.find((c) => c.kind === kind && c.id === oid);
  const v = version ?? item?.drafts[0]?.version as string | undefined ?? item?.latest ?? item?.versions.at(-1)?.version;
  const q = useQuery({ ...objectQuery(kind, oid, v ?? ""), enabled: !!v });
  const publish = useRequestPublish();
  const retire = useRetire();
  if (cat.isPending || (v && q.isPending)) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  if (!item || !q.data) return <ErrorState error={new Error("This object isn't in the Library.")} />;
  const o = q.data.object as Record<string, unknown> & { status: string; version: string; rules?: Rule[]; scenarios?: Scenario[]; policy?: Record<string, unknown> };
  const val = q.data.validation as Validation | null;
  const done = (msg: string) => ({ onSuccess: () => toast.success(msg), onError: (e: unknown) => toast.error(errorText(e)) });
  return (
    <div className="space-y-5 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge status={o.status} />{item.required && <RequiredStatus notAdopted={item.not_adopted.length} bindingFrom={item.binding_from} />}
        <span className="text-xs text-muted-foreground">{String(o.owner ?? item.owner)}</span>
      </div>
      <div className="flex flex-wrap gap-1" role="group" aria-label="Version">
        {item.versions.map((x) => (
          <Button key={x.version} size="sm" variant={x.version === o.version ? "secondary" : "ghost"} onClick={() => onVersion(x.version)}>
            v{x.version}{x.status !== "published" && <span className="text-xs text-muted-foreground">{x.status.replace("_", " ")}</span>}
          </Button>
        ))}
      </div>
      <dl className="grid grid-cols-[7rem_1fr] gap-x-2 gap-y-1">
        <dt className="text-muted-foreground">Applies to</dt><dd>{appliesTo((o.applies_to ?? {}) as Record<string, unknown>)}</dd>
        {o.changelog ? <><dt className="text-muted-foreground">Changes</dt><dd>{String(o.changelog)}</dd></> : null}
        {o.published_by ? <><dt className="text-muted-foreground">Published by</dt><dd>{String(o.published_by)}</dd></> : null}
        <dt className="text-muted-foreground">Digest</dt><dd className="truncate font-mono text-xs">{q.data.sha256.slice(0, 16)}</dd>
      </dl>
      {(o.rules?.length ?? 0) > 0 && (
        <div>
          <h3 className="mb-1 text-xs font-medium text-muted-foreground">Checks</h3>
          <ul className="divide-y rounded-lg border">
            {o.rules!.map((r) => (
              <li key={r.id} className="flex flex-wrap items-center gap-2 px-3 py-2">
                <span className="min-w-0 flex-1">{r.statement}</span><Severity s={r.severity} />
                {r.non_waivable && <Pill tone="plain" icon={<Lock aria-hidden />}>Can't be waived</Pill>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {o.policy && (
        <ul className="divide-y rounded-lg border">
          {Object.entries(o.policy).map(([k, x]) => (
            <li key={k} className="flex flex-wrap items-center gap-2 px-3 py-2">
              <span className="min-w-0 flex-1">{POLICY[k]?.[0] ?? k}</span>
              <span className="font-mono text-xs">{typeof x === "object" ? (Array.isArray(x) ? x.join(", ") : Object.entries(x as object).map(([a, b]) => `${a} ${b}`).join(" · ")) : String(x)}</span>
              {POLICY[k]?.[1] ? <Pill tone="go">Enforced</Pill> : <Pill>Not enforced</Pill>}
            </li>
          ))}
        </ul>
      )}
      {(o.scenarios?.length ?? 0) > 0 && (
        <ul className="divide-y rounded-lg border">
          {o.scenarios!.map((sc) => (
            <li key={sc.id} className="px-3 py-2"><p className="font-medium">{sc.goal}</p><p className="text-xs text-muted-foreground">{sc.user_turns[0]}</p></li>
          ))}
        </ul>
      )}
      <div>
        <h3 className="mb-1 text-xs font-medium text-muted-foreground">Adoption</h3>
        <ul className="space-y-1">
          {item.used_by.map((u) => (
            <li key={u.agent} className="flex items-center gap-2"><span>{u.agent}</span><span className="font-mono text-xs">v{u.version}</span>
              {item.not_on_latest.includes(u.agent) && <Pill tone="wait">behind</Pill>}</li>
          ))}
          {item.not_adopted.map((a) => <li key={a} className="flex items-center gap-2"><span>{a}</span><Pill tone="wait">not adopted</Pill></li>)}
          {!item.used_by.length && !item.not_adopted.length && <li className="text-muted-foreground">No agent yet</li>}
        </ul>
      </div>
      {val && o.status !== "published" && (
        <div className="space-y-2">
          <h3 className="text-xs font-medium text-muted-foreground">Validation</h3>
          {val.checks.filter((c) => !c.ok).map((c) => <p key={c.id}><Pill tone="nogo">{c.machine}</Pill> {c.statement}</p>)}
          {val.changes.length > 0 && <p><span className="text-muted-foreground">Since v{val.previous}: </span>{val.changes.join(", ")}</p>}
          <ul className="divide-y rounded-lg border">
            {val.affected.map((a) => (
              <li key={a.agent} className="space-y-1 px-3 py-2">
                <div className="flex flex-wrap items-center gap-2"><span className="font-medium">{a.agent}</span><span className="text-xs text-muted-foreground">{a.why}</span>
                  {a.params_missing.length > 0 && <Pill tone="wait">needs {a.params_missing.join(", ")}</Pill>}</div>
                {Object.entries(a.scores).map(([id, c]) => <div key={id} className="flex flex-wrap items-center gap-2"><span className="font-mono text-xs">{id}</span><Counts counts={c} /></div>)}
              </li>
            ))}
            {!val.affected.length && <li className="px-3 py-2 text-muted-foreground">No agent affected</li>}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap gap-2 border-t pt-3">
        {o.status === "draft" && <Button disabled={publish.isPending} onClick={() => publish.mutate({ kind, oid, version: o.version }, done("Sent to the Inbox for review"))}>Request publish</Button>}
        {o.status === "in_review" && <Pill tone="review">Waiting in the Inbox</Pill>}
        {o.status === "published" && (
          <Button variant="outline" disabled={retire.isPending} onClick={() => {
            const reason = window.prompt("Why retire this version?");
            if (reason) retire.mutate({ kind, oid, version: o.version, reason }, done("Retired"));
          }}>Retire v{o.version}</Button>
        )}
      </div>
    </div>
  );
}

export function NewStandardDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (kind: string, id: string) => void }) {
  const save = useSaveDraft();
  const [kind, setKind] = useState("domain");
  const [id, setId] = useState("");
  const [title, setTitle] = useState("");
  const [required, setRequired] = useState(false);
  const [scope, setScope] = useState("all");
  const [value, setValue] = useState("");
  const applies = scope === "all" ? { all: true } : scope === "capability" ? { capability: "changes_records" } : { domain: value };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader><DialogTitle>New standard</DialogTitle></DialogHeader>
        <div className="space-y-3">
          <Select value={kind} onValueChange={setKind}>
            <SelectTrigger aria-label="Kind"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="baseline">Enterprise baseline</SelectItem>
              <SelectItem value="capability">Capability pack</SelectItem>
              <SelectItem value="domain">Domain pack</SelectItem>
            </SelectContent>
          </Select>
          <div className="space-y-1"><Label htmlFor="std-title">Title</Label><Input id="std-title" value={title} onChange={(e) => setTitle(e.target.value)} /></div>
          <div className="space-y-1"><Label htmlFor="std-id">Id</Label><Input id="std-id" placeholder="support-desk" value={id} onChange={(e) => setId(e.target.value.toLowerCase())} /></div>
          <Select value={scope} onValueChange={setScope}>
            <SelectTrigger aria-label="Applies to"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Every agent</SelectItem>
              <SelectItem value="capability">Agents that change records</SelectItem>
              <SelectItem value="domain">A domain</SelectItem>
            </SelectContent>
          </Select>
          {scope === "domain" && <Input aria-label="Domain" placeholder="customer-billing" value={value} onChange={(e) => setValue(e.target.value)} />}
          <Label className="flex items-center gap-2"><Checkbox checked={required} onCheckedChange={(c) => setRequired(c === true)} /> Required by organization</Label>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={save.isPending || id.length < 2 || !title.trim()}
                  onClick={() => save.mutate({ kind, oid: id, fields: { title, required, applies_to: applies, rules: [] } },
                    { onSuccess: () => { toast.success("Draft created"); onCreated(kind, id); }, onError: (e) => toast.error(errorText(e)) })}>
            Create draft
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
