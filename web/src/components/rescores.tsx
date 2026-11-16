// Did changing a check or a judge change what EvalGo would have said? (R16; UX §7.5 "drift of the
// evaluation itself"). Stored conversations judged again: never a release decision.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { History } from "lucide-react";
import { toast } from "sonner";
import { rescoresQuery, useRescore } from "@/api/release";
import { Ago } from "@/components/decision";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

export function Rescores({ agent }: { agent: string }) {
  const q = useQuery(rescoresQuery(agent));
  const again = useRescore(agent);
  const start = () => again.mutate(undefined, {
    onSuccess: () => toast.success("Queued"), onError: () => toast.error("Not queued. Try again."),
  });
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  return (
    <section className="space-y-2" aria-labelledby="rescore-title">
      <div className="flex items-center gap-2">
        <h2 id="rescore-title" className="flex items-center gap-1.5 font-semibold"><History className="size-4" aria-hidden /> Judged again</h2>
        <Badge variant="outline" title="The same stored conversations; the agent isn't run">Doesn't test the agent</Badge>
        <Button size="sm" variant="outline" className="ml-auto" disabled={again.isPending} onClick={start}>Judge again</Button>
      </div>
      {q.data.length ? (
        <ul className="divide-y rounded-lg border text-sm">
          {q.data.map((r) => (
            <li key={r.id} className="space-y-1 p-3">
              <div className="flex flex-wrap items-center gap-2">
                <Link to="/releases/$releaseId" params={{ releaseId: r.release_id }} className="font-mono text-xs underline underline-offset-4">{r.release_id}</Link>
                <span className="text-muted-foreground">{r.rules_then} → {r.rules_now}</span>
                {r.judges_rerun && <Badge variant="secondary">Judges re-run</Badge>}
                <span className="ml-auto text-muted-foreground"><Ago at={r.created_at} /></span>
              </div>
              <div className="tabular-nums">
                {r.changed.length ? <span className="font-medium text-review">{r.changed.length} of {r.compared} changed</span>
                  : <span className="text-muted-foreground">No change in {r.compared}</span>}
                {Object.entries(r.by_change).map(([k, n]) => <span key={k} className="ml-2 font-mono text-xs text-muted-foreground">{k} ×{n}</span>)}
              </div>
            </li>
          ))}
        </ul>
      ) : <EmptyState icon={<History />} title="Not judged again yet">The latest real-model run, with today's checks</EmptyState>}
    </section>
  );
}
