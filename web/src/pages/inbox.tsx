// Inbox: a review queue, not a page of cards (UX §12; evalgo-app-ui: review queue).
// Persona: domain owner. Job: decide the rules and results waiting for a person.
// One item at a time beside the list; J/K move, A approves, R rejects; each decision
// asks first because it can't be undone in the app, then the next item opens.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { CircleCheck, Inbox as InboxIcon, Info, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { InboxItem } from "@/api/gen/types.gen";
import { errorText, inboxQuery, sessionQuery, useDecide } from "@/api/queries";
import { Ago, DecisionBadge } from "@/components/decision";
import { PageHeader } from "@/components/layout";
import { SidePanel, useKeys, useWide } from "@/components/side-panel";
import { EmptyState, ErrorState, LoadingRows, TechnicalView } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Kbd } from "@/components/ui/kbd";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

const route = getRouteApi("/inbox");
type Verdict = "approved" | "rejected";

export function InboxPage() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const inbox = useQuery(inboxQuery);
  const decide = useDecide();
  const wide = useWide();
  const operator = useQuery(sessionQuery).data?.operator;
  // The question stays set while the dialog fades out, so its text never goes blank.
  const [asking, setAskingState] = useState<{ item: InboxItem; decision: Verdict } | null>(null);
  const [askOpen, setAskOpen] = useState(false);
  const setAsking = (a: { item: InboxItem; decision: Verdict } | null) => { if (a) setAskingState(a); setAskOpen(!!a); };
  const set = (patch: Partial<typeof search>) => navigate({ search: (s) => ({ ...s, ...patch }), replace: true });

  const all = search.show === "open" ? inbox.data?.open ?? [] : inbox.data?.decided ?? [];
  const agents = [...new Set((inbox.data?.open ?? []).map((i) => i.agent))].sort();
  const items = search.agent ? all.filter((i) => i.agent === search.agent) : all;
  const index = Math.max(0, items.findIndex((i) => i.id === search.item));
  const current = items[index];
  const go = (i: number) => items[i] && set({ item: items[i].id });

  useKeys({
    j: () => go(index + 1), k: () => go(index - 1),
    a: () => current && search.show === "open" && setAsking({ item: current, decision: "approved" }),
    r: () => current && search.show === "open" && setAsking({ item: current, decision: "rejected" }),
  }, !askOpen);

  const confirm = () => {
    if (!asking) return;
    const { item, decision } = asking;
    const next = items[index + 1] ?? items[index - 1];
    decide.mutate({ id: item.id, decision }, {
      onSuccess: (res) => {
        toast.success(`${decision === "approved" ? "Approved" : "Rejected"}. ${res.open_count} left in the Inbox.`);
        set({ item: next?.id });
      },
      onError: (e) => toast.error(`Not saved: ${errorText(e)}`),
    });
    setAsking(null);
  };

  const detail = current && (
    <ItemDetail item={current} usedPackage={inbox.data?.packages_in_use[current.agent]} position={`${index + 1} of ${items.length}`}
                onDecide={search.show === "open" ? (decision) => setAsking({ item: current, decision }) : undefined} />
  );

  return (
    <>
      <PageHeader crumbs={[{ label: "Inbox" }]} />
      <div className="space-y-4 p-4 md:p-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Inbox</h1>
          <p className="text-muted-foreground">Things only a person can decide: rules the AI drafted from an agent's documents, and answers a judge was unsure about.</p>
        </div>
        <details className="group rounded-lg border px-4 py-3 text-sm">
          <summary className="flex cursor-pointer list-none items-center gap-2 [&::-webkit-details-marker]:hidden"><Info className="size-4" aria-hidden /> Who decides, and what a decision does</summary>
          <div className="mt-2 space-y-2 text-muted-foreground">
            <p><b className="text-foreground">Who decides:</b> the person who owns the agent's business rules, for example the support or IT process owner.</p>
            <p><b className="text-foreground">Approving a rule</b> keeps it in that agent's draft package. Once every drafted rule is decided, the package becomes approved if at least one critical rule was approved. Releases keep using the agent's current package until the agent is switched to the new one.</p>
            <p><b className="text-foreground">Decisions can't be undone in the app yet,</b> so each one asks you to confirm.</p>
          </div>
        </details>

        <div className="flex flex-wrap items-center gap-2">
          <Tabs value={search.show} onValueChange={(v) => set({ show: v as typeof search.show, item: undefined })}>
            <TabsList>
              <TabsTrigger value="open">Waiting{inbox.data ? ` (${inbox.data.open.length})` : ""}</TabsTrigger>
              <TabsTrigger value="decided">Recently decided</TabsTrigger>
            </TabsList>
          </Tabs>
          <div className="flex flex-wrap gap-1">
            <Button size="sm" variant={!search.agent ? "secondary" : "ghost"} onClick={() => set({ agent: undefined, item: undefined })}>All agents</Button>
            {agents.map((a) => <Button key={a} size="sm" variant={search.agent === a ? "secondary" : "ghost"} onClick={() => set({ agent: a, item: undefined })}>{a}</Button>)}
          </div>
          {search.show === "open" && wide && <p className="ml-auto text-xs text-muted-foreground"><Kbd>J</Kbd> <Kbd>K</Kbd> move · <Kbd>A</Kbd> approve · <Kbd>R</Kbd> reject</p>}
        </div>

        {inbox.isPending ? <LoadingRows /> : inbox.isError ? <ErrorState error={inbox.error} retry={inbox.refetch} /> : items.length === 0 ? (
          <EmptyState icon={search.show === "open" ? <CircleCheck /> : <InboxIcon />} title={search.show === "open" ? "Nothing waiting for you" : "Nothing decided yet"}>
            New drafted rules and uncertain results show up here.
          </EmptyState>
        ) : (
          <div className="grid gap-4 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
            <ul className="max-h-[70dvh] divide-y overflow-y-auto rounded-lg border" aria-label="Queue">
              {items.map((it, i) => (
                <li key={it.id}>
                  <button className={cn("w-full space-y-1 px-4 py-3 text-left hover:bg-muted/50", i === index && "bg-muted")}
                          aria-current={i === index} onClick={() => set({ item: it.id })}>
                    <div className="flex items-center gap-2 text-xs text-muted-foreground">
                      {it.kind === "review" ? <Badge variant="outline" className="border-review text-review">review</Badge>
                        : <Badge variant={it.severity === "critical" ? "default" : "outline"}>{it.severity}</Badge>}
                      <span>{it.agent}</span>
                      {it.outdated && <Badge variant="outline">outdated</Badge>}
                      {it.status !== "open" && <span className="ml-auto">{it.status}</span>}
                    </div>
                    <p className="line-clamp-2 text-sm">{it.question}</p>
                  </button>
                </li>
              ))}
            </ul>
            {wide ? <div className="rounded-lg border p-5">{detail}</div> : (
              <SidePanel title={current?.agent ?? "Item"} open={search.item != null} onClose={() => set({ item: undefined })}
                         onPrev={index > 0 ? () => go(index - 1) : undefined} onNext={index < items.length - 1 ? () => go(index + 1) : undefined}>
                {detail}
              </SidePanel>
            )}
          </div>
        )}
      </div>

      <Dialog open={askOpen} onOpenChange={(o) => !o && setAsking(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{asking?.item.kind === "review"
              ? (asking.decision === "approved" ? "Record that the answers look right?" : "Record that the answers are wrong?")
              : `${asking?.decision === "approved" ? "Approve" : "Reject"} this rule for ${asking?.item.agent}?`}</DialogTitle>
            <DialogDescription>
              {asking?.item.question.replace(/[.\s]+$/, "")}. This can't be undone in the app.
              {operator && <span className="mt-2 block">Recorded as: {operator}.</span>}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setAsking(null)}>Cancel</Button>
            <Button onClick={confirm} disabled={decide.isPending}>
              {asking?.item.kind === "review" ? (asking.decision === "approved" ? "The answers look right" : "The answers are wrong")
                : asking?.decision === "approved" ? "Approve rule" : "Reject rule"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function ItemDetail({ item, usedPackage, position, onDecide }: {
  item: InboxItem; usedPackage?: string; position: string; onDecide?: (d: Verdict) => void;
}) {
  return (
    <article className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        <span>{position}</span><span>·</span><span>{item.agent}</span><span>·</span><Ago at={item.at} />
      </div>
      {item.kind === "review" ? (
        <>
          <h2 className="text-xl font-semibold">Review the answers a judge was unsure about</h2>
          {item.outdated && item.newer_decision && (
            <p className="flex flex-wrap items-center gap-2 rounded-md border border-wait px-3 py-2 text-sm">
              <TriangleAlert className="size-4 text-wait" aria-hidden />
              <span><b>Outdated:</b> a newer real-model run has been decided since</span> <DecisionBadge decision={item.newer_decision} />
              <span className="text-muted-foreground">You can still record your view on this older run.</span>
            </p>
          )}
          <p>An AI judge couldn't decide whether these answers were supported by the sources the agent used. Open a conversation to read the answer and its sources.</p>
          <ul className="space-y-2">
            {item.answers.map((a, n) => (
              <li key={n} className="space-y-1.5 rounded-md border p-3">
                <p className="font-medium">{a.statement}</p>
                <p className="text-sm text-muted-foreground">Judge unsure in {a.count} conversation{a.count === 1 ? "" : "s"}{a.why ? ` · ${a.why}` : ""}</p>
                <div className="flex flex-wrap gap-1.5">
                  {a.trials.slice(0, 8).map((t) => item.release_id && (
                    <Button key={t} size="sm" variant="outline" asChild>
                      <Link to="/releases/$releaseId" params={{ releaseId: item.release_id }} search={{ trial: t }}>Read {t}</Link>
                    </Button>
                  ))}
                  {a.trials.length > 8 && <span className="text-sm text-muted-foreground">and {a.trials.length - 8} more</span>}
                </div>
              </li>
            ))}
          </ul>
          {item.release_id && <Button variant="ghost" size="sm" asChild><Link to="/releases/$releaseId" params={{ releaseId: item.release_id }}>Open the whole release</Link></Button>}
          <p className="text-sm text-muted-foreground"><b className="text-foreground">What happens:</b> your answer is recorded next to that release. It doesn't change the signed decision; to get a GO, fix the cause and re-run.</p>
          {onDecide && (
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => onDecide("approved")}>The answers look right</Button>
              <Button variant="outline" onClick={() => onDecide("rejected")}>The answers are wrong</Button>
            </div>
          )}
        </>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={item.severity === "critical" ? "default" : "outline"}>{item.severity}</Badge>
            <span className="text-sm text-muted-foreground">Drafted by AI from the agent's documents</span>
          </div>
          <h2 className="text-xl font-semibold">{item.question}</h2>
          {item.source && <blockquote className="border-l-2 pl-3 text-sm text-muted-foreground">{item.source}</blockquote>}
          {item.why && <p className="text-sm">{item.why}</p>}
          {item.checkable === true && <p className="flex items-center gap-1.5 text-sm"><CircleCheck className="size-4 text-go" aria-hidden /><span><b className="text-go">EvalGo can check this rule</b> with the checks it has today.</span></p>}
          {item.checkable === false && <p className="flex items-center gap-1.5 text-sm"><TriangleAlert className="size-4 text-wait" aria-hidden /><span><b className="text-wait">EvalGo can't check this rule yet.</b> Engineers would need to add a check before it can affect a release.</span></p>}
          {usedPackage && <p className="text-sm text-muted-foreground">Releases for {item.agent} use {usedPackage} until the agent is switched to the new package.</p>}
          {onDecide ? (
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => onDecide("approved")}>Approve rule</Button>
              <Button variant="outline" onClick={() => onDecide("rejected")}>Reject rule</Button>
            </div>
          ) : <p className="text-sm text-muted-foreground">{item.status === "approved" ? "Approved" : "Rejected"} by {item.decided_by}.</p>}
          {item.rule && <TechnicalView label="Technical view: the rule as EvalGo checks it" data={item.rule} />}
        </>
      )}
    </article>
  );
}
