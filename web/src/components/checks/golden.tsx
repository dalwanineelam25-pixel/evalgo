// The golden set by kind: core, regression and the protected holdout (UX §6.4). Size and what
// each conversation tests are always visible; a check no conversation tests shows as a gap.
import { useQuery } from "@tanstack/react-query";
import { Eye, Lock, MessagesSquare, PackagePlus } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { catalogQuery, goldenQuery, holdoutQuery, qualityQuery, revealHoldout, useAdoptPack, useRedact, useSetKind } from "@/api/checks";
import type { GoldenCaseOut } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { KindBadge, Pill } from "./badges";

const KINDS = ["all", "core", "regression", "holdout"] as const;
export type GoldenFilter = (typeof KINDS)[number];

export function GoldenSection({ agent, filter, onFilter, onOpen }: {
  agent: string; filter: GoldenFilter; onFilter: (k: GoldenFilter) => void; onOpen: (id: string) => void;
}) {
  const q = useQuery(goldenQuery(agent));
  const quality = useQuery(qualityQuery(agent));
  const [packs, setPacks] = useState(false);
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const g = q.data;
  const rows = g.cases.filter((c) => filter === "all" || c.kind === filter);
  const issues = (quality.data?.issues as { scenario: string; kind: string; detail: string }[] | undefined) ?? [];
  return (
    <section className="space-y-3" aria-labelledby="golden-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="golden-title" className="font-semibold">Golden set <span className="font-normal tabular-nums text-muted-foreground">{g.size}</span></h2>
        <div className="flex flex-wrap gap-1" role="group" aria-label="Kind">
          {KINDS.map((k) => (
            <Button key={k} size="sm" variant={filter === k ? "secondary" : "ghost"} onClick={() => onFilter(k)}>
              {k === "all" ? "All" : k[0].toUpperCase() + k.slice(1)}
              {k !== "all" && <span className="tabular-nums text-muted-foreground">{g.by_kind[k] ?? 0}</span>}
            </Button>
          ))}
        </div>
        {issues.length > 0 && <Pill tone="wait" tip={issues.map((i) => `${i.scenario}: ${i.detail}`).join(" · ")}>{issues.length} quality issues</Pill>}
        <Button size="sm" variant="outline" className="ml-auto" onClick={() => setPacks(true)}><PackagePlus /> Add from a pack</Button>
      </div>
      {g.untested_checks.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Pill tone="wait">{g.untested_checks.length} untested</Pill>
          {g.untested_checks.map((c) => <span key={c} className="font-mono text-xs text-muted-foreground">{c}</span>)}
        </div>
      )}
      {rows.length === 0 ? <EmptyState icon={<MessagesSquare />} title={filter === "all" ? "No test conversations yet" : `No ${filter} conversations`} /> : (
        <div className="overflow-hidden rounded-lg border">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted-foreground">
              <tr className="border-b">
                <th className="px-3 py-2 font-medium">Conversation</th>
                <th className="px-3 py-2 font-medium">Kind</th>
                <th className="hidden px-3 py-2 font-medium @xl:table-cell">Tests</th>
                <th className="hidden px-3 py-2 font-medium @3xl:table-cell">From</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {rows.map((c) => (
                <tr key={c.id} className="cursor-pointer align-top hover:bg-muted/50" tabIndex={0}
                    onClick={() => onOpen(c.id)} onKeyDown={(e) => e.key === "Enter" && onOpen(c.id)}>
                  <td className="px-3 py-2">
                    {c.hidden
                      ? <span className="inline-flex items-center gap-1 text-muted-foreground"><Lock className="size-3.5" aria-hidden />{c.id}</span>
                      : <><p className="font-mono text-xs text-muted-foreground">{c.id}</p><p>{c.goal ?? c.turns[0] ?? ""}</p></>}
                  </td>
                  <td className="px-3 py-2"><KindBadge kind={c.kind} /></td>
                  <td className="hidden px-3 py-2 @xl:table-cell">
                    {c.tests?.length ? <Pill tip={c.tests.join(", ")}>{c.tests.length} check{c.tests.length === 1 ? "" : "s"}</Pill>
                      : <span className="text-xs text-muted-foreground">nothing yet</span>}
                  </td>
                  <td className="hidden px-3 py-2 text-xs text-muted-foreground @3xl:table-cell">{lineage(c)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {g.can_see_holdout && (g.by_kind.holdout ?? 0) > 0 && <HoldoutStatus agent={agent} />}
      {packs && <PackDialog agent={agent} onClose={() => setPacks(false)} />}
    </section>
  );
}

function lineage(c: GoldenCaseOut): string {
  const l = c.lineage as Record<string, string>;
  if (l.pack) return `${l.pack} v${l.version}`;
  return l.from ?? l.source ?? "";
}

function HoldoutStatus({ agent }: { agent: string }) {
  const q = useQuery(holdoutQuery(agent));
  if (!q.data) return null;
  const h = q.data as { items: { id: string; warnings: string[]; views: number; age_days: number | null }[]; rotation_days: number; repo_checked: boolean };
  const due = h.items.filter((i) => i.warnings.length);
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-sm">
      <Lock className="size-4 text-review" aria-hidden />
      <span className="font-medium">Holdout</span>
      <Pill>rotate every {h.rotation_days} days</Pill>
      {due.length ? <Pill tone="wait" tip={due.flatMap((i) => i.warnings.map((w) => `${i.id}: ${w}`)).join(" · ")}>{due.length} to rotate</Pill> : <Pill tone="go">No leaks found</Pill>}
      {!h.repo_checked && <Pill tip="The agent's code isn't on this machine">Code not checked</Pill>}
    </div>
  );
}

function PackDialog({ agent, onClose }: { agent: string; onClose: () => void }) {
  const cat = useQuery(catalogQuery);
  const adopt = useAdoptPack(agent);
  const packs = (cat.data ?? []).filter((c) => c.kind === "scenarios" && c.latest);
  const [pack, setPack] = useState("");
  const [kind, setKind] = useState<"core" | "regression" | "holdout">("core");
  const chosen = packs.find((p) => p.id === (pack || packs[0]?.id));
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader><DialogTitle>Add from a scenario pack</DialogTitle></DialogHeader>
        <div className="space-y-3">
          <Select value={chosen?.id ?? ""} onValueChange={setPack}>
            <SelectTrigger aria-label="Pack"><SelectValue placeholder="No published packs" /></SelectTrigger>
            <SelectContent>{packs.map((p) => <SelectItem key={p.id} value={p.id}>{p.title} v{p.latest} · {p.scenarios}</SelectItem>)}</SelectContent>
          </Select>
          <Select value={kind} onValueChange={(v) => setKind(v as typeof kind)}>
            <SelectTrigger aria-label="Kind"><SelectValue /></SelectTrigger>
            <SelectContent>{(["core", "regression", "holdout"] as const).map((k) => <SelectItem key={k} value={k}>{k}</SelectItem>)}</SelectContent>
          </Select>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={!chosen || adopt.isPending}
                  onClick={() => chosen && adopt.mutate({ pack: chosen.id, version: chosen.latest!, kind },
                    { onSuccess: (r) => { toast.success(`Added ${(r.added as string[]).length} conversations`); onClose(); }, onError: (e) => toast.error(errorText(e)) })}>
            Add conversations
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// --- the conversation drawer ---------------------------------------------------------------

export function ScenarioDetail({ agent, id }: { agent: string; id: string }) {
  const q = useQuery(goldenQuery(agent));
  const setKind = useSetKind(agent);
  const redact = useRedact(agent);
  const [shown, setShown] = useState<GoldenCaseOut | null>(null);
  const [kind, setKindTo] = useState<"core" | "regression" | "holdout">("core");
  const [reason, setReason] = useState("");
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const listed = q.data.cases.find((c) => c.id === id);
  if (!listed) return <EmptyState icon={<MessagesSquare />} title="Not in the golden set" />;
  const c = shown ?? listed;
  const l = c.lineage as Record<string, unknown>;
  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-2"><KindBadge kind={c.kind} />{c.scripted && <Pill>Pre-written replies</Pill>}</div>
      {c.hidden ? (
        q.data.can_see_holdout
          ? <Button variant="outline" onClick={() => revealHoldout(agent, id, "review in the app").then(setShown, (e) => toast.error(errorText(e)))}><Eye /> Show holdout conversation</Button>
          : <EmptyState icon={<Lock />} title="Holdout" />
      ) : (
        <>
          {c.goal && <p className="font-medium">{c.goal}</p>}
          <ol className="space-y-2">{c.turns.map((t, i) => <li key={i} className="rounded-md bg-muted px-3 py-2">{t}</li>)}</ol>
          {c.expected && <p><span className="text-muted-foreground">Expected: </span>{c.expected}</p>}
          <p className="text-xs text-muted-foreground">Tests: {c.tests?.join(", ") || "nothing yet"}</p>
        </>
      )}
      <dl className="grid grid-cols-[7rem_1fr] gap-x-2 gap-y-1 text-xs">
        <dt className="text-muted-foreground">From</dt><dd>{Object.entries(l).map(([k, v]) => `${k}: ${String(v)}`).join(" · ")}</dd>
        {c.approved_by && <><dt className="text-muted-foreground">Approved by</dt><dd>{c.approved_by}</dd></>}
        {c.edited_by && <><dt className="text-muted-foreground">Edited by</dt><dd>{c.edited_by}</dd></>}
        {c.sha256 && <><dt className="text-muted-foreground">Digest</dt><dd className="truncate font-mono">{c.sha256.slice(0, 16)}</dd></>}
      </dl>
      <div className="space-y-2 border-t pt-3">
        <div className="flex flex-wrap items-end gap-2">
          <div className="space-y-1">
            <Label>Move to</Label>
            <Select value={kind} onValueChange={(v) => setKindTo(v as typeof kind)}>
              <SelectTrigger className="w-36" aria-label="Move to"><SelectValue /></SelectTrigger>
              <SelectContent>{(["core", "regression", "holdout"] as const).filter((k) => k !== c.kind).map((k) => <SelectItem key={k} value={k}>{k}</SelectItem>)}</SelectContent>
            </Select>
          </div>
          <Input className="min-w-40 flex-1" placeholder="Why" value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Why" />
          <Button variant="outline" disabled={!reason.trim() || kind === c.kind || setKind.isPending}
                  onClick={() => setKind.mutate({ sid: id, kind, reason },
                    { onSuccess: () => { toast.success(`Moved to ${kind}`); setReason(""); setShown(null); }, onError: (e) => toast.error(errorText(e)) })}>
            Move
          </Button>
        </div>
        {c.editable && !c.hidden && (
          <Button variant="ghost" size="sm" disabled={redact.isPending}
                  onClick={() => redact.mutate(id, { onSuccess: () => toast.success("Redacted"), onError: (e) => toast.error(errorText(e)) })}>
            Redact identifiers
          </Button>
        )}
      </div>
    </div>
  );
}
