// One proposed change, in the drawer: a regression case to approve (with its turns editable),
// or a fix: copy the brief for the coding assistant, link the PR, re-evaluate, measure.
import { useQuery } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { LearningItem } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { planQuery } from "@/api/checks";
import { improveQuery, useDecideCase, useFixStep } from "@/api/production";
import { BlocksBadge, HowBadge, JudgeBadge } from "@/components/checks/badges";
import { Ago } from "@/components/decision";
import { CopyButton, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { useAgentNav } from "@/pages/agent/nav";
import { Mono, pct, RateText } from "@/pages/production/bits";

export const ITEM_STATUS: Record<string, [string, string]> = {
  proposed: ["To review", "text-review"], added: ["Added to the golden set", "text-go"], rejected: ["Rejected", "text-muted-foreground"],
  drafted: ["Brief ready", "text-review"], pr_linked: ["PR linked", "text-wait"], re_evaluating: ["Re-evaluating", "text-wait"],
  measured: ["Measured", ""],
};
export const OUTCOME_TONE: Record<string, string> = {
  Improved: "text-go", "No clear improvement": "text-wait", Regressed: "text-nogo", Unmeasured: "text-muted-foreground",
};

export function LearningItemView({ agent, id }: { agent: string; id: number }) {
  const q = useQuery(improveQuery(agent, "open"));
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const it = q.data.items.find((i) => i.id === id);
  if (!it) return <ErrorState error={new Error("There's no such proposed change.")} />;
  return it.kind === "regression_case" ? <CaseView item={it} /> : <FixView item={it} />;
}

type Item = LearningItem;

function Lineage({ item }: { item: Item }) {
  const set = useAgentNav();
  return (
    <p className="text-xs text-muted-foreground">
      From <button type="button" className="underline-offset-2 hover:underline" onClick={() => set({ finding: String(item.finding_id), item: undefined })}>issue {item.finding_id}</button>
      {" · "}{item.created_by} · <Ago at={item.created_at} />
      {item.decided_by && <> · {item.status === "rejected" ? "rejected" : "decided"} by {item.decided_by}{item.reason ? `: ${item.reason}` : ""}</>}
    </p>
  );
}

function CaseView({ item }: { item: Item }) {
  const decide = useDecideCase();
  const body = item.body as { user_turns: string[]; expected: string; goal: string; lineage: Record<string, unknown>;
    check?: string; check_statement?: string; check_status?: string };
  const plan = useQuery(planQuery(item.agent));
  const checks = plan.data ? [...plan.data.layers.flatMap((l) => l.checks), ...plan.data.agent_checks] : [];
  const [turns, setTurns] = useState(body.user_turns.join("\n"));
  const [expected, setExpected] = useState(body.expected);
  const [check, setCheck] = useState<string | null>(null);
  const caughtBy = check ?? (checks.some((c) => c.id === body.lineage.check) ? String(body.lineage.check) : "");
  const picked = checks.find((c) => c.id === caughtBy);
  const [reason, setReason] = useState("");
  const open = item.status === "proposed";
  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <div className={cn("text-sm font-medium", ITEM_STATUS[item.status]?.[1])}>{ITEM_STATUS[item.status]?.[0]}</div>
        <Lineage item={item} />
        <p className="text-xs text-muted-foreground">Conversation <Mono>{String(body.lineage.trace_id)}</Mono> · version <Mono>{String(body.lineage.version)}</Mono></p>
      </div>
      <div className="grid gap-1.5">
        <label htmlFor="case-turns" className="text-sm font-medium">User messages · one per line</label>
        <Textarea id="case-turns" rows={Math.min(8, turns.split("\n").length + 1)} value={turns} disabled={!open} onChange={(e) => setTurns(e.target.value)} />
      </div>
      <div className="grid gap-1.5">
        <label htmlFor="case-expected" className="text-sm font-medium">Expected</label>
        <Input id="case-expected" value={expected} disabled={!open} onChange={(e) => setExpected(e.target.value)} />
      </div>
      {open ? (
        <div className="grid gap-1.5">
          <label htmlFor="case-check" className="text-sm font-medium">Caught by</label>
          <Select value={caughtBy || "none"} onValueChange={(v) => setCheck(v === "none" ? "" : v)}>
            <SelectTrigger id="case-check"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="none">Nothing yet</SelectItem>
              <SelectItem value="new">New check from the expected outcome</SelectItem>
              {checks.map((c) => <SelectItem key={c.id} value={c.id}>{c.statement}</SelectItem>)}
            </SelectContent>
          </Select>
          {!caughtBy && <p className="flex items-center gap-1.5 text-xs text-wait"><TriangleAlert className="size-3.5" aria-hidden />Nothing checks the expected outcome: this case can't fail on its own</p>}
          {picked && <div className="flex flex-wrap gap-1"><BlocksBadge c={picked} /><HowBadge how={picked.how} />{picked.how !== "code" && <JudgeBadge c={picked} />}</div>}
          {caughtBy === "new" && <p className="text-xs text-muted-foreground">A draft check, approved on the Evaluation tab</p>}
        </div>
      ) : body.check_statement ? (
        <p className="text-sm"><span className="text-muted-foreground">Caught by</span> {body.check_statement}
          {body.check_status === "draft" && <span className="text-muted-foreground"> · draft check</span>}</p>
      ) : item.status === "added" && (
        <p className="flex items-center gap-1.5 text-sm text-wait"><TriangleAlert className="size-4" aria-hidden />Nothing checks its expected outcome</p>
      )}
      {open && (
        <div className="flex flex-wrap gap-2">
          <Button disabled={decide.isPending} onClick={() => decide.mutate(
            { id: item.id, body: { decision: "approve", turns: turns.split("\n").map((t) => t.trim()).filter(Boolean), expected,
                                   ...(caughtBy ? { check: caughtBy } : {}) } },
            { onSuccess: () => toast.success("Added to the golden set as a regression case"), onError: (e) => toast.error(errorText(e)) })}>Add to the golden set</Button>
          <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why not" aria-label="Why not" className="h-9 min-w-32 flex-1" />
          <Button variant="outline" disabled={!reason.trim() || decide.isPending} onClick={() => decide.mutate(
            { id: item.id, body: { decision: "reject", reason } },
            { onSuccess: () => toast.success("Rejected; it won't be suggested again without new evidence"), onError: (e) => toast.error(errorText(e)) })}>Reject</Button>
        </div>
      )}
      {item.status === "added" && <p className="text-sm text-go">Golden set case <Mono>{String((item.outcome_data ?? {}).golden_id)}</Mono> · runs at the next release</p>}
    </div>
  );
}

type Rate = { k: number; n: number; rate: number | null; ci: number[] | null };

function FixView({ item }: { item: Item }) {
  const step = useFixStep();
  const body = item.body as { text: string; examples: unknown[] };
  const data = (item.outcome_data ?? {}) as { pr?: string; fix_version?: string; job?: string; before?: Rate; after?: Rate;
    release?: { release?: string; decision?: string; rule_outcomes?: string[]; state?: string } };
  const [pr, setPr] = useState(data.pr ?? "");
  const [version, setVersion] = useState(data.fix_version ?? "");
  const [reason, setReason] = useState("");
  const done = (msg: string) => ({ onSuccess: () => toast.success(msg), onError: (e: unknown) => toast.error(errorText(e)) });
  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className={cn("text-sm font-medium", ITEM_STATUS[item.status]?.[1])}>{ITEM_STATUS[item.status]?.[0]}</span>
          {item.outcome && <span className={cn("text-sm font-semibold", OUTCOME_TONE[item.outcome])}>{item.outcome}</span>}
        </div>
        <Lineage item={item} />
      </div>

      <section className="space-y-2" aria-label="Fix brief">
        <div className="flex items-center gap-2">
          <h3 className="text-sm font-semibold">Fix brief</h3>
          <Tooltip>
            <TooltipTrigger asChild>
              <span tabIndex={0}><Badge variant="outline">Your PR · EvalGo never writes</Badge></span>
            </TooltipTrigger>
            <TooltipContent className="max-w-xs">Your coding assistant opens the pull request from your account. EvalGo has no write access to the repository.</TooltipContent>
          </Tooltip>
          <CopyButton text={body.text} label="Copy for your coding assistant" className="ml-auto h-8 border" />
        </div>
        <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-md bg-muted p-3 text-xs">{body.text}</pre>
      </section>

      {item.status !== "rejected" && (
        <section className="space-y-2" aria-label="Pull request">
          <h3 className="text-sm font-semibold">Pull request</h3>
          <div className="flex flex-wrap gap-2">
            <Input value={pr} onChange={(e) => setPr(e.target.value)} placeholder="https://github.com/…/pull/12 or branch@commit" aria-label="Pull request" className="h-9 min-w-48 flex-1" />
            <Input value={version} onChange={(e) => setVersion(e.target.value)} placeholder="Version it ships as" aria-label="Fix version" className="h-9 w-44" />
            <Button variant={data.pr ? "outline" : "default"} disabled={!pr.trim() || step.isPending}
                    onClick={() => step.mutate({ id: item.id, step: "pr", body: { pr: pr.trim(), fix_version: version.trim() || null } }, done("PR linked"))}>
              {data.pr ? "Update" : "Link PR"}
            </Button>
          </div>
          {data.pr && (
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" disabled={step.isPending}
                      onClick={() => step.mutate({ id: item.id, step: "reevaluate", body: { scenarios: [], mode: "live", max_cost_usd: 0.02 } }, done("Re-evaluation queued"))}>
                Re-evaluate with the real model
              </Button>
              <Button size="sm" disabled={step.isPending} onClick={() => step.mutate({ id: item.id, step: "measure" }, done("Measured"))}>Did it work?</Button>
            </div>
          )}
        </section>
      )}

      {(data.before || data.release) && (
        <section className="space-y-1 rounded-lg border p-3 text-sm" aria-label="Outcome">
          <h3 className="text-sm font-semibold">Before and after</h3>
          {data.before && <div className="flex justify-between"><span className="text-muted-foreground">Before</span><span>failed <RateText k={data.before.k} n={data.before.n} ci={data.before.ci} /> ({pct(data.before.rate)})</span></div>}
          {data.after && <div className="flex justify-between"><span className="text-muted-foreground">After{data.fix_version ? <> · <Mono>{data.fix_version}</Mono></> : ""}</span><span>failed <RateText k={data.after.k} n={data.after.n} ci={data.after.ci} /> ({pct(data.after.rate)})</span></div>}
          {data.release && <div className="flex justify-between"><span className="text-muted-foreground">Re-evaluation</span><span>{data.release.decision ?? data.release.state ?? "—"}{data.release.release ? <> · <Mono>{data.release.release}</Mono></> : ""}</span></div>}
        </section>
      )}

      {["drafted", "pr_linked"].includes(item.status) && (
        <div className="flex gap-2">
          <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why not" aria-label="Why not" className="h-9" />
          <Button variant="outline" disabled={!reason.trim() || step.isPending} onClick={() => step.mutate({ id: item.id, step: "reject", reason }, done("Rejected"))}>Reject fix</Button>
        </div>
      )}
    </div>
  );
}
