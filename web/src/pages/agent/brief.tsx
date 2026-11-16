// What EvalGo understood about the agent (UX §5.2), with the "looks right" confirmation
// recorded for the audit trail (UX pick 3A). Used in the Overview's brief drawer and in
// setup step 3. The claims, with truth status and sources, are W2's BriefReview.
import { useQuery } from "@tanstack/react-query";
import { CircleCheck } from "lucide-react";
import { toast } from "sonner";
import { agentQuery, errorText } from "@/api/queries";
import { setupQuery, useConfirmBrief } from "@/api/ux";
import { Ago } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { BriefReview } from "@/components/understand";

export function BriefView({ agent, onConfirmed }: { agent: string; onConfirmed?: () => void }) {
  const a = useQuery(agentQuery(agent));
  const setup = useQuery(setupQuery(agent));
  const confirm = useConfirmBrief(agent);
  if (a.isPending) return <LoadingRows rows={4} />;
  if (a.isError) return <ErrorState error={a.error} retry={a.refetch} />;
  const b = a.data.brief;   // the AI draft, if there is one; W2's brief stands without it
  const step = setup.data?.steps.find((s) => s.key === "brief");
  const rec = step?.recorded;
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-2">
        {b && (
          <Tooltip>
            <TooltipTrigger asChild><Badge variant="outline" tabIndex={0}>AI draft</Badge></TooltipTrigger>
            <TooltipContent className="max-w-72">Drafted by {b.drafted_by} from {b.sources.join(", ") || "the agent's code"}. Rules count only once a person approves them.</TooltipContent>
          </Tooltip>
        )}
        {b?.cost_usd != null && <span className="text-xs text-muted-foreground tabular-nums">${b.cost_usd.toFixed(4)}</span>}
        {step?.status === "done" && rec && (
          <a href={`/settings?section=activity&agent=${encodeURIComponent(agent)}&action=brief`} title="In the activity log"
             className="inline-flex items-center gap-1 text-xs text-go hover:underline"><CircleCheck className="size-3.5" />Confirmed by {rec.by.split(" (")[0]} · <Ago at={rec.at} /></a>
        )}
        {rec?.outdated && <Badge variant="outline" className="text-wait">Changed since confirmed</Badge>}
      </div>
      <BriefReview agent={agent} />
      {b && <p className="text-xs text-muted-foreground tabular-nums">{b.rules_drafted} rules · {b.scenarios_drafted} conversations drafted</p>}
      {b && step && step.status !== "done" && step.status !== "skipped" && (
        <Button disabled={confirm.isPending} onClick={() => confirm.mutate("", {
          onSuccess: () => { toast.success("Brief confirmed"); onConfirmed?.(); },
          onError: (e) => toast.error(`Not recorded: ${errorText(e)}`),
        })}>
          <CircleCheck /> Looks right
        </Button>
      )}
    </div>
  );
}
