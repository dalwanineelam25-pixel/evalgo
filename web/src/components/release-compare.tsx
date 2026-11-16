// What improved, regressed or became incomparable since the approved release (R9, R10; UX §7.5).
// Counts side by side, never a made-up difference for a rule or conversation that changed.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { GitCompareArrows } from "lucide-react";
import type { ReleaseChange } from "@/api/gen/types.gen";
import { compareQuery } from "@/api/release";
import { Ago, OutcomeText } from "@/components/decision";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const STATUS: Record<string, [string, string]> = {
  "newly failing": ["Newly failing", "nogo"], "less certain": ["Less certain", "review"],
  "still failing": ["Still failing", "nogo"], "not comparable": ["Not comparable", "none"],
  new: ["New", "none"], fixed: ["Fixed", "go"], dropped: ["Dropped", "none"], unchanged: ["Unchanged", "none"],
};

function counts(c: Record<string, number> | null | undefined): string {
  if (!c) return "—";
  const total = Object.values(c).reduce((a, b) => a + b, 0);
  return c.FAIL ? `${c.FAIL} of ${total} failed` : `${c.PASS ?? 0} of ${total} passed`;
}

export function ChangeList({ changed }: { changed: ReleaseChange }) {
  const items: [string, string][] = [];
  const short = (x: unknown) => (x == null ? "unknown" : String(x).slice(0, 12));
  if (changed.code) items.push(["Code", `${short(changed.code.from)} → ${short(changed.code.to)}`]);
  if (changed.rules) items.push(["Rules", changed.rules.from === changed.rules.to ? `${changed.rules.to} · edited` : `${changed.rules.from} → ${changed.rules.to}`]);
  const g = changed.golden_set as { added: string[]; removed: string[]; changed: string[] };
  const golden = [g.added.length && `+${g.added.length}`, g.removed.length && `−${g.removed.length}`,
    g.changed.length && `${g.changed.length} edited`].filter(Boolean).join(" · ");
  if (golden) items.push(["Golden set", golden]);
  if (changed.model) items.push(["Model", `${changed.model.from} → ${changed.model.to}`]);
  if (changed.harness) items.push(["EvalGo", "updated"]);
  if (!items.length) return <p className="text-sm text-muted-foreground">Nothing changed</p>;
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
      {items.map(([k, v]) => <div key={k} className="contents"><dt className="text-muted-foreground">{k}</dt><dd className="font-mono text-xs leading-5">{v}</dd></div>)}
    </dl>
  );
}

export function ReleaseCompare({ releaseId, against }: { releaseId: string; against?: string }) {
  const q = useQuery(compareQuery(releaseId, against));
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const c = q.data;
  if (!c.baseline_id) {
    return <EmptyState icon={<GitCompareArrows />} title="First release">No approved release to compare with</EmptyState>;
  }
  const shown = c.rows.filter((r) => r.status !== "unchanged");
  return (
    <section className="space-y-3" aria-labelledby="compare-title">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id="compare-title" className="font-semibold">Since <Link to="/releases/$releaseId" params={{ releaseId: c.baseline_id }} className="font-mono underline underline-offset-4">{c.baseline_id}</Link></h3>
        <span className="text-xs text-muted-foreground"><Ago at={c.baseline_at} /></span>
        {!c.same_kind && <Badge variant="outline">Practice vs real model</Badge>}
        {!!c.counts["newly failing"] && <Badge variant="destructive">{c.counts["newly failing"]} newly failing</Badge>}
        {!!c.counts.fixed && <Badge variant="secondary">{c.counts.fixed} fixed</Badge>}
      </div>
      {c.changed && <ChangeList changed={c.changed} />}
      {shown.length ? (
        <div className="rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Rule</TableHead><TableHead>Conversation</TableHead><TableHead>Now</TableHead><TableHead>Before</TableHead><TableHead /></TableRow></TableHeader>
            <TableBody>
              {shown.map((r) => {
                const [label, tone] = STATUS[r.status] ?? [r.status, "none"];
                return (
                  <TableRow key={`${r.rule}/${r.scenario}`}>
                    <TableCell className="whitespace-normal">{r.statement}</TableCell>
                    <TableCell className="font-mono text-xs">{r.scenario}</TableCell>
                    <TableCell className="tabular-nums">{counts(r.now)}</TableCell>
                    <TableCell className="tabular-nums text-muted-foreground">{counts(r.before)}</TableCell>
                    <TableCell><OutcomeText label={label} tone={tone} /></TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      ) : <p className="text-sm text-muted-foreground">Every rule unchanged</p>}
    </section>
  );
}
