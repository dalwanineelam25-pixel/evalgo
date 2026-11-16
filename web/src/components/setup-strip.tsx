// Where an agent is, as one count everywhere: the nine setup steps (UX §5; pick 2A).
// The same steps as the setup page and the home's "Setup" column; statuses from the server.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, CheckCircle2, Circle, CircleDashed, CircleDot, CircleX, Loader2, MinusCircle } from "lucide-react";
import type { ReactNode } from "react";
import type { SetupStep } from "@/api/gen/types.gen";
import { setupQuery } from "@/api/ux";
import { ErrorState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export const STEP_ICON: Record<SetupStep["status"], ReactNode> = {
  done: <CheckCircle2 className="size-4 text-go" aria-hidden />,
  partial: <CircleDot className="size-4 text-wait" aria-hidden />,
  skipped: <MinusCircle className="size-4 text-muted-foreground" aria-hidden />,
  todo: <Circle className="size-4" aria-hidden />,
  running: <Loader2 className="size-4 animate-spin" aria-hidden />,
  failed: <CircleX className="size-4 text-nogo" aria-hidden />,
  waiting: <CircleDashed className="size-4 text-muted-foreground/60" aria-hidden />,
};
export const STEP_WORD: Record<SetupStep["status"], string> = {
  done: "done", partial: "done with limits", skipped: "skipped", todo: "to do", running: "running", failed: "failed", waiting: "waiting",
};

export function SetupStrip({ agent, card = true }: { agent: string; card?: boolean }) {
  const q = useQuery(setupQuery(agent));
  if (q.isPending) return <Skeleton className="h-20 w-full" />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const s = q.data;
  const steps = s.steps.filter((x) => x.key !== "done");
  const current = steps.find((x) => x.key === s.current);
  const strip = (
    <ol className="flex flex-wrap gap-x-3 gap-y-1.5" aria-label={`Setup: ${s.done} of ${steps.length} done`}>
      {steps.map((x) => (
        <li key={x.key}>
          <Tooltip>
            <TooltipTrigger asChild>
              <Link to="/agents/$name/setup" params={{ name: agent }} search={{ step: x.key }}
                    className={cn("inline-flex items-center gap-1 rounded-md px-1 py-0.5 text-xs hover:bg-muted pointer-coarse:min-h-11",
                      x.key === s.current ? "bg-muted font-semibold" : x.status === "waiting" && "text-muted-foreground")}>
                {STEP_ICON[x.status]}{x.label}<span className="sr-only">: {STEP_WORD[x.status]}</span>
              </Link>
            </TooltipTrigger>
            <TooltipContent>{x.detail || STEP_WORD[x.status]}</TooltipContent>
          </Tooltip>
        </li>
      ))}
    </ol>
  );
  if (!card) return strip;
  return (
    <section className="space-y-3 rounded-lg border p-4" aria-labelledby="setup-title">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="setup-title" className="text-sm font-semibold">Setup <span className="font-normal tabular-nums text-muted-foreground">{s.done}/{steps.length}</span></h2>
        {!s.complete && current && (
          <Button size="sm" variant="outline" asChild>
            <Link to="/agents/$name/setup" params={{ name: agent }}>{current.label} <ArrowRight /></Link>
          </Button>
        )}
      </div>
      {strip}
    </section>
  );
}
