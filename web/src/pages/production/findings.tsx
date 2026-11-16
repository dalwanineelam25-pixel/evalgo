// Alerts as findings (P6; UX §9.4): one row per problem with its count, owner and status. The
// drawer has the triage actions and the learning actions (add a test, propose a fix, contain).
import { useQuery } from "@tanstack/react-query";
import { BellOff } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { Finding } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { findingQuery, findingsQuery, useContainment, useFindingAction, useProposeCase, useProposeFix } from "@/api/production";
import { Ago } from "@/components/decision";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { agentRoute, useAgentNav } from "@/pages/agent/nav";
import { BlockingRule, FindingStatus, Mono, Severity, SimulatedBadge } from "./bits";

const SHOW = [["open", "Open"], ["dismissed", "Dismissed"], ["resolved", "Resolved"]] as const;

export function FindingsView({ agent }: { agent: string }) {
  const s = agentRoute.useSearch();
  const set = useAgentNav();
  const [show, setShow] = useState<"open" | "dismissed" | "resolved">("open");
  const q = useQuery(findingsQuery(agent, show));
  return (
    <section className="space-y-3" aria-label="Alerts">
      <Tabs value={show} onValueChange={(v) => setShow(v as typeof show)}>
        <TabsList>{SHOW.map(([k, l]) => <TabsTrigger key={k} value={k}>{l}</TabsTrigger>)}</TabsList>
      </Tabs>
      {q.isPending ? <LoadingRows /> : q.isError ? <ErrorState error={q.error} retry={q.refetch} /> : q.data.length === 0 ? (
        <EmptyState icon={<BellOff />} title={show === "open" ? "No open alerts" : "None"} />
      ) : <FindingTable rows={q.data} selected={s.finding} onOpen={(id) => set({ finding: String(id) })} />}
    </section>
  );
}

export function FindingTable({ rows, selected, onOpen }: { rows: Finding[]; selected?: string; onOpen: (id: number) => void }) {
  return (
    <div className="rounded-lg border">
      <Table>
        <TableHeader><TableRow>
          <TableHead>Problem</TableHead><TableHead className="text-right">Times</TableHead><TableHead className="hidden sm:table-cell">Status</TableHead>
          <TableHead className="hidden md:table-cell">Owner</TableHead><TableHead className="text-right">Last</TableHead>
        </TableRow></TableHeader>
        <TableBody>
          {rows.map((f) => (
            <TableRow key={f.id} tabIndex={0} className="cursor-pointer" data-state={selected === String(f.id) ? "selected" : undefined}
                      onClick={() => onOpen(f.id)} onKeyDown={(e) => e.key === "Enter" && onOpen(f.id)}>
              <TableCell className="whitespace-normal">
                <div className="text-sm font-medium">{f.title}</div>
                <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                  <Severity severity={f.severity} />
                  {f.blocking && <BlockingRule />}
                  <Badge variant="outline">{f.source === "release" ? "Release run" : "Production"}</Badge>
                  {f.simulated && <SimulatedBadge />}
                  <span>{f.confidence}</span>
                </div>
              </TableCell>
              <TableCell className="text-right tabular-nums">{f.count}</TableCell>
              <TableCell className="hidden sm:table-cell"><FindingStatus status={f.status} as={f.dismissed_as} /></TableCell>
              <TableCell className="hidden max-w-40 truncate text-sm md:table-cell">{f.owner ?? "—"}</TableCell>
              <TableCell className="text-right text-xs text-muted-foreground"><Ago at={f.last_seen} /></TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

export function FindingView({ id }: { id: number }) {
  const q = useQuery(findingQuery(id));
  const set = useAgentNav();
  const act = useFindingAction();
  const addCase = useProposeCase();
  const fix = useProposeFix();
  const [reason, setReason] = useState("");
  const [owner, setOwner] = useState("");
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const f = q.data;
  const open = ["new", "investigating", "confirmed", "fix_proposed"].includes(f.status);
  const run = (body: Parameters<typeof act.mutate>[0]["body"], done: string) =>
    act.mutate({ id, body }, { onSuccess: () => toast.success(done), onError: (e) => toast.error(errorText(e)) });

  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <Severity severity={f.severity} /><FindingStatus status={f.status} as={f.dismissed_as} />
          {f.blocking && <BlockingRule />}
          <Badge variant="outline">{f.source === "release" ? "Release run" : "Production"}</Badge>
          {f.simulated && <SimulatedBadge />}
        </div>
        <p className="text-sm">{f.detail}</p>
        <p className="text-xs text-muted-foreground">
          {f.count} times · {f.confidence} · first <Ago at={f.first_seen} /> · versions {f.versions.map((v) => <Mono key={v}>{v} </Mono>)}
        </p>
        {f.hypothesis && <p className="text-xs">Likely cause (hypothesis): {f.hypothesis}</p>}
        {f.notified.length > 0 && (
          <p className="text-xs text-muted-foreground">
            Notified {f.notified.map((n) => (n.destinations as string[] | undefined)?.join(", ") || (n.note as string) || "").filter(Boolean).join(" · ") || "—"}
          </p>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        {f.status === "new" && <Button size="sm" disabled={act.isPending} onClick={() => run({ action: "acknowledge" }, "Acknowledged")}>Acknowledge</Button>}
        {open && f.source === "production" && (
          <Button size="sm" variant="outline" disabled={addCase.isPending} onClick={() => addCase.mutate(id, {
            onSuccess: (it) => { toast.success("Regression case drafted"); set({ tab: "improve", iview: "cases", item: String(it.id), finding: undefined }); },
            onError: (e) => toast.error(errorText(e)),
          })}>Add as regression test</Button>
        )}
        {open && (
          <Button size="sm" variant="outline" disabled={fix.isPending} onClick={() => fix.mutate(id, {
            onSuccess: (it) => { toast.success("Fix brief drafted"); set({ tab: "improve", iview: "fixes", item: String(it.id), finding: undefined }); },
            onError: (e) => toast.error(errorText(e)),
          })}>Propose fix</Button>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild><Button size="sm" variant="ghost">More</Button></DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {["new", "investigating"].includes(f.status) && <DropdownMenuItem onSelect={() => run({ action: "confirm" }, "Confirmed")}>Confirm</DropdownMenuItem>}
            {open && <DropdownMenuItem onSelect={() => run({ action: "escalate" }, "Escalated")}>Escalate</DropdownMenuItem>}
            {open && <DropdownMenuItem onSelect={() => run({ action: "resolve", note: "resolved by hand" }, "Resolved")}>Resolve</DropdownMenuItem>}
            {!open && <DropdownMenuItem onSelect={() => run({ action: "reopen" }, "Reopened")}>Reopen</DropdownMenuItem>}
            <DropdownMenuSeparator />
            {f.source === "production" && <ContainItem finding={f} />}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {open && (
        <div className="space-y-2 rounded-lg border p-3">
          <div className="flex gap-2">
            <Input value={owner} onChange={(e) => setOwner(e.target.value)} placeholder={f.owner ?? "Owner"} aria-label="Owner" className="h-8" />
            <Button size="sm" variant="outline" disabled={!owner.trim()} onClick={() => run({ action: "assign", owner: owner.trim() }, "Assigned")}>Assign</Button>
          </div>
          <div className="flex flex-wrap gap-2">
            <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why" aria-label="Reason" className="h-8 min-w-40 flex-1" />
            <Button size="sm" variant="outline" disabled={!reason.trim()} onClick={() => run({ action: "dismiss", note: reason, dismissed_as: "false_positive" }, "Dismissed as a false positive")}>False positive</Button>
            <Button size="sm" variant="outline" disabled={!reason.trim()} onClick={() => run({ action: "dismiss", note: reason, dismissed_as: "inconclusive" }, "Dismissed as inconclusive")}>Inconclusive</Button>
            <Button size="sm" variant="ghost" disabled={!reason.trim()} onClick={() => run({ action: "hypothesis", note: reason }, "Cause noted")}>Note likely cause</Button>
          </div>
        </div>
      )}

      <section className="space-y-1" aria-label="Examples">
        <h3 className="text-sm font-semibold">Examples · {f.examples.length}</h3>
        <ul className="space-y-1 text-sm">
          {f.examples.slice().reverse().slice(0, 10).map((e) => (
            <li key={String(e.ref)}>
              {e.conversation
                ? <button type="button" className="font-mono text-xs underline-offset-2 hover:underline" onClick={() => set({ lconv: String(e.conversation), finding: undefined })}>{String(e.conversation)}</button>
                : <button type="button" className="font-mono text-xs underline-offset-2 hover:underline" onClick={() => set({ release: String(e.release), trial: e.trial ? String(e.trial) : undefined, finding: undefined })}>{String(e.ref)}</button>}
            </li>
          ))}
        </ul>
      </section>
      <section className="space-y-1" aria-label="History">
        <h3 className="text-sm font-semibold">History</h3>
        <ol className="space-y-1 text-xs text-muted-foreground">
          {(f.events ?? []).map((e, i) => <li key={i}><Ago at={e.at} /> · {e.by} · {e.action}{e.note ? ` · ${e.note}` : ""}</li>)}
        </ol>
      </section>
    </div>
  );
}

function ContainItem({ finding }: { finding: Finding }) {
  const contain = useContainment(finding.agent);
  return (
    <DropdownMenuItem onSelect={() => contain.mutate(
      { kind: "request", body: { action: "pause", reason: `Finding ${finding.id}: ${finding.title}`.slice(0, 400), finding_id: finding.id } },
      { onSuccess: () => toast.success("Containment requested; it needs approval in Safeguards"), onError: (e) => toast.error(errorText(e)) },
    )}>Request pause</DropdownMenuItem>
  );
}
