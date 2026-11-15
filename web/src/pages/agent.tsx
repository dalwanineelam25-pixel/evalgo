// Agent workspace: one header with separate facts, then tabs for the sub-jobs (UX §3.2).
// Persona: developer, domain owner. Job: what's this agent held to, what's missing, and
// what happened in its runs? Primary action: open the release behind the decision.
// A run opens in the side panel; a trial opens inside it (layers, UX §7.4).
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { ArrowLeft, CircleCheck, CircleMinus, CircleX, FlaskConical, ListChecks } from "lucide-react";
import type { AgentDetail } from "@/api/gen/types.gen";
import { agentQuery, agentReleasesQuery } from "@/api/queries";
import { Ago, CiStatus, DecisionBadge } from "@/components/decision";
import { PageHeader } from "@/components/layout";
import { ReleaseView } from "@/components/release-view";
import { SidePanel } from "@/components/side-panel";
import { JobsList } from "@/components/jobs-list";
import { RunDialog } from "@/components/run-dialog";
import { CopyText, EmptyState, ErrorState, LoadingRows, TechnicalView } from "@/components/states";
import { TrialView } from "@/components/trial-view";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ConnectCi } from "@/components/connect-ci";
import { JourneyCard } from "@/components/journey";
import { cn } from "@/lib/utils";

const route = getRouteApi("/agents/$name");

export function AgentPage() {
  const { name } = route.useParams();
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const agent = useQuery(agentQuery(name));
  const set = (patch: Partial<typeof search>) => navigate({ search: (s) => ({ ...s, ...patch }) });
  const row = agent.data?.row;

  return (
    <>
      <PageHeader
        crumbs={[{ label: "Agents", to: "/agents" }, { label: name }]}
        actions={row && (
          <>
            {row.release_id && <Button size="sm" variant="outline" className="hidden sm:inline-flex" onClick={() => set({ tab: "runs", release: row.release_id!, trial: undefined })}>Open the latest release</Button>}
            <Button size="sm" onClick={() => set({ run: true, rerun: undefined })}>Run evaluation</Button>
          </>
        )}
      />
      <div className="flex min-h-0 flex-1">
        <div className="@container min-w-0 flex-1 space-y-6 p-4 md:p-6">
          {agent.isPending ? <LoadingRows /> : agent.isError ? <ErrorState error={agent.error} retry={agent.refetch} /> : row && (
            <>
              <div>
                <h1 className="text-2xl font-semibold tracking-tight">{row.name}</h1>
                <p className="text-muted-foreground">{row.title}</p>
              </div>
              <Facts a={agent.data} onPlan={() => { set({ tab: "plan" }); setTimeout(() => document.getElementById("fix-list")?.scrollIntoView({ behavior: "smooth", block: "start" }), 150); }} />
              <JourneyCard journey={agent.data.journey} go={{ tab: (tab) => set({ tab }), run: () => set({ run: true, rerun: undefined }) }} />
              <Tabs value={search.tab} onValueChange={(t) => set({ tab: t as typeof search.tab })}>
                <TabsList>
                  <TabsTrigger value="runs">Runs</TabsTrigger>
                  <TabsTrigger value="plan">Plan</TabsTrigger>
                  <TabsTrigger value="gate">Release gate</TabsTrigger>
                </TabsList>
                <TabsContent value="runs" className="space-y-4 pt-4">
                  <JobsList agent={name} onOpenRelease={(release) => set({ tab: "runs", release, trial: undefined })} />
                  <Runs name={name} kind={search.kind} selected={search.release}
                        onKind={(kind) => set({ kind })} onOpen={(release) => set({ release, trial: undefined })} />
                </TabsContent>
                <TabsContent value="plan" className="pt-4"><Plan a={agent.data} onRun={() => set({ run: true, rerun: undefined })} /></TabsContent>
                <TabsContent value="gate" className="pt-4"><Gate a={agent.data} /></TabsContent>
              </Tabs>
            </>
          )}
        </div>
        <RunDialog agent={name} open={!!search.run} rerun={search.rerun}
                   onClose={() => set({ run: undefined, rerun: undefined })}
                   onStarted={() => set({ tab: "runs", run: undefined, rerun: undefined })} />
        <RunPanel name={name} kind={search.kind} release={search.release} trial={search.trial}
                  onRelease={(release) => set({ release, trial: undefined })} onTrial={(trial) => set({ trial })} />
      </div>
    </>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5 rounded-lg border p-4">
      <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</div>
      {children}
    </div>
  );
}

/** Four separate facts, never one ambiguous "Healthy" (UX §3.2). */
function Facts({ a, onPlan }: { a: AgentDetail; onPlan: () => void }) {
  const r = a.row;
  return (
    <div className="grid gap-3 @lg:grid-cols-2 @5xl:grid-cols-4">
      <Fact label="Release decision">
        <DecisionBadge decision={r.decision} />
        <p className="font-medium">{r.decision.answer}</p>
        <p className="text-xs text-muted-foreground">{r.evaluated_at ? <>Real model · <Ago at={r.evaluated_at} /></> : "No real-model run yet"}</p>
        {r.practice && <p className="text-xs text-muted-foreground"><FlaskConical className="mr-1 inline size-3.5 align-[-2px]" aria-hidden />Practice run: {r.practice.decision.label}</p>}
      </Fact>
      <Fact label="Next step">
        <p className="font-medium">{r.next_step}</p>
        {r.reason && <p className="text-sm text-muted-foreground">{r.reason}</p>}
      </Fact>
      <Fact label="What EvalGo can see">
        {a.coverage ? (
          <>
            <p className="font-medium">{a.coverage.full ? "Full coverage" : "Limited coverage"}</p>
            {!a.coverage.full && <p className="text-sm text-muted-foreground">{a.coverage.missing.length} {a.coverage.missing.length === 1 ? "thing" : "things"} missing</p>}
            {!a.coverage.full && <Button variant="link" className="h-auto justify-start p-0" onClick={onPlan}>See the fix list</Button>}
          </>
        ) : <p className="text-sm text-muted-foreground">Not checked yet: run <code>evalgo verify {r.name}</code>.</p>}
      </Fact>
      <Fact label="CI gate"><CiStatus ci={r.ci} /></Fact>
    </div>
  );
}

const KINDS = [["all", "All"], ["real", "Real model"], ["practice", "Practice runs"], ["selftest", "Self-tests"]] as const;

function Runs({ name, kind, selected, onKind, onOpen }: {
  name: string; kind: (typeof KINDS)[number][0]; selected?: string; onKind: (k: (typeof KINDS)[number][0]) => void; onOpen: (id: string) => void;
}) {
  const runs = useQuery(agentReleasesQuery(name, kind));
  return (
    <div className="space-y-3">
      <Tabs value={kind} onValueChange={(k) => onKind(k as typeof kind)}>
        <TabsList>{KINDS.map(([k, label]) => <TabsTrigger key={k} value={k}>{label}</TabsTrigger>)}</TabsList>
      </Tabs>
      {kind === "selftest" && <p className="text-sm text-muted-foreground">Deliberately broken builds of this agent, used to prove EvalGo blocks them. They never set the agent's decision.</p>}
      {kind === "practice" && <p className="text-sm text-muted-foreground">Practice runs use pre-written model replies. They check the agent's code, but can't approve a release.</p>}
      {runs.isPending ? <LoadingRows /> : runs.isError ? <ErrorState error={runs.error} retry={runs.refetch} /> : runs.data.length === 0 ? (
        <EmptyState icon={<ListChecks />} title="No runs of this kind yet">Use <b>Run evaluation</b> above to start one.</EmptyState>
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Decision</TableHead><TableHead>Kind of run</TableHead><TableHead className="hidden sm:table-cell">Scenarios</TableHead><TableHead>When</TableHead></TableRow></TableHeader>
            <TableBody>
              {runs.data.map((r) => (
                <TableRow key={r.id} data-state={r.id === selected ? "selected" : undefined} className="cursor-pointer" onClick={() => onOpen(r.id)}>
                  <TableCell>
                    <DecisionBadge decision={r.decision} />
                    {!r.signature_ok && <div className="text-xs text-nogo">signature not verified</div>}
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    {r.kind === "real" ? <>Real model <span className="text-xs text-muted-foreground">{r.model}</span></>
                      : r.kind === "practice" ? <span className="inline-flex items-center gap-1"><FlaskConical className="size-3.5" aria-hidden />Practice run</span>
                      : <>Self-test: <span className="text-muted-foreground">{r.broken_on_purpose}</span></>}
                  </TableCell>
                  <TableCell className="hidden sm:table-cell">{r.scenarios.join(", ")} × {r.trials_per_scenario}</TableCell>
                  <TableCell><Ago at={r.at} /></TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}

/** The selected run, and inside it a trial, in the side panel; J/K move between runs. */
function RunPanel({ name, kind, release, trial, onRelease, onTrial }: {
  name: string; kind: (typeof KINDS)[number][0]; release?: string; trial?: string;
  onRelease: (id?: string) => void; onTrial: (id?: string) => void;
}) {
  const runs = useQuery({ ...agentReleasesQuery(name, kind), enabled: !!release }).data ?? [];
  if (!release) return null;
  const i = runs.findIndex((r) => r.id === release);
  return (
    <SidePanel
      title={trial ? `Trial ${trial}` : `Release ${release}`} open onClose={() => (trial ? onTrial(undefined) : onRelease(undefined))}
      onPrev={!trial && i > 0 ? () => onRelease(runs[i - 1].id) : undefined}
      onNext={!trial && i >= 0 && i < runs.length - 1 ? () => onRelease(runs[i + 1].id) : undefined}
      fullPage={{ to: "/releases/$releaseId", params: { releaseId: release }, search: { trial } }}
    >
      {trial ? (
        <div className="space-y-4">
          <Button variant="ghost" size="sm" onClick={() => onTrial(undefined)}><ArrowLeft /> Back to the release</Button>
          <TrialView releaseId={release} trialId={trial} />
        </div>
      ) : <ReleaseView id={release} onOpenTrial={(t) => onTrial(t)} />}
    </SidePanel>
  );
}

function Plan({ a, onRun }: { a: AgentDetail; onRun: () => void }) {
  return (
    <div className="space-y-8">
      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Rules it's held to</h2>
        {a.rules.length ? (
          <>
            <p className="text-sm text-muted-foreground">From the package {a.package_id} v{a.package_version}. <Link to="/library" search={{ agent: a.row.name }} className="underline underline-offset-4">See it in the Library</Link></p>
            <ul className="divide-y rounded-lg border">
              {a.rules.map((r) => (
                <li key={r.id} className="flex flex-wrap items-start gap-2 px-4 py-3">
                  <Badge variant={r.advisory ? "outline" : "default"}>{r.severity}</Badge>
                  <span className="min-w-0 flex-1">{r.statement}</span>
                  {r.advisory && <span className="text-xs text-muted-foreground">advisory: can't cause a NO-GO by itself</span>}
                </li>
              ))}
            </ul>
          </>
        ) : <p className="text-sm text-muted-foreground">No approved rules yet. Drafted rules wait in the Inbox.</p>}
      </section>

      {a.coverage && (
        <section className="space-y-3">
          <h2 className="text-lg font-semibold">What EvalGo can see</h2>
          <p className="text-sm text-muted-foreground">
            {a.coverage.full ? "Full coverage: EvalGo can observe everything the Integration Spec asks for." : "Limited coverage: decisions for this agent only cover what EvalGo can observe."}
            {" "}Checked <Ago at={a.coverage.checked_at} />.
          </p>
          <ul className="space-y-2">
            {a.coverage.missing.map((m) => (
              <li key={m.code} className="flex gap-2"><CircleX className="mt-0.5 size-4 shrink-0 text-wait" aria-label="Missing" /><div><p className="font-medium">{m.title}</p><p className="text-sm text-muted-foreground">{m.detail}</p></div></li>
            ))}
            {a.coverage.other.map((m) => (
              <li key={m.code} className="flex gap-2">
                {m.status.startsWith("met") ? <CircleCheck className="mt-0.5 size-4 shrink-0 text-go" aria-label="Met" /> : <CircleMinus className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-label="Not applicable" />}
                <div><p className={cn(!m.status.startsWith("met") && "text-muted-foreground")}>{m.title}{!m.status.startsWith("met") && " (not applicable)"}</p><p className="text-sm text-muted-foreground">{m.detail}</p></div>
              </li>
            ))}
          </ul>
          {a.coverage.fixes.length > 0 && (
            <div className="space-y-2">
              <h3 id="fix-list" className="scroll-mt-20 font-semibold">Fix list</h3>
              <p className="text-sm text-muted-foreground">The developer's own coding assistant can make these changes in the agent's repository; EvalGo never edits it.</p>
              <ol className="list-decimal space-y-2 pl-5">
                {a.coverage.fixes.map((f, i) => <li key={i}><p>{f.fix}</p><p className="text-sm text-muted-foreground">Now: {f.observed}</p></li>)}
              </ol>
              <TechnicalView label="Copy the fix list for the coding assistant" data={a.coverage.brief} />
            </div>
          )}
        </section>
      )}

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Run it again</h2>
        <p className="text-sm text-muted-foreground">EvalGo's harness runs it in its isolated machine. Only a run with the real model can approve a release.</p>
        <Button onClick={onRun}>Run evaluation</Button>
        <details className="text-sm text-muted-foreground"><summary className="cursor-pointer">Or run it from the harness terminal</summary><div className="mt-2"><CopyText text={a.command} /></div></details>
      </section>
    </div>
  );
}

function Gate({ a }: { a: AgentDetail }) {
  return (
    <div className="space-y-4">
      <ConnectCi agent={a.row.name} />
      <h3 className="text-sm font-semibold">Other pipelines</h3>
      <p className="text-sm text-muted-foreground">Any pipeline can run <code>evalgo check</code> offline (template <code>ci/evalgo-gate.yml</code>). EvalGo can't prove such a pipeline blocks a release, so it never shows it as enforced.</p>
      {a.checks.length ? (
        <div className="rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Result</TableHead><TableHead>Reason</TableHead><TableHead>Where it ran</TableHead><TableHead>When</TableHead></TableRow></TableHeader>
            <TableBody>
              {a.checks.map((c, i) => (
                <TableRow key={i} className="align-top">
                  <TableCell>{c.counts_as_ci
                    ? <span className={cn("font-medium", c.passed ? "text-go" : "text-nogo")}>{c.passed ? "Passed" : "Blocked"}</span>
                    : <span className="text-muted-foreground">{c.passed ? "Passed" : "Blocked"} (local test)</span>}</TableCell>
                  <TableCell className="whitespace-normal">{c.reason}<div className="font-mono text-xs text-muted-foreground">{c.digest.slice(0, 19)}…</div></TableCell>
                  <TableCell className="whitespace-normal">{c.ci_run ? <a href={c.ci_run} className="underline underline-offset-4">{c.where}</a> : c.where}
                    <div className="text-xs text-muted-foreground">{c.counts_as_ci ? "CI run" : "not CI, so it doesn't count as the gate"}</div></TableCell>
                  <TableCell><Ago at={c.at} /></TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : <p className="text-sm text-muted-foreground">No gate check recorded yet.</p>}
    </div>
  );
}
