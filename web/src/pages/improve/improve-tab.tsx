// Improve: every failure can become a learning (journey step 8; UX §10; L1–L8).
// Persona: the maintainer (engineer or PM) accepts or rejects each proposed change; the head of
// engineering reads the history and approves patterns shared across agents.
// Job: see what production and releases taught us, turn it into a test or a fix with one click,
// and see whether the fix worked. Nothing changes without a person; rejected stays rejected.
import { useQuery } from "@tanstack/react-query";
import { CircleCheck, History, Lightbulb, Share2 } from "lucide-react";
import { toast } from "sonner";
import type { LearningItem } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { historyQuery, improveQuery, patternsQuery, useDecidePattern } from "@/api/production";
import { Ago } from "@/components/decision";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import { agentRoute, useAgentNav } from "@/pages/agent/nav";
import { Stat } from "@/pages/production/bits";
import { FindingTable } from "@/pages/production/findings";
import { ITEM_STATUS, OUTCOME_TONE } from "./item";

const VIEWS = [["queue", "Issues"], ["cases", "Regression cases"], ["fixes", "Fixes"], ["history", "History"], ["patterns", "Across agents"]] as const;
type View = (typeof VIEWS)[number][0];

export function ImproveTab({ agent }: { agent: string }) {
  const s = agentRoute.useSearch();
  const set = useAgentNav();
  const view = (VIEWS.some(([k]) => k === s.iview) ? s.iview : "queue") as View;
  const q = useQuery(improveQuery(agent, "open"));
  if (q.isPending) return <LoadingRows rows={4} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const d = q.data;
  const cases = d.items.filter((i) => i.kind === "regression_case");
  const fixes = d.items.filter((i) => i.kind === "fix");
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        <Stat label="Open issues" value={d.counts.open} sub={`${d.counts.production} production · ${d.counts.release} release`} />
        <Stat label="On blocking rules" value={d.counts.blocking} tone={d.counts.blocking ? "text-nogo" : undefined}
              hint="Issues on rules that block a release when they fail in a release run" />
        <Stat label="Cases to review" value={d.counts.cases_to_review} tone={d.counts.cases_to_review ? "text-review" : undefined} />
        <Stat label="Fixes in progress" value={d.counts.fixes_open} />
        <Stat label="Fixes measured" value={d.counts.measured} />
      </div>
      <Tabs value={view} onValueChange={(v) => set({ iview: v, item: undefined }, true)}>
        <div className="-mx-4 overflow-x-auto px-4 md:mx-0 md:px-0">
          <TabsList>{VIEWS.map(([k, l]) => <TabsTrigger key={k} value={k}>{l}</TabsTrigger>)}</TabsList>
        </div>
      </Tabs>
      {view === "queue" && (d.queue.length === 0
        ? <EmptyState icon={<CircleCheck />} title="Nothing to learn from yet" />
        : <FindingTable rows={d.queue} selected={s.finding} onOpen={(id) => set({ finding: String(id) })} />)}
      {view === "cases" && <ItemList items={cases} empty="No regression cases yet" selected={s.item} onOpen={(id) => set({ item: String(id) })} />}
      {view === "fixes" && <ItemList items={fixes} empty="No fixes proposed yet" selected={s.item} onOpen={(id) => set({ item: String(id) })} />}
      {view === "history" && <HistoryList agent={agent} />}
      {view === "patterns" && <Patterns />}
    </div>
  );
}

function ItemList({ items, empty, selected, onOpen }: { items: LearningItem[]; empty: string; selected?: string; onOpen: (id: number) => void }) {
  if (items.length === 0) return <EmptyState icon={<Lightbulb />} title={empty}>From an issue: Add as regression test, or Propose fix.</EmptyState>;
  return (
    <ul className="divide-y rounded-lg border">
      {items.map((i) => {
        const [label, tone] = ITEM_STATUS[i.status] ?? [i.status, ""];
        return (
          <li key={i.id}>
            <button type="button" onClick={() => onOpen(i.id)}
                    className={cn("flex w-full flex-wrap items-center gap-2 px-3 py-2.5 text-left hover:bg-muted/50", selected === String(i.id) && "bg-muted")}>
              <span className="min-w-0 flex-1 text-sm font-medium">{i.title}</span>
              {i.outcome && <span className={cn("text-sm font-medium", OUTCOME_TONE[i.outcome])}>{i.outcome}</span>}
              <span className={cn("text-sm", tone)}>{label}</span>
              <span className="text-xs text-muted-foreground"><Ago at={i.decided_at ?? i.created_at} /></span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

const KIND_LABEL: Record<string, string> = {
  suggested: "Suggested", accepted: "Accepted", rejected: "Rejected", outcome: "Measured", verdict_marked: "Verdict marked",
  reevaluation_requested: "Re-evaluation requested", pattern_proposed: "Pattern proposed",
};

function HistoryList({ agent }: { agent: string }) {
  const q = useQuery(historyQuery(agent));
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  if (q.data.length === 0) return <EmptyState icon={<History />} title="No history yet" />;
  return (
    <ol className="space-y-1.5 text-sm">
      {q.data.map((e, i) => (
        <li key={i} className="flex flex-wrap gap-x-2">
          <span className={cn("font-medium", e.kind === "rejected" ? "text-nogo" : e.kind === "accepted" ? "text-go" : "")}>{KIND_LABEL[e.kind] ?? e.kind}</span>
          <span className="min-w-0 break-words">{e.note || e.subject}</span>
          <span className="text-xs text-muted-foreground">{e.by} · <Ago at={e.at} /></span>
        </li>
      ))}
    </ol>
  );
}

function Patterns() {
  const q = useQuery(patternsQuery);
  const decide = useDecidePattern();
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  if (q.data.length === 0) return <EmptyState icon={<Share2 />} title="No shared patterns yet">A failure class seen in two or more agents shows up here.</EmptyState>;
  return (
    <ul className="space-y-2">
      {q.data.map((p) => (
        <li key={p.id} className="space-y-1 rounded-lg border p-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{p.title}</span>
            <Badge variant="outline" className={p.status === "approved" ? "text-go" : p.status === "rejected" ? "text-muted-foreground" : "text-review"}>{p.status}</Badge>
            <span className="text-xs text-muted-foreground">{Object.entries(p.agents).map(([a, n]) => `${a} ${n}`).join(" · ")}</span>
          </div>
          <p className="text-sm">{String(p.body.mitigation)}</p>
          {p.status === "proposed" && (
            <div className="flex gap-2">
              <Button size="sm" disabled={decide.isPending} onClick={() => decide.mutate({ id: p.id, decision: "approve", reason: "" }, {
                onSuccess: () => toast.success("Approved for every agent's Library"), onError: (e) => toast.error(errorText(e)) })}>Approve pattern</Button>
              <Button size="sm" variant="outline" disabled={decide.isPending} onClick={() => decide.mutate({ id: p.id, decision: "reject", reason: "not a shared problem" }, {
                onSuccess: () => toast.success("Rejected"), onError: (e) => toast.error(errorText(e)) })}>Reject</Button>
            </div>
          )}
          {p.decided_by && <p className="text-xs text-muted-foreground">{p.decided_by} · <Ago at={p.decided_at} />{p.reason ? ` · ${p.reason}` : ""}</p>}
        </li>
      ))}
    </ul>
  );
}
