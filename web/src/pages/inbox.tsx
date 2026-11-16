// Inbox: the shared work queue for decisions people owe (UX §12, §16.5; evalgo-app-ui: review queue).
// Persona: whoever owes a decision. Job: decide it with the evidence, or hand it to the right person,
// by its due date, and never on an outdated version. The server decides who may decide what.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link, useNavigate } from "@tanstack/react-router";
import { CircleCheck, Clock, ExternalLink, Inbox as InboxIcon, Library as LibraryIcon, Lock, MessageSquare, TriangleAlert, Users } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { CollabItem } from "@/api/gen/types.gen";
import { usePlainWordsCheck } from "@/api/checks";
import { errorText } from "@/api/queries";
import {
  collabInboxQuery, meQuery, threadQuery, useAssign, useComment, useDelegateItem, useDue, useInboxDecision,
} from "@/api/org";
import { Ago, DecisionBadge, fullTime } from "@/components/decision";
import { PageHeader } from "@/components/layout";
import { SidePanel, useKeys, useWide } from "@/components/side-panel";
import { EmptyState, LoadingRows, TechnicalView } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Kbd } from "@/components/ui/kbd";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { LoadError } from "@/pages/org/bits";
import { cn } from "@/lib/utils";

const route = getRouteApi("/inbox");
type Verdict = "approved" | "rejected";
type Person = { name: string; display: string };

const KIND: Record<string, string> = {
  confirm_rule: "rule", confirm_scenario: "test conversation", review_release: "review", library_exception: "exception",
  library_publish: "publish", judge_label: "judge label", finding: "finding", regression_case: "regression case",
  fix_verify: "fix to verify", containment: "containment",
};
/** The answer's own words ("Approve rule", "Yes, a real problem"), from the item's review card. */
function answerLabel(a: { item: CollabItem; decision: Verdict } | null) {
  return a?.item.card.answers.find((x) => x.decision === a.decision)?.label ?? (a?.decision === "approved" ? "Approve" : "Reject");
}

function due(item: CollabItem) {
  if (!item.due_at) return null;
  const days = Math.round((item.due_at - Date.now() / 1000) / 86400);
  const text = item.overdue ? `overdue ${Math.max(1, -days)} d` : days <= 0 ? "due today" : `due in ${days} d`;
  return <span title={fullTime(item.due_at)} className={cn("whitespace-nowrap", item.overdue && "font-medium text-nogo")}>{text}</span>;
}

function initials(name: string | null | undefined, people: Person[]) {
  const d = people.find((p) => p.name === name)?.display ?? name ?? "?";
  return d.split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
}

export function InboxPage() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const inbox = useQuery(collabInboxQuery);
  const me = useQuery(meQuery).data;
  const decide = useInboxDecision();
  const wide = useWide();
  const [asking, setAskingState] = useState<{ item: CollabItem; decision: Verdict } | null>(null);
  const [askOpen, setAskOpen] = useState(false);
  const [note, setNote] = useState("");
  const setAsking = (a: { item: CollabItem; decision: Verdict } | null) => { if (a) { setAskingState(a); setNote(""); } setAskOpen(!!a); };
  const set = (patch: Partial<typeof search>) => navigate({ search: (s) => ({ ...s, ...patch }), replace: true });

  const open = inbox.data?.open ?? [];
  const all = search.show === "decided" ? inbox.data?.decided ?? [] : search.show === "mine" ? open.filter((i) => i.mine) : open;
  const agents = [...new Set(open.map((i) => i.agent))].sort();
  const items = search.agent ? all.filter((i) => i.agent === search.agent) : all;
  const index = Math.max(0, items.findIndex((i) => i.id === search.item));
  const current = items[index];
  const go = (i: number) => items[i] && set({ item: items[i].id });
  const deciding = search.show !== "decided";

  useKeys({
    j: () => go(index + 1), k: () => go(index - 1),
    a: () => current?.can_decide && deciding && current.card.alternative !== "plain_words" && setAsking({ item: current, decision: "approved" }),
    r: () => current?.can_decide && deciding && setAsking({ item: current, decision: "rejected" }),
  }, !askOpen);

  const confirm = () => {
    if (!asking) return;
    const { item, decision } = asking;
    const next = items[index + 1] ?? items[index - 1];
    decide.mutate({ id: item.id, decision, note }, {
      onSuccess: (res) => {
        toast.success(`${decision === "approved" ? "Approved" : "Rejected"} · ${res.open_count} left`);
        set({ item: next?.id });
      },
      onError: (e) => toast.error(`Not saved: ${errorText(e)}`),
    });
    setAsking(null);
  };

  const people = (inbox.data?.people ?? []) as Person[];
  const detail = current && (
    <ItemDetail key={current.id} item={current} people={people}
                position={`${index + 1} of ${items.length}`}
                onDecide={deciding ? (decision) => setAsking({ item: current, decision }) : undefined} />
  );
  const mine = open.filter((i) => i.mine).length;

  return (
    <>
      <PageHeader crumbs={[{ label: "Inbox" }]} />
      <div className="space-y-4 p-4 md:p-6">
        <h1 className="sr-only">Inbox</h1>
        <div className="flex flex-wrap items-center gap-2">
          <Tabs value={search.show} onValueChange={(v) => set({ show: v as typeof search.show, item: undefined })}>
            <TabsList>
              <TabsTrigger value="open">Waiting{inbox.data ? ` (${open.length})` : ""}</TabsTrigger>
              {me?.mode === "accounts" && <TabsTrigger value="mine">Mine{inbox.data ? ` (${mine})` : ""}</TabsTrigger>}
              <TabsTrigger value="decided">Decided</TabsTrigger>
            </TabsList>
          </Tabs>
          <div className="flex flex-wrap gap-1">
            <Button size="sm" variant={!search.agent ? "secondary" : "ghost"} onClick={() => set({ agent: undefined, item: undefined })}>All agents</Button>
            {agents.map((a) => <Button key={a} size="sm" variant={search.agent === a ? "secondary" : "ghost"} onClick={() => set({ agent: a, item: undefined })}>
              {a === "library" ? <><LibraryIcon /> Library</> : a}</Button>)}
          </div>
          {deciding && wide && <p className="ml-auto text-xs text-muted-foreground"><Kbd>J</Kbd> <Kbd>K</Kbd> move · <Kbd>A</Kbd> approve · <Kbd>R</Kbd> reject</p>}
        </div>

        {inbox.isPending ? <LoadingRows /> : inbox.isError ? <LoadError error={inbox.error} retry={inbox.refetch} denied="Not for your role." /> : items.length === 0 ? (
          <EmptyState icon={search.show === "decided" ? <InboxIcon /> : <CircleCheck />}
                      title={search.show === "decided" ? "Nothing decided yet" : search.show === "mine" ? "Nothing assigned to you" : "Nothing waiting"}>
            Drafted rules, test conversations, uncertain results and requests land here.
          </EmptyState>
        ) : (
          <div className="grid gap-4 lg:grid-cols-[minmax(0,24rem)_minmax(0,1fr)]">
            <ul className="max-h-[75dvh] divide-y overflow-y-auto rounded-lg border" aria-label="Queue">
              {items.map((it, i) => (
                <li key={it.id}>
                  <button className={cn("w-full space-y-1 px-4 py-3 text-left hover:bg-muted/50", i === index && "bg-muted")}
                          aria-current={i === index} onClick={() => set({ item: it.id })}>
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
                      <Badge variant={it.severity === "critical" ? "default" : "outline"}>{KIND[it.item_kind ?? ""] ?? it.kind}</Badge>
                      {it.severity && it.item_kind === "confirm_rule" && <span>{it.severity}</span>}
                      <span>{it.agent === "library" ? "Library" : it.agent}</span>
                      {it.outdated && <Badge variant="outline" className="border-wait text-wait">outdated</Badge>}
                      <span className="ml-auto flex items-center gap-2">
                        {it.comments > 0 && <span className="flex items-center gap-0.5" aria-label={`${it.comments} comments`}><MessageSquare className="size-3" aria-hidden />{it.comments}</span>}
                        {it.status === "open" ? due(it) : <span>{it.status}</span>}
                        {it.owner && <span title={it.owner} className="flex size-5 items-center justify-center rounded-full bg-secondary text-[10px] font-medium text-secondary-foreground">{initials(it.owner, people)}</span>}
                      </span>
                    </div>
                    <p className="line-clamp-2 text-sm">{it.card.subject ?? it.card.ask}</p>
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
            <DialogTitle>{answerLabel(asking)}?</DialogTitle>
            <DialogDescription>
              {(asking?.item.card.subject ?? asking?.item.question ?? "").replace(/[.\s]+$/, "")} · {asking?.item.agent}. Can't be undone.
              {me?.display && <span className="mt-1 block">Recorded as {me.display}.</span>}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <Label htmlFor="decision-note">Why (optional)</Label>
            <Textarea id="decision-note" value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} rows={2} />
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setAsking(null)}>Cancel</Button>
            <Button onClick={confirm} disabled={decide.isPending}>{answerLabel(asking)}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function ItemDetail({ item, people, position, onDecide }: {
  item: CollabItem; people: Person[]; position: string; onDecide?: (d: Verdict) => void;
}) {
  const open = item.status === "open";
  const c = item.card;
  const [yes, no] = c.answers;
  const plainWords = usePlainWordsCheck();
  const go = useNavigate();
  const scenario = item.scenario as { goal?: string; user_turns?: string[]; expected?: string } | null;
  const answers = item.answers as { statement: string; why: string; count: number; trials: string[] }[];
  const newer = item.newer_decision as Parameters<typeof DecisionBadge>[0]["decision"] | null;
  const owner = people.find((p) => p.name === item.owner)?.display ?? item.owner;
  const button = (a: typeof yes, primary: boolean) => (
    <Button key={a.decision} variant={primary ? "default" : "outline"} onClick={() => onDecide?.(a.decision as Verdict)}
            disabled={a.decision === "approved" && item.outdated}>{a.label}</Button>
  );
  return (
    <article className="space-y-5">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
        <span className="font-medium tabular-nums text-foreground">{position}</span><span>·</span>
        {item.agent === "library"
          ? <Link to="/library" className="hover:underline">Library</Link>
          : <Link to="/agents/$name" params={{ name: item.agent }} className="hover:underline">{item.agent}</Link>}
        <Badge variant={item.severity === "critical" ? "default" : "outline"}>{KIND[item.item_kind ?? ""] ?? item.kind}</Badge>
        {item.independent && <Badge variant="outline" className="gap-1"><Users className="size-3" aria-hidden /> second person</Badge>}
        <span className="ml-auto flex flex-wrap items-center gap-x-2">
          {owner && <span aria-label="Owner">{owner.split(" (")[0]}</span>}
          {open && item.due_at ? <><span>·</span>{due(item)}</> : null}
        </span>
      </div>

      <h2 className="text-xl font-semibold">{c.ask}</h2>
      {c.subject && <p className="rounded-md border bg-muted/30 px-4 py-3 text-base">{c.subject}</p>}
      {scenario && (scenario.user_turns ?? []).length > 0 && (
        <ol className="space-y-1.5">
          {(scenario.user_turns ?? []).map((t, n) => (
            <li key={n} className="rounded-md border-l-2 border-l-blue-500 bg-muted/40 px-3 py-2 text-sm"><span className="text-xs text-muted-foreground">User {n + 1}</span><br />{t}</li>
          ))}
        </ol>
      )}
      {item.kind === "review" && (
        <ul className="space-y-2">
          {answers.map((a, n) => (
            <li key={n} className="space-y-1.5 rounded-md border p-3">
              <p className="font-medium">{a.statement}</p>
              <p className="text-sm text-muted-foreground">Judge unsure in {a.count}{a.why ? ` · ${a.why}` : ""}</p>
              <div className="flex flex-wrap gap-1.5">
                {a.trials.slice(0, 8).map((t) => item.release_id && (
                  <Button key={t} size="sm" variant="outline" asChild>
                    <Link to="/releases/$releaseId" params={{ releaseId: item.release_id }} search={{ trial: t }}>{t}</Link>
                  </Button>
                ))}
              </div>
            </li>
          ))}
        </ul>
      )}

      {item.outdated && (
        <p className="flex flex-wrap items-center gap-2 rounded-md border border-wait px-3 py-2 text-sm">
          <TriangleAlert className="size-4 text-wait" aria-hidden /><b>Outdated</b>
          <span className="text-muted-foreground">{item.outdated_why}</span>
          {newer && <DecisionBadge decision={newer} />}
        </p>
      )}

      <dl className="space-y-3 text-sm">
        {c.matters && (
          <div className="grid gap-1 sm:grid-cols-[8rem_1fr]">
            <dt className="text-muted-foreground">Why it matters</dt><dd>{c.matters}</dd>
          </div>
        )}
        {c.evidence.length > 0 && (
          <div className="grid gap-1 sm:grid-cols-[8rem_1fr]">
            <dt className="text-muted-foreground">Evidence</dt>
            <dd><ul className="space-y-1.5">
              {c.evidence.map((e, n) => (
                <li key={n}>
                  {e.href ? <a href={e.href} className="inline-flex items-center gap-1 font-medium underline-offset-4 hover:underline"><ExternalLink className="size-3.5" aria-hidden />{e.label}</a>
                    : <span className="font-medium">{e.label}</span>}
                  {e.text && <blockquote className="mt-0.5 border-l-2 pl-2 text-muted-foreground">{e.text}</blockquote>}
                </li>
              ))}
            </ul></dd>
          </div>
        )}
        {open && (c.recommend || c.alternative || c.recommend_why) && (
          <div className="grid gap-1 sm:grid-cols-[8rem_1fr]">
            <dt className="text-muted-foreground">Recommended</dt>
            <dd>{c.alternative ? <span className="font-medium">Check it in plain words instead</span>
              : c.recommend ? <><span className="font-medium">{(c.recommend === "rejected" ? no : yes).label}</span>
                  {c.recommend_why && <span className="text-muted-foreground"> · {c.recommend_why}</span>}</>
              : <span className="font-medium">{c.recommend_why}</span>}</dd>
          </div>
        )}
      </dl>

      {open && (item.item_kind === "review_release" ? (
        item.release_id && <Button asChild><Link to="/releases/$releaseId" params={{ releaseId: item.release_id }}>Open review</Link></Button>
      ) : item.can_decide && onDecide ? (
        <div className="flex flex-wrap gap-2">
          {c.alternative === "plain_words" ? (
            <>
              <Button disabled={plainWords.isPending} onClick={() => plainWords.mutate(item.id, {
                onSuccess: (r) => toast.success(`Kept as ${r.drafts} draft check${r.drafts === 1 ? "" : "s"} · ${r.open_count} left`, {
                  action: { label: "Open plan", onClick: () => go({ to: "/agents/$name", params: { name: item.agent }, search: { tab: "evaluation" } as never }) } }),
                onError: (e) => toast.error(`Not saved: ${errorText(e)}`),
              })}>Check it in plain words instead</Button>
              {button(no, false)}
            </>
          ) : c.recommend === "rejected" ? <>{button(no, true)}{button(yes, false)}</>
            : <>{button(yes, c.recommend === "approved")}{button(no, false)}</>}
        </div>
      ) : (
        <p className="flex items-center gap-1.5 text-sm text-muted-foreground"><Lock className="size-4" aria-hidden />Needs: {item.needs_label.toLowerCase()}</p>
      ))}
      {!open && <p className="text-sm text-muted-foreground">{item.status} by {item.decided_by}</p>}

      {open && <Ownership item={item} people={people} />}
      <Thread item={item} people={people} />
      {item.rule && <TechnicalView label="The rule as EvalGo checks it" data={item.rule} />}
    </article>
  );
}

function Ownership({ item, people }: { item: CollabItem; people: Person[] }) {
  const assign = useAssign();
  const setDue = useDue();
  const delegate = useDelegateItem();
  const [handing, setHanding] = useState(false);
  const [to, setTo] = useState("");
  const [reason, setReason] = useState("");
  const dueDate = item.due_at ? new Date(item.due_at * 1000).toISOString().slice(0, 10) : "";
  const fail = (e: unknown) => toast.error(`Not saved: ${errorText(e)}`);
  return (
    <div className="flex flex-wrap items-end gap-3 rounded-md bg-muted/40 p-3 text-sm">
      <div className="space-y-1">
        <Label htmlFor={`owner-${item.id}`} className="text-xs text-muted-foreground">Owner</Label>
        <Select value={item.owner ?? ""} onValueChange={(owner) => assign.mutate({ id: item.id, owner }, { onError: fail, onSuccess: () => toast.success("Assigned") })}>
          <SelectTrigger id={`owner-${item.id}`} className="h-8 w-48"><SelectValue placeholder="Unassigned" /></SelectTrigger>
          <SelectContent>{people.map((p) => <SelectItem key={p.name} value={p.name}>{p.display}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      <div className="space-y-1">
        <Label htmlFor={`due-${item.id}`} className="text-xs text-muted-foreground">Due</Label>
        <Input id={`due-${item.id}`} type="date" className="h-8 w-40" value={dueDate}
               onChange={(e) => setDue.mutate({ id: item.id, due_at: e.target.value ? new Date(`${e.target.value}T17:00:00`).getTime() / 1000 : null },
                                               { onError: fail })} />
      </div>
      {item.overdue && <span className="flex items-center gap-1 pb-1.5 text-nogo"><Clock className="size-4" aria-hidden />overdue</span>}
      {people.length > 1 && <Button variant="outline" size="sm" className="ml-auto" onClick={() => setHanding(true)}>Delegate</Button>}
      <Dialog open={handing} onOpenChange={setHanding}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delegate</DialogTitle>
            <DialogDescription>{item.question}</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1">
              <Label htmlFor="delegate-to">To</Label>
              <Select value={to} onValueChange={setTo}>
                <SelectTrigger id="delegate-to"><SelectValue placeholder="Pick a person" /></SelectTrigger>
                <SelectContent>{people.filter((p) => p.name !== item.owner).map((p) => <SelectItem key={p.name} value={p.name}>{p.display}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="delegate-why">Why</Label>
              <Input id="delegate-why" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setHanding(false)}>Cancel</Button>
            <Button disabled={!to || !reason.trim() || delegate.isPending}
                    onClick={() => delegate.mutate({ id: item.id, to, reason }, {
                      onSuccess: () => { toast.success(`Handed to ${people.find((p) => p.name === to)?.display ?? to}`); setHanding(false); },
                      onError: fail,
                    })}>Hand over</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function Thread({ item, people }: { item: CollabItem; people: Person[] }) {
  const thread = useQuery(threadQuery(item.id));
  const me = useQuery(meQuery).data?.name;
  const comment = useComment();
  const [text, setText] = useState("");
  const who = (n: string) => people.find((p) => p.name === n)?.display ?? n;
  return (
    <section className="space-y-3 border-t pt-4" aria-label="History and comments">
      <h3 className="text-sm font-semibold">History</h3>
      {thread.isError ? <LoadError error={thread.error} retry={thread.refetch} denied="Not for your role." /> : (
        <ol className="space-y-2">
          {(thread.data ?? []).map((t) => (
            <li key={t.id} className={cn("text-sm", t.kind !== "comment" && "text-muted-foreground")}>
              <span className="font-medium text-foreground">{who(t.author)}</span>{" "}
              <span className="text-xs text-muted-foreground"><Ago at={t.at} /></span>
              <p className="whitespace-pre-wrap">{t.body.split(/(@[a-z][a-z0-9._-]+)/).map((part, n) =>
                part.startsWith("@") && t.mentions.includes(part.slice(1))
                  ? <span key={n} className="rounded bg-secondary px-1 font-medium">{part}</span> : part)}</p>
            </li>
          ))}
          {thread.data?.length === 0 && <li className="text-sm text-muted-foreground">No comments yet</li>}
        </ol>
      )}
      {item.status === "open" && (
        <form className="space-y-2" onSubmit={(e) => {
          e.preventDefault();
          comment.mutate({ id: item.id, body: text }, {
            onSuccess: () => setText(""), onError: (err) => toast.error(`Not saved: ${errorText(err)}`),
          });
        }}>
          <Label htmlFor={`comment-${item.id}`} className="sr-only">Comment</Label>
          <Textarea id={`comment-${item.id}`} value={text} onChange={(e) => setText(e.target.value)} rows={2} maxLength={4000}
                    placeholder={people.length > 1 ? `Comment · @${people.find((p) => p.name !== me && p.name !== item.owner)?.name ?? "name"} to ask someone` : "Comment"} />
          <Button size="sm" variant="outline" disabled={!text.trim() || comment.isPending}>Comment</Button>
        </form>
      )}
    </section>
  );
}
