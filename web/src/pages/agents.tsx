// Agents: which agents can ship, and what's blocking each one?
// Persona: release owner. Primary action: open the agent behind a blocker.
// A list that's a tool: filters, search and sort on the server and in the URL; a row
// opens the side panel; J/K move through it (evalgo-app-ui: list pattern).
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { flexRender, getCoreRowModel, useReactTable, type ColumnDef } from "@tanstack/react-table";
import { ArrowDown, Bot, ChevronRight, FlaskConical, Info, Search } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type { AgentRow } from "@/api/gen/types.gen";
import { agentsQuery } from "@/api/queries";
import { Ago, CiStatus, DecisionBadge } from "@/components/decision";
import { PageHeader } from "@/components/layout";
import { SidePanel, useKeys } from "@/components/side-panel";
import { CopyText, EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

const route = getRouteApi("/agents");

export function AgentsPage() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const { view, q, sort, peek } = search;
  const agents = useQuery(agentsQuery({ view, q, sort }));
  const rows = agents.data?.agents ?? [];
  const set = (patch: Partial<typeof search>) => navigate({ search: (s) => ({ ...s, ...patch }), replace: true });

  // Search as you type, kept in the URL a moment after typing stops.
  const [text, setText] = useState(q);
  useEffect(() => {
    const t = setTimeout(() => text !== q && set({ q: text }), 250);
    return () => clearTimeout(t);
  });

  const index = rows.findIndex((r) => r.name === peek);
  const open = (name?: string) => navigate({ search: (s) => ({ ...s, peek: name }) });
  const columns = useMemo<ColumnDef<AgentRow>[]>(() => [
    { id: "name", header: "Agent", cell: ({ row: { original: a } }) => <AgentCell a={a} /> },
    { id: "decision", header: "Can it ship?", cell: ({ row: { original: a } }) => <DecisionCell a={a} /> },
    { id: "next", header: "Next step", cell: ({ row: { original: a } }) => (
      <div className="space-y-0.5"><div>{a.next_step}</div>{a.reason && <div className="text-xs text-muted-foreground">{a.reason}</div>}</div>
    ) },
    { id: "ci", header: "CI gate", cell: ({ row: { original: a } }) => <CiStatus ci={a.ci} detail={false} /> },
  ], []);
  // With the side panel open, the list keeps only what you need to pick a row (the panel has the rest).
  // J/K work from the list too: J opens the first agent; the panel takes over from there.
  useKeys({ j: () => rows[0] && open(rows[0].name) }, !peek);
  const table = useReactTable({
    data: rows, columns, getCoreRowModel: getCoreRowModel(), manualSorting: true,
    state: { columnVisibility: peek ? { next: false, ci: false } : {} },
  });
  const counts = agents.data?.counts;

  return (
    <>
      <PageHeader crumbs={[{ label: "Agents" }]} />
      <div className="flex min-h-0 flex-1">
        <div className="min-w-0 flex-1 space-y-5 p-4 md:p-6">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">Agents</h1>
            <p className="text-muted-foreground">Can each agent ship, and what's the next step? Only a run with the real model can approve a release.</p>
          </div>

          {counts && (
            <dl className="flex flex-wrap gap-x-8 gap-y-3">
              <Stat label="Cleared to release" value={counts.cleared} />
              <Stat label="Blocked (NO-GO)" value={counts.blocked} />
              <Stat label="Not cleared yet" value={counts.not_cleared} />
              <Stat label="CI gate connected" value={`${counts.connected} / ${counts.total}`} />
            </dl>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <Tabs value={view} onValueChange={(v) => set({ view: v as typeof view })}>
              <TabsList>
                <TabsTrigger value="all">All</TabsTrigger>
                <TabsTrigger value="attention">Needs attention</TabsTrigger>
              </TabsList>
            </Tabs>
            <div className="relative min-w-48 flex-1 sm:max-w-xs">
              <Search className="absolute left-2.5 top-2.5 size-4 text-muted-foreground" aria-hidden />
              <Input className="pl-8" placeholder="Search agents" aria-label="Search agents" value={text} onChange={(e) => setText(e.target.value)} />
            </div>
            <label className="ml-auto flex items-center gap-2 text-sm text-muted-foreground">
              Sort by
              <select
                className="h-9 rounded-md border bg-background px-2 text-sm text-foreground"
                value={sort} onChange={(e) => set({ sort: e.target.value as typeof sort })}
              >
                <option value="decision">Most urgent first</option>
                <option value="name">Name</option>
                <option value="evaluated">Last evaluated</option>
              </select>
            </label>
          </div>

          {agents.isPending ? <LoadingRows /> : agents.isError ? <ErrorState error={agents.error} retry={agents.refetch} /> : rows.length === 0 ? (
            <EmptyState icon={<Bot />} title={q || view === "attention" ? "No agents match" : "No agents yet"}>
              {q || view === "attention"
                ? <Button variant="link" onClick={() => { setText(""); set({ q: "", view: "all" }); }}>Show all agents</Button>
                : <>Add an agent with its adapter folder (see <code>docs/adding-an-agent.md</code>), run <code>evalgo run &lt;agent&gt;</code> in the harness, then <code>evalgo ingest</code>.</>}
            </EmptyState>
          ) : (
            <>
              {/* Desktop: a table. Phone: one card per agent. */}
              <div className="hidden rounded-lg border md:block">
                <Table>
                  <TableHeader>
                    {table.getHeaderGroups().map((g) => (
                      <TableRow key={g.id}>
                        {g.headers.map((h) => (
                          <TableHead key={h.id}>
                            {h.id === "name" || h.id === "decision" ? (
                              <button className="inline-flex items-center gap-1 hover:text-foreground" onClick={() => set({ sort: h.id === "name" ? "name" : "decision" })}>
                                {flexRender(h.column.columnDef.header, h.getContext())}
                                {((h.id === "name" && sort === "name") || (h.id === "decision" && sort === "decision")) && <ArrowDown className="size-3" aria-label="sorted" />}
                              </button>
                            ) : flexRender(h.column.columnDef.header, h.getContext())}
                          </TableHead>
                        ))}
                        <TableHead className="w-8"><span className="sr-only">Open</span></TableHead>
                      </TableRow>
                    ))}
                  </TableHeader>
                  <TableBody>
                    {table.getRowModel().rows.map((r) => (
                      <TableRow
                        key={r.id} data-state={r.original.name === peek ? "selected" : undefined}
                        className="group cursor-pointer align-top" onClick={() => open(r.original.name)}
                        tabIndex={0} aria-label={`${r.original.name}: ${r.original.decision.answer}. Open details`}
                        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(r.original.name); } }}
                      >
                        {r.getVisibleCells().map((c) => (
                          <TableCell key={c.id} className="whitespace-normal py-3">{flexRender(c.column.columnDef.cell, c.getContext())}</TableCell>
                        ))}
                        <TableCell className="w-8 py-3 text-muted-foreground"><ChevronRight className="size-4 transition-transform group-hover:translate-x-0.5" aria-hidden /></TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
              <details className="group rounded-lg border px-4 py-3 text-sm md:order-last">
                <summary className="cursor-pointer list-none text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
                  <span className="mr-1 inline-block transition-transform group-open:rotate-90">▸</span>How to read this
                </summary>
                <ul className="mt-2 space-y-1.5 text-muted-foreground">
                  <li><b className="text-foreground">Trials:</b> EvalGo tests an agent with scripted conversations; one conversation is a trial. A GO needs enough passing trials for every <b className="text-foreground">critical rule</b> (a rule that blocks a release when broken).</li>
                  <li><b className="text-foreground">Real model or practice run:</b> a practice run uses pre-written model replies. It checks the agent's code, but only a run with the real model can approve a release.</li>
                  <li><b className="text-foreground">Limited coverage:</b> EvalGo can't see everything the agent does, so its decision only covers what it can observe. The agent's Plan tab lists what's missing.</li>
                  <li><b className="text-foreground">CI gate:</b> the check in the team's release pipeline that blocks a release without a GO. "Not connected" means a release can still ship without one.</li>
                </ul>
              </details>
              <ul className="space-y-3 md:hidden">
                {rows.map((a) => (
                  <li key={a.name}>
                    <button className={cn("w-full rounded-lg border p-4 text-left", a.name === peek && "bg-muted")} onClick={() => open(a.name)}>
                      <AgentCell a={a} />
                      <div className="mt-3"><DecisionCell a={a} /></div>
                      <div className="mt-2 text-sm">{a.next_step}</div>
                      <div className="mt-2 text-sm"><span className="text-muted-foreground">CI gate: </span><CiStatus ci={a.ci} detail={false} /></div>
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>

        {peek && rows[index] && (
          <SidePanel
            title={rows[index].name} description={rows[index].title} open onClose={() => open(undefined)}
            onPrev={index > 0 ? () => open(rows[index - 1].name) : undefined}
            onNext={index < rows.length - 1 ? () => open(rows[index + 1].name) : undefined}
            fullPage={{ to: "/agents/$name", params: { name: rows[index].name } }}
          >
            <AgentPeek a={rows[index]} />
          </SidePanel>
        )}
      </div>
    </>
  );
}

function Stat({ label, value }: { label: string; value: number | string }) {
  return (
    <div>
      <dt className="text-sm text-muted-foreground">{label}</dt>
      <dd className="text-2xl font-semibold tabular-nums">{value}</dd>
    </div>
  );
}

function AgentCell({ a }: { a: AgentRow }) {
  return (
    <div className="space-y-0.5">
      <div className="font-semibold">{a.name}</div>
      <div className="text-sm text-muted-foreground">{a.title}</div>
      {a.limited_coverage && (
        <div className="flex items-center gap-1 text-xs text-muted-foreground"><Info className="size-3.5" aria-hidden /> Limited coverage</div>
      )}
    </div>
  );
}

function DecisionCell({ a }: { a: AgentRow }) {
  return (
    <div className="space-y-1">
      <DecisionBadge decision={a.decision} />
      <div className="text-sm font-medium">{a.decision.answer}</div>
      <div className="text-xs text-muted-foreground">
        {a.evaluated_at ? <>Real model · <Ago at={a.evaluated_at} /></> : "No real-model run yet"}
      </div>
      {a.practice && (
        <div className="text-xs text-muted-foreground">
          <FlaskConical className="mr-1 inline size-3.5 align-[-2px]" aria-hidden />Practice run (can't approve a release): {a.practice.decision.label} · <Ago at={a.practice.at} />
        </div>
      )}
    </div>
  );
}

/** The side panel: everything needed to decide what to do about one agent. */
function AgentPeek({ a }: { a: AgentRow }) {
  return (
    <div className="space-y-6">
      <section className="space-y-2">
        <DecisionBadge decision={a.decision} size="lg" />
        <p className="text-lg font-semibold">{a.decision.answer}</p>
        <p className="text-sm text-muted-foreground">{a.title}</p>
      </section>
      <section className="space-y-2">
        <h3 className="text-sm font-semibold">Next step</h3>
        <p>{a.next_step}</p>
        {a.reason && <p className="text-sm text-muted-foreground">Why: {a.reason}</p>}
        {a.next_trial && a.release_id && (
          <Button variant="outline" asChild>
            <Link to="/agents/$name" params={{ name: a.name }} search={{ tab: "runs", release: a.release_id, trial: a.next_trial }}>
              Open trial {a.next_trial}, where it stopped
            </Link>
          </Button>
        )}
        <div className="flex flex-wrap gap-2">
          <Button asChild><Link to="/agents/$name" params={{ name: a.name }} search={{ tab: "runs", run: true }}>Run evaluation</Link></Button>
        </div>
        <details className="text-sm text-muted-foreground"><summary className="cursor-pointer">Or run it from the harness terminal</summary><div className="mt-2"><CopyText text={a.command} /></div></details>
      </section>
      <section className="space-y-2">
        <h3 className="text-sm font-semibold">CI gate</h3>
        <CiStatus ci={a.ci} />
      </section>
      {a.limited_coverage && (
        <section className="space-y-1">
          <h3 className="text-sm font-semibold">Limited coverage</h3>
          <p className="text-sm text-muted-foreground">EvalGo can't see everything this agent does, so its decisions only cover what it can observe. The agent's Plan tab lists what's missing and how to fix it.</p>
        </section>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" asChild><Link to="/agents/$name" params={{ name: a.name }}>Open agent</Link></Button>
        {a.release_id && (
          <Button variant="outline" asChild><Link to="/releases/$releaseId" params={{ releaseId: a.release_id }}>Open the latest release</Link></Button>
        )}
      </div>
    </div>
  );
}
