// Each person's home (UX pick 1A). Persona: whoever "View as" says. Job: see at a glance
// what they came for (PRODUCT_LENS "The people"), then act in one click.
// Numbers filter the table (Braintrust); "Needs you" is the work they owe (Linear's My
// issues); a row opens its peek beside the list (Langfuse). Everything comes from /api/home.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link, useNavigate } from "@tanstack/react-router";
import { ArrowRight, CircleCheck, Plus, Search, ShieldCheck, X } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import type { Card as CardT, HomeAgent, WorkItem } from "@/api/gen/types.gen";
import { homeQuery } from "@/api/ux";
import { AgentPeek } from "@/components/agent-peek";
import { Ago, DecisionBadge, PracticeBadge } from "@/components/decision";
import { PageHeader } from "@/components/layout";
import { SidePanel } from "@/components/side-panel";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { setPersona, usePersona, type Persona } from "@/lib/persona";
import { OrgProduction } from "@/pages/production/org-production";
import { cn } from "@/lib/utils";

const route = getRouteApi("/agents");

const TITLE: Record<Persona, string> = {
  engineer: "Your agents", pm: "Rules and conversations", eval: "Judges and golden sets", release: "Release decisions",
  head_product: "Product bar", head_eng: "All agents", ciso: "Risk and proof",
};

const TONE_TEXT: Record<string, string> = { go: "text-go", nogo: "text-nogo", wait: "text-wait", review: "text-review", none: "" };
const TONE_DOT: Record<string, string> = { go: "bg-go", nogo: "bg-nogo", wait: "bg-wait", review: "bg-review", none: "bg-muted-foreground/40" };

export function HomePage() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const persona = usePersona();
  useEffect(() => { if (search.as && search.as !== persona) setPersona(search.as); }, [search.as]);  // eslint-disable-line react-hooks/exhaustive-deps
  const who = search.as ?? persona;
  const org = who === "head_eng" || who === "ciso";   // the full team overview (W6) is one click away at /team
  const home = useQuery(homeQuery(who, search.filter, search.q));
  const set = (patch: Partial<typeof search>) => navigate({ search: (s) => ({ ...s, ...patch }), replace: true });
  const rows = home.data?.agents ?? [];
  const i = rows.findIndex((a) => a.name === search.peek);
  const empty = home.data?.total === 0;   // first open: the empty state holds the one action

  return (
    <>
      <PageHeader
        crumbs={[{ label: "Agents" }]}
        actions={<>
          {/* risk and org (Step 2f R1): an org-wide requirement starts here */}
          {(who === "ciso" || who === "head_eng") && <Button size="sm" asChild><Link to="/library" search={{ new: true }}><Plus /> New standard</Link></Button>}
          {!empty && <Button size="sm" variant={who === "engineer" ? "default" : "outline"} asChild><Link to="/agents/new"><Plus /> Add agent</Link></Button>}
        </>}
      />
      <div className="flex min-h-0 flex-1">
        <div className="min-w-0 flex-1 space-y-6 p-4 md:p-6">
          <h1 className="text-2xl font-semibold tracking-tight">{TITLE[who]}</h1>
          {home.isPending ? <HomeSkeleton /> : home.isError ? <ErrorState error={home.error} retry={home.refetch} /> : empty ? (
            <FirstOpen />
          ) : (
            <>
              <Cards cards={home.data.cards} active={search.filter} onPick={(f) => set({ filter: f === search.filter ? undefined : f, peek: undefined })} />
              <Work items={home.data.work} />
              {org && <OrgProduction />}
              <section className="space-y-3" aria-labelledby="agents-title">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 id="agents-title" className="font-semibold">Agents <span className="font-normal text-muted-foreground">{rows.length}{home.data.filter ? ` of ${home.data.total}` : ""}</span></h2>
                  {org && <Button size="sm" variant="ghost" className="h-7" asChild><Link to={"/team" as string}>By team <ArrowRight /></Link></Button>}
                  {/* risk and org (Step 2f R5): who may do what, and what happened, one click from the home */}
                  {org && <Button size="sm" variant="ghost" className="h-7" asChild>
                    <Link to="/settings" search={{ section: who === "ciso" ? "activity" : "people" }}>{who === "ciso" ? "Activity log" : "Access"} <ArrowRight /></Link>
                  </Button>}
                  {home.data.filter && (
                    <Button size="sm" variant="secondary" className="h-7" onClick={() => set({ filter: undefined })}>
                      {home.data.cards.find((c) => c.key === home.data.filter)?.label} <X aria-label="Clear filter" />
                    </Button>
                  )}
                  <div className="relative ml-auto w-full sm:w-56">
                    <Search className="absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
                    <Input value={search.q} onChange={(e) => set({ q: e.target.value })} placeholder="Filter agents" aria-label="Filter agents" className="h-8 pl-8" />
                  </div>
                </div>
                {rows.length === 0 ? (
                  <EmptyState icon={<CircleCheck />} title="None here">
                    <Button variant="outline" size="sm" className="mt-2" onClick={() => set({ filter: undefined, q: "" })}>Show all agents</Button>
                  </EmptyState>
                ) : <AgentsTable rows={rows} columns={home.data.columns} selected={search.peek} onOpen={(peek) => set({ peek })} />}
              </section>
            </>
          )}
        </div>
        {search.peek && (
          <SidePanel
            title={search.peek} open onClose={() => set({ peek: undefined })}
            onPrev={i > 0 ? () => set({ peek: rows[i - 1].name }) : undefined}
            onNext={i >= 0 && i < rows.length - 1 ? () => set({ peek: rows[i + 1].name }) : undefined}
            fullPage={{ to: "/agents/$name", params: { name: search.peek } }}
          >
            <AgentPeek name={search.peek} />
          </SidePanel>
        )}
      </div>
    </>
  );
}

/** No agents yet (first open): what EvalGo is for, in one line, and the one action that fills it. */
export function FirstOpen() {
  return (
    <EmptyState icon={<ShieldCheck />} title="No agents yet">
      <p>Connect an AI agent. EvalGo tests it in a sandbox and decides whether it can ship.</p>
      <Button asChild className="mt-4"><Link to="/agents/new"><Plus /> Add agent</Link></Button>
    </EmptyState>
  );
}

function HomeSkeleton() {
  return (
    <div className="space-y-6" aria-busy="true" aria-label="Loading">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-20" />)}</div>
      <LoadingRows rows={3} />
    </div>
  );
}

/** Four numbers; a click filters the table below (and again clears it). */
function Cards({ cards, active, onPick }: { cards: CardT[]; active?: string; onPick: (key: string) => void }) {
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {cards.map((c, n) => {
        const filterable = c.key !== "spend";
        const body = (
          <>
            <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              <span className={cn("size-1.5 rounded-full", TONE_DOT[c.tone])} aria-hidden />{c.label}
            </div>
            <div className={cn("mt-1 text-2xl font-semibold tabular-nums", c.value !== "0" && TONE_TEXT[c.tone])}>{c.value}</div>
          </>
        );
        const cls = cn("rounded-lg border p-3 text-left transition-colors", filterable && "hover:bg-muted/50",
                       active === c.key && "border-foreground/40 bg-muted/60");
        const el = filterable
          ? <button key={n} type="button" className={cls} aria-pressed={active === c.key} onClick={() => onPick(c.key)}>{body}</button>
          : <div key={n} className={cls}>{body}</div>;
        return c.hint ? (
          <Tooltip key={n}><TooltipTrigger asChild>{el}</TooltipTrigger><TooltipContent>{c.hint}</TooltipContent></Tooltip>
        ) : el;
      })}
    </div>
  );
}

/** What this person owes, worst first. */
const WORK_SHOWN = 8;

function Work({ items }: { items: WorkItem[] }) {
  const [all, setAll] = useState(false);
  if (!items.length) return null;
  const shown = all ? items : items.slice(0, WORK_SHOWN);
  return (
    <section className="space-y-2" aria-labelledby="work-title">
      <h2 id="work-title" className="font-semibold">Needs you <span className="font-normal text-muted-foreground">{items.length}</span></h2>
      <ul className="divide-y rounded-lg border">
        {shown.map((w, i) => (
          <li key={i} className="flex items-center gap-3 px-3 py-2">
            <span className={cn("size-2 shrink-0 rounded-full", TONE_DOT[w.tone])} aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="line-clamp-2 text-sm">{w.agent && <><span className="font-medium">{w.agent}</span> <span className="text-muted-foreground">·</span> </>}{w.title}</p>
              {w.detail && <p className="line-clamp-1 text-xs text-muted-foreground">{w.detail}</p>}
            </div>
            <WorkLink item={w} />
          </li>
        ))}
      </ul>
      {items.length > shown.length && (   // the count is the whole list; never more than the rows without saying so
        <Button variant="ghost" size="sm" className="h-7" onClick={() => setAll(true)}>Show {items.length - shown.length} more</Button>
      )}
    </section>
  );
}

function WorkLink({ item }: { item: WorkItem }) {
  const a = item.action;
  const label = <>{a.label} <ArrowRight /></>;
  const cls = "h-8 shrink-0";
  if (a.to === "inbox") return <Button size="sm" variant="outline" className={cls} asChild><Link to="/inbox" search={{ agent: item.agent }}>{label}</Link></Button>;
  if (a.to === "library") return <Button size="sm" variant="outline" className={cls} asChild><Link to="/library" search={{ agent: item.agent || undefined, ...(a.tab ? { tab: a.tab as never } : {}) }}>{label}</Link></Button>;
  if (a.to === "setup") {
    return <Button size="sm" variant="outline" className={cls} asChild>
      <Link to="/agents/$name/setup" params={{ name: item.agent }} search={{ step: (a.step ?? undefined) as never }}>{label}</Link>
    </Button>;
  }
  return <Button size="sm" variant="outline" className={cls} asChild>
    <Link to="/agents/$name" params={{ name: item.agent }}
          search={{ tab: (a.tab ?? "overview") as never, release: a.release ?? undefined, ...(a.finding ? { lview: "findings", finding: a.finding } : {}), ...(a.check ? { check: a.check } : {}) }}>{label}</Link>
  </Button>;
}

const HEAD: Record<string, string> = {
  name: "Agent", decision: "Decision", next: "Next step", setup: "Setup", coverage: "Coverage", ci: "Gate",
  rules: "Rules", golden: "Golden set", brief: "Brief", judges: "Judges", evidence: "Evidence", evaluated: "Last run",
  standards: "Required standards",
};

function Cell({ a, col, setupNext = false, card = false }: { a: HomeAgent; col: string; setupNext?: boolean; card?: boolean }): ReactNode {
  switch (col) {
    case "name": return <><div className="font-medium">{a.name}</div><div className="max-w-56 truncate text-xs text-muted-foreground">{a.title}</div></>;
    case "decision": return <span className="inline-flex shrink-0 flex-wrap items-center gap-1"><DecisionBadge decision={a.decision} />{!a.release_id && a.practice && <PracticeBadge />}</span>;
    case "next": return <span className="line-clamp-2 text-sm">{setupNext && a.engineer_label ? `Setup: ${a.engineer_label}` : a.next_step}</span>;
    case "setup": return a.setup_current === "done" ? <span className="text-sm text-go">Done</span> : (
      <div className="flex items-center gap-2" title={a.setup_label ?? undefined}>
        <div className="h-1.5 w-14 overflow-hidden rounded-full bg-muted"><div className="h-full bg-foreground/60" style={{ width: `${(a.setup_done / a.setup_total) * 100}%` }} /></div>
        <span className="text-xs tabular-nums text-muted-foreground">{a.setup_done}/{a.setup_total}</span>
      </div>
    );
    case "coverage": return a.coverage_total == null ? <span className="text-sm text-muted-foreground">Not checked</span>
      : <span className={cn("text-sm", a.limited_coverage ? "text-wait" : "text-go")}>{a.limited_coverage ? "Limited" : "Full"} <span className="tabular-nums text-muted-foreground">{a.coverage_met}/{a.coverage_total}</span></span>;
    case "ci": return <span className={cn("text-sm font-medium", { go: "text-go", nogo: "text-nogo", wait: "text-wait" }[a.ci.tone])}>{a.ci.status}</span>;
    case "rules": return <span className="text-sm tabular-nums">{a.rules_must} blocking · {a.rules_reported} reported{(a.open_rules ?? 0) > 0 && <span className="ml-1.5 rounded bg-review-bg px-1 text-xs text-review">{a.open_rules} to review</span>}</span>;
    case "golden": return <span className="text-sm tabular-nums">{a.golden}{a.open_scenarios > 0 && <span className="ml-1.5 rounded bg-review-bg px-1 text-xs text-review">{a.open_scenarios} to review</span>}</span>;
    case "brief": return <span className={cn("text-sm", { confirmed: "text-go", to_confirm: "text-wait", outdated: "text-wait", none: "text-muted-foreground" }[a.brief])}>
      {{ confirmed: "Confirmed", to_confirm: "To confirm", outdated: "Changed", none: "—" }[a.brief]}</span>;
    case "judges": return <span className="text-sm tabular-nums">{a.judges ? <>{a.judges} <span className="text-muted-foreground">· {a.judges_calibrated} tested</span></> : "—"}</span>;
    case "evidence": return a.signed == null ? <span className="text-sm text-muted-foreground">No real-model run</span> : (
      <span className={cn("text-sm", a.signed ? "" : "text-nogo")}>{a.signed ? "Signed" : "Signature not verified"}
        {a.expires_at && a.decision.code === "GO" && <span className="text-xs text-muted-foreground"> · expires <Ago at={a.expires_at} /></span>}
        {a.release_id && !card && <a href={`/releases/${encodeURIComponent(a.release_id)}/evidence.zip`} download onClick={(e) => e.stopPropagation()}
                            className="ml-2 text-xs underline underline-offset-4">Evidence pack</a>}</span>
    );
    case "evaluated": return <span className="text-sm text-muted-foreground">{a.evaluated_at ? <Ago at={a.evaluated_at} /> : "Never"}</span>;
    case "standards": return a.required_missing == null   // risk and org R2: unknown is never "all adopted"
      ? <span className="text-sm text-muted-foreground" title="EvalGo couldn't read this agent's plan">Not checked</span>
      : a.required_missing ? <span className="text-sm text-wait">{a.required_missing} to adopt</span> : <span className="text-sm text-go">All adopted</span>;
    default: return null;
  }
}

function AgentsTable({ rows, columns, selected, onOpen }: { rows: HomeAgent[]; columns: string[]; selected?: string; onOpen: (n: string) => void }) {
  const navigate = useNavigate();
  const setupNext = columns.includes("setup") && columns.includes("next");   // the engineer's view
  return (
    <>
      <div className="hidden rounded-lg border md:block">
        <Table>
          <TableHeader><TableRow>{columns.map((c) => <TableHead key={c}>{HEAD[c]}</TableHead>)}</TableRow></TableHeader>
          <TableBody>
            {rows.map((a) => (
              <TableRow
                key={a.name} tabIndex={0} data-state={a.name === selected ? "selected" : undefined}
                className="cursor-pointer" aria-label={`${a.name}: ${a.decision.label}`}
                onClick={() => onOpen(a.name)}
                onKeyDown={(e) => { if (e.key === "Enter") onOpen(a.name); if (e.key === "o") navigate({ to: "/agents/$name", params: { name: a.name } }); }}
              >
                {columns.map((c) => <TableCell key={c} className="whitespace-normal align-top">{Cell({ a, col: c, setupNext })}</TableCell>)}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <ul className="space-y-2 md:hidden">
        {rows.map((a) => (
          <li key={a.name}>
            <button type="button" onClick={() => onOpen(a.name)} className={cn("w-full space-y-2 rounded-lg border p-3 text-left", a.name === selected && "bg-muted/60")}>
              <div className="flex items-start justify-between gap-2"><div className="min-w-0">{Cell({ a, col: "name" })}</div>{Cell({ a, col: "decision" })}</div>
              {columns.filter((c) => c !== "name" && c !== "decision").map((c) => (
                <div key={c} className="flex items-baseline justify-between gap-3 text-sm"><span className="shrink-0 text-xs text-muted-foreground">{HEAD[c]}</span><span className="min-w-0 text-right">{Cell({ a, col: c, setupNext, card: true })}</span></div>
              ))}
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}
