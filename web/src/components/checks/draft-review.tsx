// Drafted rules or drafted test conversations, reviewed in place (setup's Rules and Conversations
// steps). Persona: product manager. Job: keep what's right, leave out what isn't, and never hit a
// dead end (B3, new-user test 16 Nov): a rule EvalGo can't check as written says why, right here,
// and can be kept as a check in plain words. Each row is the Inbox item's review card.
import { useQuery } from "@tanstack/react-query";
import { Check, TriangleAlert } from "lucide-react";
import { toast } from "sonner";
import { usePlainWordsCheck } from "@/api/checks";
import type { CollabItem } from "@/api/gen/types.gen";
import { collabInboxQuery, useInboxDecision } from "@/api/org";
import { errorText } from "@/api/queries";
import { ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Pill } from "./badges";

const KIND = { rule: "confirm_rule", scenario: "confirm_scenario" } as const;

export function DraftReview({ agent, kind }: { agent: string; kind: "rule" | "scenario" }) {
  const q = useQuery(collabInboxQuery);
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const items = q.data.open.filter((i) => i.agent === agent && i.item_kind === KIND[kind]);
  if (!items.length) return null;
  return (
    <ul className="divide-y rounded-lg border" aria-label={kind === "rule" ? "Drafted rules" : "Drafted conversations"}>
      {items.map((i) => <DraftRow key={i.id} item={i} />)}
    </ul>
  );
}

export function DraftRow({ item }: { item: CollabItem }) {
  const decide = useInboxDecision();
  const plainWords = usePlainWordsCheck();
  const c = item.card;
  const [yes, no] = c.answers;
  const rule = item.rule as { severity?: string } | null;
  const scenario = item.scenario as { user_turns?: string[]; expected?: string | null } | null;
  const why = c.evidence.find((e) => e.label === "Why it can't be checked")?.text;
  const source = c.evidence.find((e) => e.label !== "Why it can't be checked" && e.label !== "Why EvalGo drafted it");
  const busy = decide.isPending || plainWords.isPending;
  const act = (decision: "approved" | "rejected") => decide.mutate({ id: item.id, decision, note: "" }, {
    onSuccess: () => toast.success(c.answers.find((a) => a.decision === decision)?.label ?? "Saved"),
    onError: (e) => toast.error(`Not saved: ${errorText(e)}`),
  });
  return (
    <li className="space-y-2 p-3">
      <div className="flex flex-wrap items-start gap-2">
        <p className="min-w-0 flex-1 text-sm font-medium">{c.subject ?? c.ask}</p>
        {rule && !c.alternative && (rule.severity === "critical"
          ? <Pill tone="plain" tip="Breaking it blocks a release">Blocks</Pill>
          : <Pill tip="Breaking it is reported; it doesn't block a release">Reported</Pill>)}
      </div>
      {scenario && (
        <ol className="space-y-1">{(scenario.user_turns ?? []).map((t, n) => <li key={n} className="border-l-2 border-l-blue-500 pl-2 text-sm">{t}</li>)}</ol>
      )}
      {scenario?.expected && <p className="text-xs text-muted-foreground">Expected: {scenario.expected}</p>}
      {source && !scenario && <p className="text-xs text-muted-foreground"><span className="font-medium">{source.label}</span>{source.text ? ` · ${source.text}` : ""}</p>}
      {why && (
        <p className="flex items-start gap-1.5 text-sm text-wait"><TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span>Can't be checked as written: {why}</span></p>
      )}
      {item.can_decide ? (
        <div className="flex flex-wrap gap-2">
          {c.alternative === "plain_words" ? (
            <Button size="sm" disabled={busy} onClick={() => plainWords.mutate(item.id, {
              onSuccess: (r) => toast.success(`Kept as ${r.drafts} draft check${r.drafts === 1 ? "" : "s"}`),
              onError: (e) => toast.error(`Not saved: ${errorText(e)}`),
            })}>Check it in plain words instead</Button>
          ) : (
            <Button size="sm" disabled={busy || item.outdated} onClick={() => act("approved")}><Check /> {yes.label}</Button>
          )}
          <Button size="sm" variant="outline" disabled={busy} onClick={() => act("rejected")}>{no.label}</Button>
          <Button size="sm" variant="ghost" asChild><a href={`/inbox?item=${item.id}`}>Discuss</a></Button>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">Needs: {item.needs_label.toLowerCase()}</p>
      )}
    </li>
  );
}
