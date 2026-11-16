// The brief's claims, filtered by where each one comes from (UX §1: implemented, approved,
// inferred and recommended kept apart; Arch §4.3), with the uncertain or high-impact ones put
// to the reader (UX §5 stage 2). Persona: PM (and engineer). The backend decides every status.
import { useQuery } from "@tanstack/react-query";
import { CircleAlert, FileText, MoreHorizontal } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { BriefClaim } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { briefQuery, useAnswerClaim } from "@/api/understand";
import { Ago } from "@/components/decision";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Textarea } from "@/components/ui/textarea";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { CiteChip, TruthBadge } from "./truth";

type View = "review" | "approved" | "implemented" | "inferred" | "recommended" | "unknown" | "all";
const VIEWS: { key: View; label: string; tip: string }[] = [
  { key: "review", label: "To review", tip: "Uncertain or high impact, not answered yet" },
  { key: "approved", label: "Approved", tip: "An approved document or a person" },
  { key: "implemented", label: "In the code", tip: "What the code does; not the policy" },
  { key: "inferred", label: "Inferred", tip: "README, traces, unapproved documents, the AI draft" },
  { key: "recommended", label: "Recommended", tip: "Capability playbook; applies once adopted" },
  { key: "unknown", label: "Open", tip: "Missing, conflicting or unchecked" },
  { key: "all", label: "All", tip: "Every claim" },
];

function matches(c: BriefClaim, v: View): boolean {
  if (v === "all") return true;
  if (v === "review") return c.needs_review;
  if (v === "unknown") return c.status === "unknown" && !c.review;   // the same "open" as readiness.open
  return c.basis === v;
}

export function BriefReview({ agent, editing = false }: { agent: string; editing?: boolean }) {
  const q = useQuery(briefQuery(agent));
  const [view, setView] = useState<View | null>(null);
  if (q.isPending) return <LoadingRows rows={5} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const b = q.data;
  const current = view ?? (b.readiness.to_review && !editing ? "review" : "all");
  const shown = b.claims.filter((c) => matches(c, current));
  const order = Object.keys(b.sections);
  const groups = order.map((s) => [s, shown.filter((c) => c.section === s)] as const).filter(([, cs]) => cs.length);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {b.readiness.open > 0 && (
          <Badge variant="outline" className="gap-1 border-wait/40 text-wait"><CircleAlert className="size-3" />
            {b.readiness.open} open{b.readiness.critical_open ? ` · ${b.readiness.critical_open} critical` : ""}
          </Badge>
        )}
        {b.readiness.kept_open > 0 && <Badge variant="outline">{b.readiness.kept_open} kept open</Badge>}
        <span className="ml-auto font-mono text-[11px] text-muted-foreground">v{b.version}{b.commit ? ` · ${b.commit.slice(0, 12)}` : ""}</span>
      </div>
      <div role="tablist" aria-label="Where claims come from" className="flex flex-wrap gap-1.5">
        {VIEWS.map((v) => {
          const n = b.claims.filter((c) => matches(c, v.key)).length;
          return (
            <Tooltip key={v.key}>
              <TooltipTrigger asChild>
                <Button role="tab" aria-selected={current === v.key} size="sm" variant={current === v.key ? "secondary" : "ghost"}
                        className="h-7 gap-1.5" onClick={() => setView(v.key)}>
                  {v.label}<span className="tabular-nums text-muted-foreground">{n}</span>
                </Button>
              </TooltipTrigger>
              <TooltipContent>{v.tip}</TooltipContent>
            </Tooltip>
          );
        })}
      </div>
      {groups.length === 0 ? (
        <EmptyState icon={<FileText />} title={current === "review" ? "Nothing to review" : "No claims here"} />
      ) : groups.map(([section, claims]) => (
        <section key={section} className="space-y-1.5">
          <h3 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            {b.sections[section]} <span className="tabular-nums">{claims.length}</span>
          </h3>
          <ul className="divide-y rounded-md border">
            {claims.map((c) => <ClaimRow key={c.id} agent={agent} c={c} editing={editing} />)}
          </ul>
        </section>
      ))}
    </div>
  );
}

function ClaimRow({ agent, c, editing }: { agent: string; c: BriefClaim; editing: boolean }) {
  const answer = useAnswerClaim(agent);
  const [correcting, setCorrecting] = useState(false);
  const missing = c.status === "unknown" && c.citations.length === 0;   // nothing to confirm: it needs an answer
  const [text, setText] = useState(missing ? "" : c.text);
  const send = (decision: "confirm" | "correct" | "reject" | "keep_open", extra: { text?: string } = {}) =>
    answer.mutate({ id: c.id, decision, ...extra }, {
      onSuccess: () => { setCorrecting(false); toast.success({ confirm: "Confirmed", correct: missing ? "Answered" : "Corrected", reject: "Marked wrong", keep_open: "Kept open" }[decision]); },
      onError: (e) => toast.error(`Not recorded: ${errorText(e)}`),
    });
  return (
    <li className={cn("space-y-1.5 px-3 py-2.5", c.needs_review && "bg-wait-bg/30")}>
      <div className="flex flex-wrap items-start gap-2">
        <TruthBadge status={c.status} />
        {c.impact === "high" && (
          <Tooltip>
            <TooltipTrigger asChild><span tabIndex={0} className="mt-0.5 text-wait" aria-label="High impact"><CircleAlert className="size-3.5" /></span></TooltipTrigger>
            <TooltipContent>High impact</TooltipContent>
          </Tooltip>
        )}
        {c.raw ? (
          <Tooltip>
            <TooltipTrigger asChild><p tabIndex={0} className="min-w-0 flex-1 text-sm">{c.text}</p></TooltipTrigger>
            <TooltipContent className="max-w-80 font-mono text-xs">{c.raw}</TooltipContent>
          </Tooltip>
        ) : <p className="min-w-0 flex-1 text-sm">{c.text}</p>}
      </div>
      {c.original && <p className="pl-1 text-xs text-muted-foreground line-through">{c.original}</p>}
      {c.description && <p className="pl-1 text-xs text-muted-foreground">{c.description}</p>}
      {c.citations.length > 0 && <div className="flex flex-wrap gap-1">{c.citations.map((x, i) => <CiteChip key={i} c={x} />)}</div>}
      {c.review && (
        <p className="text-xs text-muted-foreground">
          {{ confirm: "Confirmed", correct: "Corrected", reject: "Marked wrong", keep_open: "Kept open" }[c.review.decision] ?? c.review.decision} by {c.review.by.split(" (")[0]} · <Ago at={c.review.at} />
          {c.review.note && <> · {c.review.note}</>}
        </p>
      )}
      {c.review_outdated && <Badge variant="outline" className="text-wait">Changed since answered</Badge>}
      {c.needs_review && !correcting && c.question && c.question !== c.text && <p className="text-sm font-medium">{c.question}</p>}
      {(c.needs_review || editing) && !correcting && (
        <div className="flex flex-wrap items-center gap-2" data-open={c.needs_review && c.status === "unknown" ? "" : undefined}>
          {missing ? (
            <>
              <Button size="sm" variant="outline" disabled={answer.isPending} onClick={() => setCorrecting(true)}>Answer</Button>
              <Button size="sm" variant="ghost" disabled={answer.isPending} onClick={() => send("keep_open")}>Keep open</Button>
            </>
          ) : (
            <>
              <Button size="sm" variant="outline" disabled={answer.isPending} onClick={() => send("confirm")}>Confirm</Button>
              <Button size="sm" variant="ghost" disabled={answer.isPending} onClick={() => setCorrecting(true)}>Correct</Button>
            </>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button size="sm" variant="ghost" aria-label="More answers"><MoreHorizontal /></Button></DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {!missing && <DropdownMenuItem onSelect={() => send("keep_open")}>Keep open</DropdownMenuItem>}
              <DropdownMenuItem onSelect={() => send("reject")}>Mark wrong</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      {correcting && (
        <div className="space-y-2">
          <Textarea aria-label={missing ? "Answer" : "Corrected claim"} value={text} maxLength={1000} onChange={(e) => setText(e.target.value)} rows={2} autoFocus />
          <div className="flex gap-2">
            <Button size="sm" disabled={answer.isPending || !text.trim() || text === c.text} onClick={() => send("correct", { text })}>{missing ? "Save answer" : "Save correction"}</Button>
            <Button size="sm" variant="ghost" onClick={() => setCorrecting(false)}>Cancel</Button>
          </div>
        </div>
      )}
    </li>
  );
}
