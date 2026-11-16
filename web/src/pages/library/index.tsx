// Library: the organization's shared standards, judges, scenario packs and release policies
// (UX §11; Arch §6.1, §6.6). Persona: CISO, head of engineering, head of product, evaluation owner.
// Job: add an org-wide requirement (New standard, one path: Step 2f R1), see who adopted which
// version, what waits for review; publish. The URL holds the tab, filter and the open object (drawer).
import { useQuery } from "@tanstack/react-query";
import { getRouteApi } from "@tanstack/react-router";
import { Library as LibraryIcon, Plus } from "lucide-react";
import { useState } from "react";
import { catalogQuery, evaluatorsQuery, judgesQuery, KIND_TITLES, HOW } from "@/api/checks";
import type { LibCatalogItem } from "@/api/gen/types.gen";
import { PageHeader } from "@/components/layout";
import { JudgeStanding, Pill, RequiredStatus, StatusBadge } from "@/components/checks/badges";
import { SidePanel } from "@/components/side-panel";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { JudgePanel, NewJudgeDialog } from "./judge";
import { ObjectPanel } from "./object";
import { NewStandardDialog, StandardPanel, STANDARD_KINDS } from "./standard";

const route = getRouteApi("/library");
export const TABS = ["standards", "judges", "packs", "policies"] as const;
const TAB_KINDS: Record<(typeof TABS)[number], string[]> = {
  standards: ["baseline", "capability", "domain"], judges: ["judge"], packs: ["scenarios"], policies: ["release_policy"],
};
const LABEL = { standards: "Standards", judges: "Judges", packs: "Scenario packs", policies: "Release policies" };
const FILTERS = { all: "All", required: "Required", drafts: "Drafts", recent: "Recently updated" } as const;

export function LibraryPage() {
  const s = route.useSearch();
  const navigate = route.useNavigate();
  const set = (patch: Partial<typeof s>, replace = false) => navigate({ search: (x) => ({ ...x, ...patch }), replace });
  const cat = useQuery(catalogQuery);
  const [adding, setAdding] = useState(!!s.new);
  const items = (cat.data ?? []).filter((c) => TAB_KINDS[s.tab].includes(c.kind));
  const shown = items
    .filter((c) => s.filter !== "required" || c.required)
    .filter((c) => s.filter !== "drafts" || c.drafts.length > 0)
    .sort((a, b) => (s.filter === "recent" ? b.updated_at - a.updated_at : 0));
  const open = (c: LibCatalogItem) => set({ kind: c.kind, id: c.id, version: undefined });
  return (
    <>
      <PageHeader crumbs={[{ label: "Library" }]} actions={
        s.tab === "judges" ? <Button size="sm" onClick={() => setAdding(true)}><Plus /> Add judge</Button>
          : s.tab === "standards" ? <Button size="sm" onClick={() => setAdding(true)}><Plus /> New standard</Button> : null
      } />
      <div className="flex min-h-0 flex-1">
        <div className="min-w-0 flex-1 space-y-4 p-4 md:p-6">
          <h1 className="text-2xl font-semibold tracking-tight">Library</h1>
          <Tabs value={s.tab} onValueChange={(t) => set({ tab: t as typeof s.tab, id: undefined, kind: undefined, version: undefined })}>
            <div className="-mx-4 overflow-x-auto px-4 md:mx-0 md:px-0">
              <TabsList>
                {TABS.map((t) => (
                  <TabsTrigger key={t} value={t}>{LABEL[t]}
                    <span className="tabular-nums text-muted-foreground">{(cat.data ?? []).filter((c) => TAB_KINDS[t].includes(c.kind)).length}</span>
                  </TabsTrigger>
                ))}
              </TabsList>
            </div>
          </Tabs>
          {s.tab !== "judges" && (
            <div className="flex flex-wrap gap-1" role="group" aria-label="Filter">
              {(Object.keys(FILTERS) as (keyof typeof FILTERS)[]).map((f) => (
                <Button key={f} size="sm" variant={s.filter === f ? "secondary" : "ghost"} onClick={() => set({ filter: f }, true)}>{FILTERS[f]}</Button>
              ))}
            </div>
          )}
          {cat.isPending ? <LoadingRows /> : cat.isError ? <ErrorState error={cat.error} retry={cat.refetch} /> :
            s.tab === "judges" ? <><JudgesTable onOpen={(id) => set({ kind: "judge", id, version: undefined })} selected={s.id} /><EvaluatorKinds /></> :
            shown.length === 0 ? <EmptyState icon={<LibraryIcon />} title={`No ${LABEL[s.tab].toLowerCase()} here`} /> :
            <ObjectsTable items={shown} onOpen={open} selected={s.id} />}
        </div>
        {s.id && s.kind && (
          <SidePanel title={items.find((c) => c.id === s.id)?.title ?? s.id} open onClose={() => set({ id: undefined, kind: undefined, version: undefined })}>
            {s.kind === "judge"
              ? <JudgePanel oid={s.id} view={s.view} onView={(view) => set({ view }, true)} />
              : STANDARD_KINDS.includes(s.kind)
                ? <StandardPanel kind={s.kind} oid={s.id} version={s.version} onVersion={(version) => set({ version }, true)} />
                : <ObjectPanel kind={s.kind} oid={s.id} version={s.version} onVersion={(version) => set({ version }, true)} />}
          </SidePanel>
        )}
      </div>
      {adding && s.tab === "judges" && <NewJudgeDialog onClose={() => setAdding(false)} onCreated={(id) => { setAdding(false); set({ kind: "judge", id }); }} />}
      {adding && s.tab === "standards" && <NewStandardDialog onClose={() => { setAdding(false); if (s.new) set({ new: undefined }, true); }}
        onCreated={(kind, id) => { setAdding(false); set({ kind, id, version: undefined, new: undefined }); }} />}
    </>
  );
}

/** "3 of 6 adopted · 1 behind": a required standard's compliance at a glance. */
function adoption(c: LibCatalogItem): string {
  const used = c.used_by.length;
  const applies = used + c.not_adopted.length;
  const parts = [c.not_adopted.length ? `${used} of ${applies} adopted` : `${used} agent${used === 1 ? "" : "s"}`];
  if (c.not_on_latest.length) parts.push(`${c.not_on_latest.length} behind`);
  return parts.join(" · ");
}

function ObjectsTable({ items, onOpen, selected }: { items: LibCatalogItem[]; onOpen: (c: LibCatalogItem) => void; selected?: string }) {
  return (
    <div className="overflow-hidden rounded-lg border">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr className="border-b">
            <th className="px-3 py-2 font-medium">Standard</th>
            <th className="hidden px-3 py-2 font-medium sm:table-cell">Latest</th>
            <th className="px-3 py-2 font-medium">Used by</th>
            <th className="hidden px-3 py-2 font-medium md:table-cell">Owner</th>
          </tr>
        </thead>
        <tbody className="divide-y">
          {items.map((c) => (
            <tr key={`${c.kind}/${c.id}`} tabIndex={0} aria-selected={selected === c.id}
                className="cursor-pointer align-top hover:bg-muted/50 aria-selected:bg-muted"
                onClick={() => onOpen(c)} onKeyDown={(e) => e.key === "Enter" && onOpen(c)}>
              <td className="px-3 py-2">
                <p className="font-medium">{c.title}</p>
                <div className="mt-0.5 flex flex-wrap gap-1">
                  {KIND_TITLES[c.kind] !== c.title && <Pill>{KIND_TITLES[c.kind]}</Pill>}
                  {c.required && <RequiredStatus notAdopted={c.not_adopted.length} bindingFrom={c.binding_from} />}
                  {c.drafts.map((d) => <StatusBadge key={d.version as string} status={d.status as string} />)}
                  {c.kind !== "scenarios" && c.checks > 0 && <Pill>{c.checks} check{c.checks === 1 ? "" : "s"}</Pill>}
                  {c.kind === "scenarios" && <Pill>{c.scenarios} conversations</Pill>}
                </div>
              </td>
              <td className="hidden px-3 py-2 font-mono text-xs sm:table-cell">{c.latest ? `v${c.latest}` : "—"}</td>
              <td className="px-3 py-2 text-xs">
                <span>{adoption(c)}</span>
                {c.exceptions > 0 && <span className="ml-1"><Pill tone="wait">{c.exceptions} exceptions</Pill></span>}
              </td>
              <td className="hidden px-3 py-2 text-xs text-muted-foreground md:table-cell">{c.owner}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function JudgesTable({ onOpen, selected }: { onOpen: (id: string) => void; selected?: string }) {
  const q = useQuery(judgesQuery);
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  if (!q.data.length) return <EmptyState icon={<LibraryIcon />} title="No judges yet" />;
  return (
    <div className="overflow-hidden rounded-lg border">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr className="border-b">
            <th className="px-3 py-2 font-medium">Judge</th>
            <th className="px-3 py-2 font-medium">Trusted</th>
            <th className="hidden px-3 py-2 font-medium sm:table-cell">Agreement on labelled cases</th>
            <th className="hidden px-3 py-2 font-medium md:table-cell">Cases</th>
            <th className="hidden px-3 py-2 font-medium md:table-cell">Used by</th>
          </tr>
        </thead>
        <tbody className="divide-y">
          {q.data.map((j) => (
            <tr key={j.id} tabIndex={0} aria-selected={selected === j.id} className="cursor-pointer align-top hover:bg-muted/50 aria-selected:bg-muted"
                onClick={() => onOpen(j.id)} onKeyDown={(e) => e.key === "Enter" && onOpen(j.id)}>
              <td className="px-3 py-2">
                <p className="font-medium">{j.title}</p>
                <div className="mt-0.5 flex flex-wrap gap-1">
                  <Pill tone="plain">{HOW[j.status.kind] ?? j.status.kind}</Pill>
                  <StatusBadge status={j.status.status} />
                  {j.head !== (j.latest ?? "") && j.latest && <Pill>v{j.head} draft</Pill>}
                </div>
              </td>
              <td className="px-3 py-2"><JudgeStanding s={j.status} /></td>
              <td className="hidden px-3 py-2 tabular-nums sm:table-cell">{j.status.agreement != null && j.status.n
                ? <>{Math.round(j.status.agreement * 100)}% <span className="text-xs text-muted-foreground">on {j.status.n}</span></> : "—"}</td>
              <td className="hidden px-3 py-2 tabular-nums md:table-cell">{j.status.cases}</td>
              <td className="hidden px-3 py-2 tabular-nums md:table-cell">{j.used_by.length}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function EvaluatorKinds() {
  const q = useQuery(evaluatorsQuery);
  if (!q.data) return null;
  return (
    <details className="group rounded-lg border">
      <summary className="cursor-pointer list-none px-3 py-2 text-sm font-medium [&::-webkit-details-marker]:hidden">Kinds of check</summary>
      <table className="w-full border-t text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr className="border-b"><th className="px-3 py-2 font-medium">Kind</th><th className="hidden px-3 py-2 font-medium sm:table-cell">For</th>
            <th className="px-3 py-2 font-medium">Can block</th><th className="hidden px-3 py-2 font-medium md:table-cell">Cost</th></tr>
        </thead>
        <tbody className="divide-y">
          {q.data.map((e) => (
            <tr key={e.kind} className="align-top"><td className="px-3 py-2 font-medium">{e.title}</td>
              <td className="hidden px-3 py-2 text-muted-foreground sm:table-cell">{e.examples}</td>
              <td className="px-3 py-2">{e.gate}</td><td className="hidden px-3 py-2 text-muted-foreground md:table-cell">{e.cost}</td></tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}
