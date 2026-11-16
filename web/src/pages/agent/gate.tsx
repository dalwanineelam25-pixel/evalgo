// Gate: is a release blocked without a valid GO? Connect the GitHub merge check, copy the
// CI and pre-push code, and see every gate check. Owned by W4 (run, decide, gate) from here.
import { useQuery } from "@tanstack/react-query";
import { agentQuery } from "@/api/queries";
import { ConnectCi } from "@/components/connect-ci";
import { AuditPacks, DeployGateSection, PipelineSnippets, Schedules } from "@/components/gate-sections";
import { Ago } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";

export function GateTab({ agent }: { agent: string }) {
  const q = useQuery(agentQuery(agent));
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const checks = q.data.checks;
  return (
    <div className="space-y-6">
      <ConnectCi agent={agent} />
      <PipelineSnippets agent={agent} />
      <DeployGateSection agent={agent} />
      <Schedules agent={agent} />
      <AuditPacks agent={agent} />
      <section className="space-y-2" aria-labelledby="checks-title">
        <h2 id="checks-title" className="font-semibold">Gate checks <span className="font-normal tabular-nums text-muted-foreground">{checks.length}</span></h2>
        {checks.length ? (
          <div className="rounded-lg border">
            <Table>
              <TableHeader><TableRow><TableHead>Result</TableHead><TableHead>Reason</TableHead><TableHead>Where</TableHead><TableHead>When</TableHead></TableRow></TableHeader>
              <TableBody>
                {checks.map((c, i) => (
                  <TableRow key={i} className="align-top">
                    <TableCell>
                      <span className={cn("font-medium", c.passed ? "text-go" : "text-nogo")}>{c.passed ? "Passed" : "Blocked"}</span>
                      {!c.counts_as_ci && <Badge variant="outline" className="ml-1.5">Local</Badge>}
                    </TableCell>
                    <TableCell className="whitespace-normal">{c.reason}<div className="font-mono text-xs text-muted-foreground">{c.digest.slice(0, 19)}…</div></TableCell>
                    <TableCell className="whitespace-normal">{c.ci_run ? <a href={c.ci_run} className="underline underline-offset-4">{c.where}</a> : c.where}</TableCell>
                    <TableCell className="text-muted-foreground"><Ago at={c.at} /></TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        ) : <p className="text-sm text-muted-foreground">None recorded</p>}
      </section>
    </div>
  );
}
