// An agent at a glance, beside the list: the decision, why, the next step, and where it is
// on the journey. Details are one click deeper, on the agent's own page.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight } from "lucide-react";
import { agentQuery } from "@/api/queries";
import { Ago, DecisionBadge, PracticeBadge } from "@/components/decision";
import { SetupStrip } from "@/components/setup-strip";
import { ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function AgentPeek({ name }: { name: string }) {
  const q = useQuery(agentQuery(name));
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const a = q.data;
  const r = a.row;
  return (
    <div className="space-y-5">
      <div className="space-y-1">
        <p className="text-sm text-muted-foreground">{r.title}</p>
        <div className="flex flex-wrap items-center gap-2">
          <DecisionBadge decision={r.decision} size="lg" />
          {r.evaluated_at ? <span className="text-xs text-muted-foreground">Real model · <Ago at={r.evaluated_at} /></span> : r.practice && <PracticeBadge />}
        </div>
        {r.reason && <p className="text-sm">{r.reason}</p>}
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
        <dt className="text-muted-foreground">Next</dt><dd className="font-medium">{r.next_step}</dd>
        <dt className="text-muted-foreground">Gate</dt>
        <dd className={cn("font-medium", { go: "text-go", nogo: "text-nogo", wait: "text-wait" }[r.ci.tone])}>{r.ci.status}</dd>
        <dt className="text-muted-foreground">Coverage</dt>
        <dd>{a.coverage ? (a.coverage.full ? "Full" : `Limited · ${a.coverage.missing.length} missing`) : "Not checked"}</dd>
        <dt className="text-muted-foreground">Rules</dt><dd>{r.rules_must} blocking · {r.rules_reported} reported</dd>
        <dt className="text-muted-foreground">Golden set</dt><dd>{a.golden.length} conversations</dd>
      </dl>
      <SetupStrip agent={name} card={false} />
      <Button asChild className="w-full sm:w-auto">
        <Link to="/agents/$name" params={{ name }}>Open {name} <ArrowRight /></Link>
      </Button>
    </div>
  );
}
