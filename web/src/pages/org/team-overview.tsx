// Team overview: the enforcement map and the cross-team view (UX §11.3, §16.2; Arch §12.4).
// Persona: head of engineering, CISO. Job: see every agent at once (its latest real-model decision
// and whether its gate is really enforced), then by team, risk and capability. Never one 0–100 score.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { Bot, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { dashboardQuery, type OrgAgent, type OrgGroup } from "@/api/org";
import { AgentPeek } from "@/components/agent-peek";
import { Ago, DecisionBadge } from "@/components/decision";
import { PageHeader } from "@/components/layout";
import { SidePanel } from "@/components/side-panel";
import { EmptyState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import { LoadError, money, StatCard } from "./bits";

const route = getRouteApi("/team");
type By = "agent" | "team" | "risk_tier" | "capability";
const CAP: Record<string, string> = {
  moves_money: "Moves money", sends_messages: "Sends messages", changes_records: "Changes records", reads_data: "Reads data",
};

export function TeamPage() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const set = (patch: Partial<typeof search>) => navigate({ search: (s) => ({ ...s, ...patch }), replace: true });
  return (
    <div className="flex min-w-0">
      <div className="min-w-0 flex-1">
        <PageHeader crumbs={[{ label: "Agents", to: "/agents" }, { label: "Team overview" }]} />
        <div className="space-y-4 p-4 md:p-6">
          <h1 className="text-2xl font-semibold tracking-tight">Team overview</h1>
          <TeamOverview by={search.by} onBy={(by) => set({ by })} peek={search.peek} onPeek={(peek) => set({ peek })} />
        </div>
      </div>
      <SidePanel title={search.peek ?? ""} open={!!search.peek} onClose={() => set({ peek: undefined })}
                 fullPage={search.peek ? { to: "/agents/$name", params: { name: search.peek } } : undefined}>
        {search.peek && <AgentPeek name={search.peek} />}
      </SidePanel>
    </div>
  );
}

/** Mountable on a persona home with no props; the /team page drives it from the URL. */
export function TeamOverview(props: { by?: By; onBy?: (by: By) => void; peek?: string; onPeek?: (name?: string) => void }) {
  const q = useQuery(dashboardQuery);
  const [localBy, setLocalBy] = useState<By>("agent");
  const by = props.by ?? localBy;
  const setBy = props.onBy ?? setLocalBy;
  if (q.isPending) return <LoadingRows rows={5} />;
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Not for your role." />;
  const d = q.data;
  const t = d.totals;
  if (t.agents === 0) return <EmptyState icon={<Bot />} title="No agents yet">Connected agents appear here with their release decision and gate.</EmptyState>;
  return (
    <section className="space-y-4" aria-label="Team overview">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5">
        <StatCard label="Gate enforced" value={t.gate_enforced} of={t.agents} tone={t.gate_enforced < t.agents ? "wait" : "go"} />
        <StatCard label="Cleared (GO)" value={t.cleared} of={t.agents} />
        <StatCard label="Blocked (NO-GO)" value={t.blocked} tone={t.blocked ? "nogo" : undefined} />
        <StatCard label="No real-model result" value={t.no_real_result} tone={t.no_real_result ? "wait" : undefined} />
        <StatCard label="Must-pass rule failing" value={t.critical_failing} tone={t.critical_failing ? "nogo" : undefined} />
        <StatCard label="Reviews overdue" value={t.reviews_overdue} of={t.reviews_open} tone={t.reviews_overdue ? "nogo" : undefined} />
        <StatCard label="Full tracing" value={t.full_tracing} of={t.agents} />
        <StatCard label="Behind a required standard" value={t.standards_behind} tone={t.standards_behind ? "wait" : undefined} />
        <StatCard label="Spent on releases" value={money(t.offline_usd)} />   {/* the homes' "Real-model spend" is the whole $2 ledger */}
      </div>
      <Tabs value={by} onValueChange={(v) => setBy(v as By)}>
        <TabsList>
          <TabsTrigger value="agent">Agents</TabsTrigger>
          <TabsTrigger value="team">By team</TabsTrigger>
          <TabsTrigger value="risk_tier">By risk</TabsTrigger>
          <TabsTrigger value="capability">By capability</TabsTrigger>
        </TabsList>
      </Tabs>
      {by === "agent" ? <AgentTable agents={d.agents} onPeek={props.onPeek} /> : <GroupTable groups={d.groups[by]} />}
    </section>
  );
}

function AgentTable({ agents, onPeek }: { agents: OrgAgent[]; onPeek?: (name: string) => void }) {
  return (
    <div className="overflow-x-auto rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Agent</TableHead><TableHead>Latest real-model decision</TableHead><TableHead>Release gate</TableHead>
            <TableHead className="hidden md:table-cell">Team · risk</TableHead><TableHead className="hidden lg:table-cell">Tracing</TableHead>
            <TableHead className="hidden lg:table-cell">Evaluated</TableHead><TableHead className="hidden md:table-cell">Reviews</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {agents.map((a) => (
            <TableRow key={a.agent} className={cn(onPeek && "cursor-pointer")} onClick={() => onPeek?.(a.agent)}>
              <TableCell>
                {onPeek ? <span className="font-medium">{a.agent}</span>
                  : <Link to="/agents/$name" params={{ name: a.agent }} className="font-medium hover:underline">{a.agent}</Link>}
                <div className="text-xs text-muted-foreground">{a.title}</div>
              </TableCell>
              <TableCell>
                <DecisionBadge decision={a.decision} />
                {a.critical_failing.length > 0 && <div className="mt-1 text-xs text-nogo">{a.critical_failing.length} must-pass failing</div>}
              </TableCell>
              <TableCell>
                <div className={cn("text-sm font-medium", a.gate.enforced ? "text-go" : "text-wait")}>
                  {a.gate.enforced ? <span className="inline-flex items-center gap-1"><ShieldCheck className="size-4" aria-hidden />Enforced</span> : a.gate.status}
                </div>
                <div className="max-w-56 truncate text-xs text-muted-foreground" title={a.gate.note}>{a.gate.note}</div>
              </TableCell>
              <TableCell className="hidden md:table-cell text-sm">
                {a.team_name}
                <div className="text-xs text-muted-foreground">{a.risk_tier ? `${a.risk_tier}${a.risk_source === "inferred" ? " (inferred)" : ""}` : "risk unknown"}
                  {a.capabilities.length > 0 && ` · ${a.capabilities.map((c) => CAP[c] ?? c).join(", ")}`}</div>
              </TableCell>
              <TableCell className="hidden lg:table-cell text-sm">
                {a.conformance ? (a.conformance === "full" ? "Full" : <Badge variant="outline" className="border-wait text-wait">limited</Badge>) : <span className="text-muted-foreground">not checked</span>}
                {a.standards_behind?.length ? <div className="text-xs text-wait" title={a.standards_behind.join(", ")}>{a.standards_behind.length} standard{a.standards_behind.length === 1 ? "" : "s"} behind</div> : null}
              </TableCell>
              <TableCell className="hidden lg:table-cell text-sm">
                {a.evaluated_at ? <Ago at={a.evaluated_at} /> : <span className="text-muted-foreground">never</span>}
                {a.evaluated_at && !a.fresh && <Badge variant="outline" className="ml-1">stale</Badge>}
              </TableCell>
              <TableCell className="hidden md:table-cell text-sm tabular-nums">
                {a.reviews_open}{a.reviews_overdue > 0 && <span className="text-nogo"> · {a.reviews_overdue} overdue</span>}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function GroupTable({ groups }: { groups: OrgGroup[] }) {
  return (
    <div className="overflow-x-auto rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Group</TableHead><TableHead>Gate enforced</TableHead><TableHead>Cleared</TableHead>
            <TableHead>Blocked</TableHead><TableHead className="hidden md:table-cell">Must-pass failing</TableHead>
            <TableHead className="hidden md:table-cell">Reviews overdue</TableHead><TableHead className="hidden lg:table-cell">Spend</TableHead>
            <TableHead className="hidden lg:table-cell">Agents</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {groups.map((g) => (
            <TableRow key={g.key}>
              <TableCell className="font-medium">{g.label}</TableCell>
              <TableCell className="tabular-nums">{g.gate_enforced} / {g.agents}</TableCell>
              <TableCell className="tabular-nums">{g.cleared} / {g.agents}</TableCell>
              <TableCell className={cn("tabular-nums", g.blocked && "text-nogo")}>{g.blocked}</TableCell>
              <TableCell className={cn("hidden md:table-cell tabular-nums", g.critical_failing && "text-nogo")}>{g.critical_failing}</TableCell>
              <TableCell className="hidden md:table-cell tabular-nums">{g.reviews_overdue}</TableCell>
              <TableCell className="hidden lg:table-cell tabular-nums">{money(g.offline_usd)}</TableCell>
              <TableCell className="hidden lg:table-cell">
                <div className="flex flex-wrap gap-1">
                  {g.members.map((m) => <Button key={m} variant="outline" size="sm" className="h-6 px-2 text-xs" asChild>
                    <Link to="/agents/$name" params={{ name: m }}>{m}</Link></Button>)}
                </div>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
