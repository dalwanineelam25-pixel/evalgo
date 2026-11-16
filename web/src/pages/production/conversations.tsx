// Live → Conversations: every production conversation, newest first; a row opens it in the
// drawer with its turns, check and judge results, and spans (Langfuse's sessions view).
import { useQuery } from "@tanstack/react-query";
import { Lock, MessagesSquare } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorText } from "@/api/queries";
import { productionConversationQuery, productionConversationsQuery, useMarkVerdict } from "@/api/production";
import { Ago } from "@/components/decision";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { ms } from "@/components/trace-view";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import { agentRoute, useAgentNav } from "@/pages/agent/nav";
import { BlockingRule, convName, Mono, Outcome, Severity, SimulatedBadge, usd } from "./bits";

const SHOW = [["all", "All"], ["failed", "Failed"], ["sampled", "Judged or sampled"]] as const;

export function ConversationsView({ agent, hours }: { agent: string; hours: number }) {
  const s = agentRoute.useSearch();
  const set = useAgentNav();
  const [only, setOnly] = useState<"all" | "failed" | "sampled">("all");
  const q = useQuery(productionConversationsQuery(agent, hours, only));
  return (
    <section className="space-y-3" aria-label="Production conversations">
      <Tabs value={only} onValueChange={(v) => setOnly(v as typeof only)}>
        <TabsList>{SHOW.map(([k, l]) => <TabsTrigger key={k} value={k}>{l}</TabsTrigger>)}</TabsList>
      </Tabs>
      {q.isPending ? <LoadingRows /> : q.isError ? <ErrorState error={q.error} retry={q.refetch} /> : q.data.length === 0 ? (
        <EmptyState icon={<MessagesSquare />} title="None match" />
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader><TableRow>
              <TableHead>Conversation</TableHead><TableHead>Checks</TableHead><TableHead className="hidden md:table-cell">Tools</TableHead>
              <TableHead className="hidden text-right sm:table-cell">Slowest</TableHead><TableHead className="hidden text-right lg:table-cell">Cost</TableHead>
              <TableHead className="text-right">When</TableHead>
            </TableRow></TableHeader>
            <TableBody>
              {q.data.map((r) => (
                <TableRow key={r.id} tabIndex={0} className="cursor-pointer" data-state={s.lconv === r.id ? "selected" : undefined}
                          onClick={() => set({ lconv: r.id })} onKeyDown={(e) => e.key === "Enter" && set({ lconv: r.id })}>
                  <TableCell>
                    <Mono>{convName(r.id)}</Mono>
                    <div className="text-xs text-muted-foreground">{r.turns} turns · <Mono>{r.version}</Mono></div>
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    {r.state !== "scored" ? <span className="text-sm text-muted-foreground">Arriving</span>
                      : r.failed.length ? <span className="text-sm font-medium text-nogo">{r.failed.length} failed</span>
                        : <span className="text-sm text-go">Passed</span>}
                    {r.judged ? <Badge variant="outline" className="ml-1.5">Judged</Badge>
                      : r.sampled ? <Badge variant="outline" className="ml-1.5 text-review">Waiting for judges</Badge> : null}
                  </TableCell>
                  <TableCell className="hidden whitespace-normal text-xs md:table-cell">{r.tools.join(", ") || "—"}</TableCell>
                  <TableCell className="hidden text-right tabular-nums sm:table-cell">{r.slowest_ms ? ms(r.slowest_ms) : "—"}</TableCell>
                  <TableCell className="hidden text-right tabular-nums lg:table-cell">{usd(r.cost_usd)}</TableCell>
                  <TableCell className="text-right text-xs text-muted-foreground"><Ago at={r.at} /></TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}

export function ConversationView({ agent, id }: { agent: string; id: string }) {
  const q = useQuery(productionConversationQuery(agent, id));
  const mark = useMarkVerdict();
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const c = q.data;
  const failed = c.results.filter((r) => r.outcome === "FAIL" || r.outcome === "NEEDS_REVIEW");
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        {c.environment === "simulated" && <SimulatedBadge />}
        <Mono>{c.version}</Mono>
        <span>{c.metrics.model_calls as number} calls · {usd(c.metrics.cost_usd as number)}</span>
        {c.sample_reason && <span>Sampled: {c.sample_reason}</span>}
        {Object.entries(c.cohort).map(([k, v]) => <span key={k}>{k.replace("app.", "")}: {v}</span>)}
        {c.redactions > 0 && <span className="text-wait">{c.redactions} redacted</span>}
        {((c as { restricted?: string[] }).restricted ?? []).length > 0 && (
          <Badge variant="outline" className="gap-1"><Lock aria-hidden /> Raw details hidden</Badge>
        )}
      </div>

      <section className="space-y-2" aria-label="Results">
        {failed.length === 0 && <p className="text-sm text-go">Every check passed or didn't apply</p>}
        {failed.map((r) => (
          <div key={r.check_id + r.kind} className="rounded-lg border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <Outcome outcome={r.outcome} /><Severity severity={r.severity} />
              {r.blocking && <BlockingRule />}
              <Badge variant="outline">{r.kind === "judge" ? "Judge" : "Code check"}</Badge>
            </div>
            <p className="mt-1 text-sm">{r.why}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              <Button size="sm" variant="outline" disabled={mark.isPending} onClick={() => mark.mutate(
                { agent, source: "production", ref: c.id, check_id: r.check_id, label: "false_positive",
                  note: "marked wrong from the conversation", judged: r.kind === "judge", judge_version: r.judge_version, ai_label: r.outcome },
                { onSuccess: (m) => toast.success(m.calibration ? `Marked wrong · ${m.calibration}` : "Marked wrong"),
                  onError: (e) => toast.error(errorText(e)) })}>Mark wrong</Button>
              <Button size="sm" variant="ghost" disabled={mark.isPending} onClick={() => mark.mutate(
                { agent, source: "production", ref: c.id, check_id: r.check_id, label: "correct", judged: r.kind === "judge",
                  judge_version: r.judge_version, ai_label: r.outcome },
                { onSuccess: () => toast.success("Confirmed"), onError: (e) => toast.error(errorText(e)) })}>Correct</Button>
            </div>
          </div>
        ))}
      </section>

      <section className="space-y-2" aria-label="Conversation">
        <h3 className="text-sm font-semibold">Conversation</h3>
        {c.content !== "kept" ? (
          <p className="text-sm text-muted-foreground">{c.content === "dropped" ? "Metadata only: content wasn't kept for this conversation"
            : c.content === "removed" ? "Content removed under the retention policy" : "No message content was sent"}</p>
        ) : c.turns.map((t) => (
          <div key={t.seq} className="space-y-1">
            <div className="rounded-md bg-muted px-3 py-2 text-sm">{t.user || <span className="text-muted-foreground">(no text)</span>}</div>
            <div className="rounded-md border px-3 py-2 text-sm">
              {t.reply || <span className="text-muted-foreground">(no text)</span>}
              {t.tools.length > 0 && <div className="mt-1 text-xs text-muted-foreground">called {t.tools.join(", ")} · {ms(t.latency_ms)}</div>}
            </div>
          </div>
        ))}
      </section>

      <details className="rounded-lg border">
        <summary className="cursor-pointer px-3 py-2 text-sm text-muted-foreground">All results · {c.results.length}</summary>
        <ul className="space-y-1 border-t p-3 text-sm">
          {c.results.map((r) => (
            <li key={r.check_id + r.kind} className="flex gap-2"><Outcome outcome={r.outcome} /><span className="min-w-0 break-words text-muted-foreground">{r.check_id}</span></li>
          ))}
        </ul>
      </details>
      <details className="rounded-lg border">
        <summary className="cursor-pointer px-3 py-2 text-sm text-muted-foreground">Spans · {c.spans.length}{c.events.length ? ` · events ${c.events.join(", ")}` : ""}</summary>
        <ul className="space-y-1 border-t p-3 font-mono text-xs">
          {c.spans.map((sp) => (
            <li key={sp.span_id} className={cn("flex justify-between gap-2", sp.status === "error" && "text-nogo")}>
              <span className="min-w-0 truncate">{sp.service} · {sp.name}{sp.model ? ` · ${sp.model}` : ""}</span>
              <span className="shrink-0 tabular-nums">{ms(sp.duration_ms)}{sp.tokens[0] != null ? ` · ${sp.tokens[0]}→${sp.tokens[1]} tok` : ""}</span>
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}
