// View and confirm source mapping (UX §5.3; tracker I7). Persona: engineer. Each tool's code
// location, the capability it maps to (close_ticket() -> incident.close), and the events it
// reports; declared events EvalGo couldn't find in the code are shown as missing. Confirming
// records the meaning; nothing is written to the agent's code.
import { useQuery } from "@tanstack/react-query";
import { Check, CircleAlert, CircleCheck, Waypoints } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { SourceMappingRow } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { mappingQuery, useConfirmMapping } from "@/api/understand";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { CiteChip } from "./truth";

const cite = (c: Record<string, unknown> | null | undefined) =>
  c ? { kind: "code" as const, file: c.file as string, line: c.line as number, quote: (c.quote as string) ?? "", verified: true } : null;

export function SourceMapping({ agent }: { agent: string }) {
  const q = useQuery(mappingQuery(agent));
  if (q.isPending) return <LoadingRows rows={4} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const m = q.data;
  if (!m.rows.length) return <EmptyState icon={<Waypoints />} title="No tools found in the code" />;
  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2 text-sm">
        <span className="font-medium">Source mapping</span>
        <span className="tabular-nums text-muted-foreground">{m.confirmed} of {m.total} confirmed</span>
      </div>
      <ul className="divide-y rounded-md border">
        {m.rows.map((r) => <MappingRow key={r.tool} agent={agent} r={r} />)}
      </ul>
      {m.events.length > 0 && (
        <section className="space-y-1.5">
          <h3 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Events{m.manifest ? ` · ${m.manifest}` : ""}</h3>
          <ul className="divide-y rounded-md border text-sm">
            {m.events.map((e) => {
              const missing = e.status.startsWith("declared, not found");
              const c = cite(e.found_at as Record<string, unknown> | null);
              return (
                <li key={e.name} className="flex flex-wrap items-center gap-2 px-3 py-1.5">
                  {missing ? <CircleAlert className="size-3.5 text-wait" /> : <CircleCheck className="size-3.5 text-go" />}
                  <span className="font-mono text-xs">{e.name}</span>
                  <Badge variant="outline" className={missing ? "text-wait" : ""}>{e.status}</Badge>
                  {c && <CiteChip c={c} />}
                  {e.when && <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{e.when}</span>}
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </div>
  );
}

function MappingRow({ agent, r }: { agent: string; r: SourceMappingRow }) {
  const save = useConfirmMapping(agent);
  const [cap, setCap] = useState(r.capability);
  const c = cite(r.code as Record<string, unknown>);
  return (
    <li className="flex flex-wrap items-center gap-2 px-3 py-2">
      <span className="w-full font-mono text-xs sm:w-56 sm:shrink-0">{r.tool}</span>
      {c && <CiteChip c={c} />}
      <span aria-hidden className="text-muted-foreground">→</span>
      <Input aria-label={`Capability of ${r.tool}`} value={cap} onChange={(e) => setCap(e.target.value)}
             className="h-8 w-56 font-mono text-xs" />
      {r.changes_records && <Badge variant="outline" className="text-wait">Changes records</Badge>}
      {r.events.map((e) => <Badge key={e} variant="outline" className="font-mono">{e}</Badge>)}
      <span className="ml-auto flex items-center gap-2">
        {r.confirmed && cap === r.capability
          ? <span className="inline-flex items-center gap-1 text-xs text-go"><Check className="size-3.5" />{String(r.confirmed.decision)}</span>
          : <Button size="sm" variant="outline" disabled={save.isPending} onClick={() => save.mutate({ tool: r.tool, capability: cap }, {
              onSuccess: () => toast.success(`${r.tool} → ${cap}`), onError: (e) => toast.error(errorText(e)),
            })}>{cap === r.suggested ? "Confirm" : "Save"}</Button>}
      </span>
    </li>
  );
}
