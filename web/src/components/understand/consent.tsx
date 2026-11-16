// Consent before anything is sent to a model (UX §5 stage 1, §13.3; Arch §4.4; tracker C5).
// Persona: engineer. It shows exactly what the draft would send, where, and what is never
// read; the one button records the consent for that exact plan and starts the draft. If the
// plan changes before the click (new commit, new document), the server refuses and nothing is sent.
import { useQuery } from "@tanstack/react-query";
import { Lock, Send, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { errorText } from "@/api/queries";
import { consentPlanQuery, useDraft } from "@/api/understand";
import { Ago } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

const k = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

export function ConsentPanel({ agent, onDrafted }: { agent: string; onDrafted?: (jobId: string) => void }) {
  const q = useQuery(consentPlanQuery(agent));
  const draft = useDraft(agent);
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const p = q.data;
  const d = p.destination as { model: string; provider: string; route: string; max_cost_usd: number };
  const low = p.budget_left_usd != null && p.budget_left_usd < d.max_cost_usd;
  return (
    <div className="space-y-4">
      <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[auto_1fr]">
        <dt className="text-muted-foreground">Sent to</dt>
        <dd className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{d.model}</span>
          <Tooltip>
            <TooltipTrigger asChild><Badge variant="outline" tabIndex={0}>{d.provider}</Badge></TooltipTrigger>
            <TooltipContent className="max-w-72">{d.route}</TooltipContent>
          </Tooltip>
        </dd>
        <dt className="text-muted-foreground">Cost cap</dt>
        <dd className="tabular-nums">${d.max_cost_usd.toFixed(2)}{p.budget_left_usd != null && <span className="text-muted-foreground"> · ${p.budget_left_usd.toFixed(2)} left</span>}</dd>
        <dt className="text-muted-foreground">Code</dt>
        <dd className="font-mono text-xs">{p.ref} · {p.commit.slice(0, 12)} · {p.read_files} files read</dd>
      </dl>
      <section className="space-y-1.5">
        <h3 className="flex items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-muted-foreground">
          <Send className="size-3.5" />Sent <span className="tabular-nums">{p.sent.length} files · {k(p.sent_chars)} characters</span>
        </h3>
        <ul className="max-h-56 divide-y overflow-y-auto rounded-md border text-sm">
          {p.sent.map((s) => {
            const doc = p.documents.find((x) => x.name === s.name);
            return (
              <li key={s.name} className="flex items-center gap-2 px-3 py-1.5">
                <span className="min-w-0 flex-1 truncate font-mono text-xs">{s.name}</span>
                {doc && <Badge variant="outline" className={doc.approved ? "text-go" : ""}>{doc.approved ? "Approved policy" : "Document"}</Badge>}
                <span className="tabular-nums text-xs text-muted-foreground">{k(s.chars)}</span>
              </li>
            );
          })}
        </ul>
      </section>
      {p.skipped.length > 0 && (
        <section className="space-y-1.5">
          <h3 className="flex items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-muted-foreground"><Lock className="size-3.5" />Never read <span className="tabular-nums">{p.skipped.length}</span></h3>
          <ul className="flex flex-wrap gap-1.5">
            {p.skipped.map((s) => (
              <Tooltip key={s.path as string}>
                <TooltipTrigger asChild><li tabIndex={0} className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">{s.path as string}</li></TooltipTrigger>
                <TooltipContent>{s.why as string}</TooltipContent>
              </Tooltip>
            ))}
          </ul>
        </section>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <Button disabled={draft.isPending || low} onClick={() => draft.mutate(p.hash, {
          onSuccess: (job) => { toast.success("Drafting started"); onDrafted?.((job as { id: string }).id); },
          onError: (e) => { toast.error(`Not started: ${errorText(e)}`); q.refetch(); },
        })}>
          <ShieldCheck /> {p.consented ? "Agree and draft again" : "Agree and draft"}
        </Button>
        {p.consented && <span className="text-xs text-muted-foreground">Agreed by {p.consented.by.split(" (")[0]} · <Ago at={p.consented.at} /></span>}
        {low && <span className="text-xs text-wait">Not enough real-model budget left</span>}
      </div>
    </div>
  );
}
