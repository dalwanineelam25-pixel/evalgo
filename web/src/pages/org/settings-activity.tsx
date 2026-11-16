// Activity log (UX §12; Arch §14.2): every change, who made it and how it ended, append-only.
// Persona: CISO, auditor. Job: see who decided what, check the log wasn't altered, export it.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi } from "@tanstack/react-router";
import { Download, ShieldAlert, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { activityQuery } from "@/api/org";
import { Ago } from "@/components/decision";
import { EmptyState, LoadingRows, TechnicalView } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";
import { Hash, LoadError } from "./bits";

const route = getRouteApi("/settings");
const OUTCOME: Record<string, string> = { done: "text-go", failed: "text-nogo", denied: "text-nogo", recorded: "text-muted-foreground" };

// Plain words for changes the log names by their route (Step 2f R5: every line readable by an auditor).
// The log itself is unchanged; the route stays in the row's technical view.
export const PLAIN: Record<string, string> = {
  "post /api/understand/{agent}/claims/{claim_id}": "Corrected the brief",
  "post /api/understand/{agent}/draft": "Asked EvalGo to read the code",
  "post /api/understand/{agent}/documents": "Added a requirements document",
  "post /api/understand/{agent}/documents/{doc_id}": "Changed a requirements document",
  "post /api/agents/{name}/checks/draft": "Drafted checks from plain words",
  "post /api/agents/{name}/checks/ai-draft": "Asked AI to draft checks",
  "post /api/agents/{name}/checks/drafts/{draft_id}": "Decided a drafted check",
  "post /api/agents/{name}/plan/adopt": "Adopted a Library standard",
  "post /api/agents/{name}/plan/remove": "Removed a check from a plan",
  "post /api/agents/{name}/plan/restore": "Restored a check",
  "post /api/agents/{name}/plan/exceptions": "Asked for an exception to an org standard",
  "post /api/agents/{name}/golden/packs": "Added a scenario pack",
  "post /api/library/objects/{kind}/{oid}/drafts": "Edited a standard draft",
  "post /api/library/objects/{kind}/{oid}/{version}/checks": "Added a check to a standard",
  "post /api/library/objects/{kind}/{oid}/{version}/publish-request": "Asked to publish a standard",
  "post /api/library/objects/{kind}/{oid}/{version}/retire": "Retired a standard version",
  "post /api/library/promote": "Shared a check in the Library",
  "post /api/judges": "Created a judge",
  "post /api/judges/{oid}/{version}/test": "Tested a judge",
  "put /api/agents/{name}/schedules/{trigger}": "Changed a run schedule",
  "post /api/agents/{name}/production/traffic": "Sent simulated traffic",
  "post /api/agents/{name}/production/keys": "Made a production key",
  "put /api/agents/{name}/production/policy": "Changed production monitoring",
  "post /api/agents/{name}/safeguards/guard": "Changed the live guard",
  "post /api/agents/{name}/safeguards/guard/step": "Changed the live guard",
  "post /api/agents/{name}/safeguards/containment": "Contained a live agent",
  "post /api/safeguards/containment/{cid}": "Changed a containment",
  "post /api/findings/{finding_id}/fix": "Asked for a fix brief",
  "post /api/findings/{finding_id}/regression-case": "Added a regression case",
  "post /api/findings/{finding_id}/actions": "Acted on a production finding",
  "post /api/verdicts": "Marked a verdict",
  "post /api/learning/{item_id}/case": "Added a test conversation from a learning",
  "post /api/learning/{item_id}/pr": "Linked a fix",
  "post /api/learning/{item_id}/measure": "Measured a fix",
  "post /api/learning/{item_id}/reevaluate": "Re-evaluated after a fix",
  "post /api/connect/endpoint": "Connected an endpoint",
  "post /api/connect/endpoint/test": "Tested an endpoint",
};

export function ActivitySection() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const f = { actor: search.actor, agent: search.agent, action: search.action };
  const q = useQuery(activityQuery(f));
  const [open, setOpen] = useState<number | null>(null);
  const set = (patch: Partial<typeof f>) => navigate({ search: (s) => ({ ...s, ...patch }), replace: true });
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Needs the auditor, CISO or head of engineering role." />;
  const chain = q.data?.chain;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {chain && (chain.intact
          ? <Badge variant="outline" className="gap-1 border-go text-go"><ShieldCheck className="size-3.5" aria-hidden />Intact · {chain.events} events</Badge>
          : <Badge variant="outline" className="gap-1 border-nogo text-nogo"><ShieldAlert className="size-3.5" aria-hidden />Altered at #{chain.broken_at}</Badge>)}
        {chain && <span className="text-xs text-muted-foreground">head <Hash value={chain.head} /></span>}
        <div className="ml-auto flex gap-1">
          <Button size="sm" variant="outline" asChild><a href="/api/audit/export?format=csv"><Download /> CSV</a></Button>
          <Button size="sm" variant="outline" asChild><a href="/api/audit/export?format=json"><Download /> JSON</a></Button>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        {(["actor", "agent", "action"] as const).map((k) => (
          <Input key={k} className="h-8 w-40" placeholder={{ actor: "Who", agent: "Agent", action: "What (e.g. inbox.)" }[k]} aria-label={`Filter by ${k}`}
                 defaultValue={f[k] ?? ""} onKeyDown={(e) => e.key === "Enter" && set({ [k]: (e.target as HTMLInputElement).value || undefined })} />
        ))}
      </div>
      {q.isPending ? <LoadingRows /> : q.data.events.length === 0 ? (
        <EmptyState icon={<ShieldCheck />} title="Nothing recorded yet">Every change made in EvalGo is recorded here.</EmptyState>
      ) : (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>When</TableHead><TableHead>Who</TableHead><TableHead>What</TableHead><TableHead className="hidden md:table-cell">Agent</TableHead><TableHead>Result</TableHead></TableRow></TableHeader>
            <TableBody>
              {q.data.events.map((e) => (
                <>
                  <TableRow key={e.seq} className="cursor-pointer" onClick={() => setOpen(open === e.seq ? null : e.seq)}>
                    <TableCell className="whitespace-nowrap text-sm"><Ago at={e.at} /></TableCell>
                    <TableCell className="text-sm">{e.actor}{e.actor_kind === "anonymous" && <span className="text-muted-foreground"> (not signed in)</span>}</TableCell>
                    <TableCell className="max-w-72 text-sm">{PLAIN[e.action] ?? e.label}</TableCell>
                    <TableCell className="hidden md:table-cell text-sm">{e.agent ?? "—"}</TableCell>
                    <TableCell className={cn("text-sm font-medium", OUTCOME[e.outcome] ?? "text-wait")}>{e.outcome}{e.status ? ` · ${e.status}` : ""}</TableCell>
                  </TableRow>
                  {open === e.seq && (
                    <TableRow key={`${e.seq}-d`}><TableCell colSpan={5}><TechnicalView label={`#${e.seq} · ${e.hash.slice(0, 16)}`} data={e} /></TableCell></TableRow>
                  )}
                </>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
