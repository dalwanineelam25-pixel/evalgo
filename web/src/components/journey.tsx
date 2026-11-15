// The path from zero to an enforced first release (UX §5), on the agent workspace.
// Persona: release owner or developer. Job: "where is this agent on the way to a gated
// release, and what's the one thing to do next?" Every status comes from the server.
import { Link } from "@tanstack/react-router";
import { CheckCircle2, ChevronDown, Circle, CircleDot } from "lucide-react";
import { useState } from "react";
import type { Journey, JourneyAction, JourneyStage } from "@/api/gen/types.gen";
import { CopyText } from "@/components/states";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

type Go = { tab: (t: "runs" | "plan" | "gate") => void; run: () => void };

const ICON = {
  done: <CheckCircle2 className="size-4 text-go" aria-hidden />,
  partial: <CircleDot className="size-4 text-wait" aria-hidden />,
  todo: <Circle className="size-4 text-muted-foreground" aria-hidden />,
};
const WORD = { done: "Done", partial: "Done, with limits", todo: "To do" };

export function JourneyCard({ journey, go }: { journey: Journey; go: Go }) {
  const [open, setOpen] = useState(false);
  const next = journey.stages.find((s) => s.n === journey.next);
  return (
    <section className="rounded-lg border" aria-labelledby="journey-title">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 p-4">
        <div className="min-w-0 grow basis-72 space-y-1">
          <h2 id="journey-title" className="text-sm font-semibold">
            Path to an enforced release <span className="font-normal text-muted-foreground">· {journey.done} of {journey.stages.length} done</span>
          </h2>
          <ol className="flex gap-1" aria-label="Stages">
            {journey.stages.map((s) => (
              <li key={s.n} title={`${s.n}. ${s.name}: ${WORD[s.status]}`}
                  className={cn("h-1.5 flex-1 rounded-full", s.status === "done" ? "bg-go" : s.status === "partial" ? "bg-wait" : "bg-muted",
                                s.n === journey.next && "ring-2 ring-foreground/40")}>
                <span className="sr-only">{s.n}. {s.name}: {WORD[s.status]}</span>
              </li>
            ))}
          </ol>
          {next ? (
            <p className="text-sm"><b>Next: {next.n}. {next.name}.</b> <span className="text-muted-foreground">{next.detail}</span></p>
          ) : <p className="text-sm text-muted-foreground">Every stage is done.</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {next?.action && <Action action={next.action} go={go} />}
          <Button size="sm" variant="ghost" aria-expanded={open} aria-controls="journey-stages" onClick={() => setOpen((o) => !o)}>
            {open ? "Hide stages" : "All stages"} <ChevronDown className={cn("transition-transform", open && "rotate-180")} aria-hidden />
          </Button>
        </div>
      </div>
      {open && (
        <ol id="journey-stages" className="divide-y border-t">
          {journey.stages.map((s) => <StageRow key={s.n} s={s} isNext={s.n === journey.next} go={go} />)}
        </ol>
      )}
    </section>
  );
}

function StageRow({ s, isNext, go }: { s: JourneyStage; isNext: boolean; go: Go }) {
  return (
    <li className={cn("flex flex-wrap items-start gap-x-3 gap-y-2 px-4 py-3", isNext && "bg-muted/50")}>
      <span className="mt-0.5">{ICON[s.status]}</span>
      <div className="min-w-0 grow basis-56 space-y-0.5">
        <p className="text-sm font-medium">{s.n}. {s.name} <span className="font-normal text-muted-foreground">· {WORD[s.status]}</span></p>
        <p className="text-sm text-muted-foreground">{s.detail}</p>
      </div>
      {s.status !== "done" && s.action && <Action action={s.action} go={go} />}
    </li>
  );
}

function Action({ action, go }: { action: JourneyAction; go: Go }) {
  if (action.command) return <div className="max-w-full"><CopyText text={action.command} /></div>;
  if (action.goto === "inbox") return <Button size="sm" variant="outline" asChild><Link to="/inbox">{action.label}</Link></Button>;
  const onClick = () => (action.run ? go.run() : action.tab && go.tab(action.tab));
  return <Button size="sm" variant="outline" onClick={onClick}>{action.label}</Button>;
}
