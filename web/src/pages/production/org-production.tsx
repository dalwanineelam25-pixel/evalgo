// Every agent's production at a glance, for the head of engineering and CISO homes (P2, org).
// Never one score across unrelated agents: each row is its own counts.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { orgProductionQuery } from "@/api/production";
import { ErrorState, LoadingRows } from "@/components/states";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";
import { SimulatedBadge, usd } from "./bits";

export function OrgProduction({ hours = 24 }: { hours?: number }) {
  const q = useQuery(orgProductionQuery(hours));
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const rows = q.data.filter((r) => r.conversations || r.open_findings);
  return (
    <section className="space-y-2" aria-labelledby="org-prod-title">
      <div className="flex items-center gap-2">
        <h2 id="org-prod-title" className="font-semibold">Production traffic · {hours === 24 ? "24 h" : `${hours / 24} d`}</h2>
        {rows.some((r) => r.simulated) && <SimulatedBadge />}
      </div>
      {rows.length === 0 ? <p className="text-sm text-muted-foreground">No production traffic</p> : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader><TableRow>
              <TableHead>Agent</TableHead><TableHead className="text-right">Conversations</TableHead>
              <TableHead className="hidden text-right sm:table-cell">Model cost</TableHead><TableHead className="hidden text-right md:table-cell">Judge cost</TableHead>
              <TableHead className="text-right">Open alerts</TableHead>
            </TableRow></TableHeader>
            <TableBody>
              {rows.map((r) => (
                <TableRow key={r.agent}>
                  <TableCell><Link to="/agents/$name" params={{ name: r.agent }} search={{ tab: "live" }} className="font-medium hover:underline">{r.agent}</Link></TableCell>
                  <TableCell className="text-right tabular-nums">{r.conversations}</TableCell>
                  <TableCell className="hidden text-right tabular-nums sm:table-cell">{usd(r.cost_usd)}</TableCell>
                  <TableCell className="hidden text-right tabular-nums md:table-cell">{usd(r.judge_usd)}</TableCell>
                  <TableCell className={cn("text-right tabular-nums", r.critical_findings && "font-semibold text-nogo")}>
                    {r.open_findings}{r.critical_findings ? ` · ${r.critical_findings} critical` : ""}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}
