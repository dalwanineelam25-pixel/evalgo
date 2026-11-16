// What EvalGo understood about the agent (UX §5.2), with the "looks right" confirmation
// recorded for the audit trail (UX pick 3A). Used in the Overview's brief drawer and in
// setup step 3. The claims, with truth status and sources, are W2's BriefReview.
// PM session (P2): the decision comes first, at the top: "Looks right" (or the critical questions
// that block it) and "Needs a change", which lets every claim be corrected in place and a policy
// document be attached, instead of a confirm button below twenty claims.
import { useQuery } from "@tanstack/react-query";
import { CircleAlert, CircleCheck, Pencil } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { agentQuery, errorText } from "@/api/queries";
import { setupQuery, useConfirmBrief } from "@/api/ux";
import { Ago } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { briefQuery } from "@/api/understand";
import { BriefReview, RequirementDocs } from "@/components/understand";

export function BriefView({ agent, onConfirmed }: { agent: string; onConfirmed?: () => void }) {
  const a = useQuery(agentQuery(agent));
  const setup = useQuery(setupQuery(agent));
  const brief = useQuery(briefQuery(agent));
  const confirm = useConfirmBrief(agent);
  const [editing, setEditing] = useState(false);
  if (a.isPending) return <LoadingRows rows={4} />;
  if (a.isError) return <ErrorState error={a.error} retry={a.refetch} />;
  const b = a.data.brief;   // the AI draft, if there is one; W2's brief stands without it
  const step = setup.data?.steps.find((s) => s.key === "brief");
  const rec = step?.recorded;
  const confirmed = step?.status === "done" && rec;
  const critical = brief.data?.readiness.critical_open ?? 0;
  const deciding = b && step && step.status !== "done" && step.status !== "skipped";
  const toFirstOpen = () => document.querySelector("[data-open]")?.scrollIntoView({ behavior: "smooth", block: "center" });
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-2 rounded-lg border p-3">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          {confirmed ? (
            <a href={`/settings?section=activity&agent=${encodeURIComponent(agent)}&action=brief`} title="In the activity log"
               className="inline-flex items-center gap-1 text-sm text-go hover:underline"><CircleCheck className="size-4" />Confirmed by {rec.by.split(" (")[0]} · <Ago at={rec.at} /></a>
          ) : <span className="text-sm font-medium">Is this what {agent} is for?</span>}
          {rec?.outdated && <Badge variant="outline" className="text-wait">Changed since confirmed</Badge>}
          {b && (
            <Tooltip>
              <TooltipTrigger asChild><Badge variant="outline" tabIndex={0}>AI draft</Badge></TooltipTrigger>
              <TooltipContent className="max-w-72">Drafted by {b.drafted_by} from {b.sources.join(", ") || "the agent's code"}. Rules count only once a person approves them.</TooltipContent>
            </Tooltip>
          )}
          {b?.cost_usd != null && <span className="text-xs text-muted-foreground tabular-nums">${b.cost_usd.toFixed(4)}</span>}
        </div>
        {editing ? (
          <Button size="sm" variant="outline" onClick={() => setEditing(false)}>Done</Button>
        ) : (
          <>
            {deciding && (critical > 0
              ? <Button size="sm" onClick={toFirstOpen}><CircleAlert /> Answer {critical} critical question{critical === 1 ? "" : "s"}</Button>
              : <Button size="sm" disabled={confirm.isPending} onClick={() => confirm.mutate("", {
                  onSuccess: () => { toast.success("Brief confirmed"); onConfirmed?.(); },
                  onError: (e) => toast.error(`Not recorded: ${errorText(e)}`),
                })}><CircleCheck /> Looks right</Button>)}
            <Button size="sm" variant="outline" onClick={() => setEditing(true)}><Pencil /> Needs a change</Button>
          </>
        )}
      </div>
      {editing && (
        <div className="space-y-2 rounded-lg border border-dashed p-3">
          <h3 className="text-xs font-medium text-muted-foreground">Policy documents</h3>
          <RequirementDocs agent={agent} />
        </div>
      )}
      <BriefReview agent={agent} editing={editing} />
      {b && <p className="text-xs text-muted-foreground tabular-nums">{b.rules_drafted} rules · {b.scenarios_drafted} conversations drafted</p>}
    </div>
  );
}
