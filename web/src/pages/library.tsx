// Library: the rules each agent is held to, in packages (UX §3.3, §11).
// Persona: domain owner, platform lead. Job: what rules govern this agent, and what's
// still a draft? The package releases use comes first; drafts and older versions fold.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { CircleCheck, FileJson } from "lucide-react";
import type { Package } from "@/api/gen/types.gen";
import { libraryQuery } from "@/api/queries";
import { PageHeader } from "@/components/layout";
import { EmptyState, ErrorState, LoadingRows, TechnicalView } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const route = getRouteApi("/library");

export function LibraryPage() {
  const { agent } = route.useSearch();
  const navigate = route.useNavigate();
  const lib = useQuery(libraryQuery);
  const groups = (lib.data ?? []).filter((g) => !agent || g.agent === agent);
  return (
    <>
      <PageHeader crumbs={[{ label: "Library" }]} />
      <div className="space-y-5 p-4 md:p-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Library</h1>
          <p className="text-muted-foreground">The rules each agent is held to, in packages. Only an approved package can decide a release; drafts wait for a person in the Inbox.</p>
        </div>
        <div className="flex flex-wrap gap-1">
          <Button size="sm" variant={!agent ? "secondary" : "ghost"} onClick={() => navigate({ search: {} })}>All agents</Button>
          {(lib.data ?? []).map((g) => (
            <Button key={g.agent} size="sm" variant={agent === g.agent ? "secondary" : "ghost"} onClick={() => navigate({ search: { agent: g.agent } })}>{g.agent}</Button>
          ))}
        </div>
        {lib.isPending ? <LoadingRows /> : lib.isError ? <ErrorState error={lib.error} retry={lib.refetch} /> : groups.length === 0 ? (
          <EmptyState icon={<FileJson />} title="No packages yet">Packages appear here after <code>evalgo ingest</code>.</EmptyState>
        ) : groups.map((g) => (
          <section key={g.agent} className="space-y-3">
            <h2 className="text-lg font-semibold">{g.agent}</h2>
            {g.packages.map((p) => <PackageCard key={`${p.id}-${p.version}`} p={p} agent={g.agent} />)}
          </section>
        ))}
      </div>
    </>
  );
}

function PackageCard({ p, agent }: { p: Package; agent: string }) {
  const folded = p.superseded || p.status === "DRAFT" || p.status === "REJECTED";
  const rules = (
    <div className="rounded-md border">
      <Table>
        <TableHeader><TableRow><TableHead>Rule</TableHead><TableHead className="w-28">Severity</TableHead><TableHead className="hidden md:table-cell">Where it came from</TableHead></TableRow></TableHeader>
        <TableBody>
          {p.rules.map((r) => (
            <TableRow key={r.id} className="align-top">
              <TableCell className="whitespace-normal">{r.statement}</TableCell>
              <TableCell>{r.severity}{r.advisory && <div className="text-xs text-muted-foreground">advisory</div>}</TableCell>
              <TableCell className="hidden whitespace-normal text-sm text-muted-foreground md:table-cell">{r.status}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
  return (
    <article className="space-y-3 rounded-lg border p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-semibold">{p.id} <span className="font-normal text-muted-foreground">v{p.version}</span></h3>
        {p.in_use && <Badge><CircleCheck /> Used by releases</Badge>}
        {p.status === "APPROVED" && p.superseded && <Badge variant="outline">Superseded by a newer version</Badge>}
        {p.status === "APPROVED" && !p.superseded && !p.in_use && <Badge variant="secondary">Approved</Badge>}
        {p.status === "DRAFT" && <Badge variant="outline">Draft: not used for releases</Badge>}
        {p.status === "REJECTED" && <Badge variant="outline">Rejected</Badge>}
      </div>
      <p className="text-sm text-muted-foreground">
        {p.drafted ? "Drafted by AI from the agent's code and documents." : "Written by hand and approved."}
        {p.waiting_in_inbox > 0 && <> <Link to="/inbox" search={{ agent }} className="underline underline-offset-4">{p.waiting_in_inbox} rules waiting in the Inbox</Link></>}
      </p>
      {folded ? (
        <details className="group">
          <summary className="cursor-pointer list-none text-sm text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
            <span className="mr-1 inline-block transition-transform group-open:rotate-90">▸</span>Show its {p.rules.length} rules
          </summary>
          <div className="mt-2">{rules}</div>
        </details>
      ) : rules}
      <TechnicalView label="Technical view: the full package" data={p.body} />
    </article>
  );
}
