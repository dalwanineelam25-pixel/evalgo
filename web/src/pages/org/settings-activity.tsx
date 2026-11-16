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
                    <TableCell className="max-w-72 text-sm">{e.label}<div className="truncate font-mono text-xs text-muted-foreground" title={e.path ?? e.action}>{e.path ?? e.action}</div></TableCell>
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
