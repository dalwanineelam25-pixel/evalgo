// The agent workspace (UX §3.2; pick 4A): one header with the decision and the primary
// action, then a tab per sub-job. Drawers (a run, a trace, the brief, a live conversation)
// open over any tab and live in the URL. Each tab is its own file; W3 owns Evaluation,
// W4 Gate, W5 Live and Improve. The frame, Overview, Runs and Traces are W1's.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowLeft, ChevronDown, FlaskConical, Play } from "lucide-react";
import { agentQuery } from "@/api/queries";
import { setupQuery } from "@/api/ux";
import { DecisionBadge, nextAction } from "@/components/decision";
import { PageHeader } from "@/components/layout";
import { ReleaseView } from "@/components/release-view";
import { RunDialog } from "@/components/run-dialog";
import { SidePanel } from "@/components/side-panel";
import { ErrorState, LoadingRows } from "@/components/states";
import { TrialView } from "@/components/trial-view";
import { LiveConversationView } from "@/components/live-view";
import { hasProductionDrawer, ProductionDrawer } from "@/pages/production/drawers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { BriefView } from "./brief";
import { EvaluationDrawer, EvaluationTab } from "./evaluation";
import { GateTab } from "./gate";
import { ImproveTab } from "./improve";
import { LiveTab } from "./live";
import { AGENT_TABS, agentRoute, useAgentNav } from "./nav";
import { OverviewTab } from "./overview";
import { RunsTab } from "./runs";
import { TracesTab } from "./traces";

const LABEL: Record<(typeof AGENT_TABS)[number], string> = {
  overview: "Overview", evaluation: "Evaluation", runs: "Runs", traces: "Traces", gate: "Gate", live: "Live", improve: "Improve",
};

export function AgentPage() {
  const { name } = agentRoute.useParams();
  const search = agentRoute.useSearch();
  const set = useAgentNav();
  const agent = useQuery(agentQuery(name));
  const setup = useQuery(setupQuery(name));
  const row = agent.data?.row;
  const setupLeft = setup.data && !setup.data.complete;
  // One primary button per screen: "Run evaluation" is primary only when running is the next step.
  const runNext = !!row && nextAction(row) === "run";

  return (
    <>
      <PageHeader
        crumbs={[{ label: "Agents", to: "/agents" }, { label: name }]}
        actions={row && (
          <>
            {setupLeft && (
              <Button size="sm" variant="outline" className="hidden sm:inline-flex" asChild>
                <Link to="/agents/$name/setup" params={{ name }}>Continue setup</Link>
              </Button>
            )}
            {row.runnable && <div className="flex">
              <Button size="sm" variant={runNext ? "default" : "outline"} className="rounded-r-none" onClick={() => set({ run: true, rerun: undefined })}><Play /> Run evaluation</Button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button size="sm" variant={runNext ? "default" : "outline"} className={cn("rounded-l-none px-2", runNext ? "border-l border-primary-foreground/20" : "border-l-0")} aria-label="More actions"><ChevronDown /></Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  {row.release_id && <DropdownMenuItem onSelect={() => set({ tab: "runs", release: row.release_id!, trial: undefined })}>Open latest result</DropdownMenuItem>}
                  <DropdownMenuItem asChild><Link to="/agents/$name/setup" params={{ name }}>Setup</Link></DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => set({ tab: "gate" })}>Gate code</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>}
          </>
        )}
      />
      <div className="flex min-h-0 flex-1">
        <div className="@container min-w-0 flex-1 space-y-4 p-4 md:p-6">
          {agent.isPending ? <LoadingRows /> : agent.isError ? <ErrorState error={agent.error} retry={agent.refetch} /> : row && (
            <>
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <h1 className="text-2xl font-semibold tracking-tight">{row.name}</h1>
                  <DecisionBadge decision={row.decision} />
                  {!row.release_id && row.practice && (
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span tabIndex={0} className="inline-flex items-center gap-1 text-xs text-muted-foreground"><FlaskConical className="size-3.5" />Practice: {row.practice.decision.label}</span>
                      </TooltipTrigger>
                      <TooltipContent>Practice runs use pre-written model replies and can't approve a release</TooltipContent>
                    </Tooltip>
                  )}
                  <span className={cn("text-xs font-medium", { go: "text-go", nogo: "text-nogo", wait: "text-wait" }[row.ci.tone])}>Gate: {row.ci.status}</span>
                  {row.gate_refuses && <span className="max-w-96 truncate text-xs text-muted-foreground" title={row.gate_refuses}>{row.gate_refuses}</span>}
                  {!row.gate_refuses && (row.required_missing ?? 0) > 0 && (
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <Link to="/agents/$name" params={{ name }} search={{ tab: "evaluation" }}>
                          <Badge variant="outline" className="text-wait">{row.required_missing} required standard{row.required_missing === 1 ? "" : "s"} not adopted</Badge>
                        </Link>
                      </TooltipTrigger>
                      <TooltipContent>Not in its plan, so the gate doesn't check them yet</TooltipContent>
                    </Tooltip>
                  )}
                  {!row.runnable && (
                    <Tooltip>
                      <TooltipTrigger asChild><Badge variant="outline" tabIndex={0} className="text-wait">{row.connection === "traces" ? "Traces only" : "Black box"}</Badge></TooltipTrigger>
                      <TooltipContent>No code connected: EvalGo can't run it in its sandbox</TooltipContent>
                    </Tooltip>
                  )}
                </div>
                <p className="text-sm text-muted-foreground">{row.title}</p>
              </div>
              <Tabs value={search.tab} onValueChange={(t) => set({ tab: t as typeof search.tab })}>
                <div className="-mx-4 overflow-x-auto px-4 md:mx-0 md:px-0">
                  <TabsList>
                    {AGENT_TABS.map((t) => <TabsTrigger key={t} value={t}>{LABEL[t]}</TabsTrigger>)}
                  </TabsList>
                </div>
                <TabsContent value="overview" className="pt-2"><OverviewTab agent={name} /></TabsContent>
                <TabsContent value="evaluation" className="pt-2"><EvaluationTab agent={name} /></TabsContent>
                <TabsContent value="runs" className="pt-2"><RunsTab agent={name} /></TabsContent>
                <TabsContent value="traces" className="pt-2"><TracesTab agent={name} /></TabsContent>
                <TabsContent value="gate" className="pt-2"><GateTab agent={name} /></TabsContent>
                <TabsContent value="live" className="pt-2"><LiveTab agent={name} /></TabsContent>
                <TabsContent value="improve" className="pt-2"><ImproveTab agent={name} /></TabsContent>
              </Tabs>
            </>
          )}
        </div>
        <RunDialog agent={name} open={!!search.run && !!row?.runnable} rerun={search.rerun}
                   onClose={() => set({ run: undefined, rerun: undefined })}
                   onStarted={() => set({ tab: "runs", run: undefined, rerun: undefined })} />
        <Drawers name={name} />
      </div>
    </>
  );
}

/** One drawer at a time, innermost first: a trace, then a run (with a trial), the brief, a live conversation. */
function Drawers({ name }: { name: string }) {
  const s = agentRoute.useSearch();
  const set = useAgentNav();
  if (s.trace) {
    const [releaseId, trialId] = s.trace.split("/");
    return (
      <SidePanel title={`Trace ${trialId ?? ""}`} open onClose={() => set({ trace: undefined })}
                 fullPage={{ to: "/releases/$releaseId", params: { releaseId }, search: { trial: trialId } }}>
        {releaseId && trialId ? <TrialView releaseId={releaseId} trialId={trialId} layer="trace" /> : <ErrorState error={new Error("That trace link is incomplete.")} />}
      </SidePanel>
    );
  }
  if (s.release) {
    return (
      <SidePanel
        title={s.trial ? `Conversation ${s.trial}` : `Run ${s.release}`} open
        onClose={() => (s.trial ? set({ trial: undefined }) : set({ release: undefined }))}
        fullPage={{ to: "/releases/$releaseId", params: { releaseId: s.release }, search: { trial: s.trial } }}
      >
        {s.trial ? (
          <div className="space-y-3">
            <Button variant="ghost" size="sm" onClick={() => set({ trial: undefined })}><ArrowLeft /> Run {s.release}</Button>
            <TrialView releaseId={s.release} trialId={s.trial} />
          </div>
        ) : <ReleaseView id={s.release} onOpenTrial={(trial) => set({ trial })} />}
      </SidePanel>
    );
  }
  if (s.brief) {
    return <SidePanel title="Brief" open onClose={() => set({ brief: undefined })}><BriefView agent={name} /></SidePanel>;
  }
  if (s.check || s.scenario) return <EvaluationDrawer agent={name} />;
  if (hasProductionDrawer(s)) return <ProductionDrawer agent={name} />;
  if (s.live) {
    return (
      <SidePanel title={`Conversation ${s.live.split("/")[1] ?? ""}`} open onClose={() => set({ live: undefined })}>
        <LiveConversationView agent={name} sessionAndId={s.live} />
      </SidePanel>
    );
  }
  return null;
}
