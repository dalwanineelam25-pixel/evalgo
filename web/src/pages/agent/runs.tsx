// Runs: what's running now, and every run of this agent. A row opens the run beside the
// list; a conversation opens inside it. W4 owns the result, comparison and waiver views.
import { useQuery } from "@tanstack/react-query";
import { FlaskConical, ListChecks } from "lucide-react";
import { agentQuery, agentReleasesQuery } from "@/api/queries";
import { Ago, DecisionBadge } from "@/components/decision";
import { JobsList } from "@/components/jobs-list";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { agentRoute, useAgentNav } from "./nav";

const KINDS = [["all", "All"], ["real", "Real model"], ["practice", "Practice"], ["selftest", "Self-tests"]] as const;
const KIND_HINT: Record<string, string> = {
  practice: "Pre-written model replies: checks the code, can't approve a release",
  selftest: "Builds broken on purpose, to prove EvalGo blocks them",
};

export function RunsTab({ agent }: { agent: string }) {
  const { kind, release } = agentRoute.useSearch();
  const set = useAgentNav();
  const runnable = useQuery(agentQuery(agent)).data?.row.runnable ?? false;
  const runs = useQuery(agentReleasesQuery(agent, kind));
  return (
    <div className="space-y-4">
      <JobsList agent={agent} onOpenRelease={(id) => set({ release: id, trial: undefined })} />
      <Tabs value={kind} onValueChange={(k) => set({ kind: k as typeof kind }, true)}>
        <TabsList>
          {KINDS.map(([k, label]) => KIND_HINT[k] ? (
            <Tooltip key={k}><TooltipTrigger asChild><TabsTrigger value={k}>{label}</TabsTrigger></TooltipTrigger><TooltipContent>{KIND_HINT[k]}</TooltipContent></Tooltip>
          ) : <TabsTrigger key={k} value={k}>{label}</TabsTrigger>)}
        </TabsList>
      </Tabs>
      {runs.isPending ? <LoadingRows /> : runs.isError ? <ErrorState error={runs.error} retry={runs.refetch} /> : runs.data.length === 0 ? (
        <EmptyState icon={<ListChecks />} title="No runs">
          {runnable ? <Button size="sm" className="mt-2" onClick={() => set({ run: true, rerun: undefined })}>Run evaluation</Button> : "Connect its code to run it"}
        </EmptyState>
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Decision</TableHead><TableHead>Run</TableHead><TableHead className="hidden sm:table-cell">Conversations</TableHead><TableHead>When</TableHead></TableRow></TableHeader>
            <TableBody>
              {runs.data.map((r) => (
                <TableRow key={r.id} tabIndex={0} data-state={r.id === release ? "selected" : undefined} className="cursor-pointer"
                          onClick={() => set({ release: r.id, trial: undefined })} onKeyDown={(e) => e.key === "Enter" && set({ release: r.id, trial: undefined })}>
                  <TableCell>
                    <div className="flex flex-wrap items-center gap-1">
                      <DecisionBadge decision={r.decision} />
                      {r.suite === "fast" && (
                        <Tooltip><TooltipTrigger asChild><Badge variant="outline" tabIndex={0}>Quick check</Badge></TooltipTrigger>
                          <TooltipContent>One conversation each: never approves a release</TooltipContent></Tooltip>
                      )}
                      {r.amends && (
                        <Tooltip><TooltipTrigger asChild>
                          <Badge variant="outline" tabIndex={0} className="cursor-pointer" onClick={(e) => { e.stopPropagation(); set({ release: r.amends!, trial: undefined }); }}>
                            {r.exceptions ? `${r.exceptions} exception${r.exceptions === 1 ? "" : "s"}` : r.reviewed ? "Decided by review" : "Amended"}
                          </Badge>
                        </TooltipTrigger><TooltipContent>People's decisions applied to run {r.amends}; opens the original</TooltipContent></Tooltip>
                      )}
                      {!r.signature_ok && <Badge variant="outline" className="text-nogo">Not verified</Badge>}
                    </div>
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    {r.kind === "real" ? <span className="font-mono text-xs">{r.model}</span>
                      : r.kind === "practice" ? <span className="inline-flex items-center gap-1"><FlaskConical className="size-3.5" aria-hidden />Practice</span>
                      : <span>Self-test · <span className="text-muted-foreground">{r.broken_on_purpose}</span></span>}
                    <div className="font-mono text-xs text-muted-foreground">{r.id}</div>
                  </TableCell>
                  <TableCell className="hidden tabular-nums sm:table-cell">{r.scenarios.join(", ")} × {r.trials_per_scenario}</TableCell>
                  <TableCell className="text-muted-foreground"><Ago at={r.at} /></TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
