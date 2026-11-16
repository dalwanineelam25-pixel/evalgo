// The agent's trace in one test conversation (UX §7.4 layer 3): a span tree with timing
// bars, and the selected span's detail beside it (Langfuse, Phoenix). Two sources, each
// labelled: the agent's own spans and events, and the model calls EvalGo's gateway saw.
import { useQuery } from "@tanstack/react-query";
import { Bot, ChevronRight, Flag, Globe, Wrench } from "lucide-react";
import { useState } from "react";
import { gatewayModelsQuery } from "@/api/ux";
import type { Trace, TraceModelCall, TraceSpan } from "@/api/gen/types.gen";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

const KIND_ICON = { tool: Wrench, model: Bot, http: Globe, other: ChevronRight };
export const ms = (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`);

type Sel = { kind: "span"; s: TraceSpan } | { kind: "call"; c: TraceModelCall } | null;

/** Why a model call failed, when EvalGo knows: its gateway serves only some model names and refuses the rest
 *  (new-user test B1: every call failed with "Result: error" and no reason). Null for a call that worked. */
export function callProblem(c: Pick<TraceModelCall, "outcome" | "asked_for">, served: string[]): string | null {
  if (c.outcome === "ok" || c.outcome == null) return null;
  if (c.asked_for && served.length && !served.includes(c.asked_for)) {
    return `Refused: EvalGo serves ${served.join(", ")}, and the agent asked for ${c.asked_for}`;
  }
  return "The model call failed; no reason was recorded";
}

export function TraceView({ trace }: { trace: Trace }) {
  const served = useQuery(gatewayModelsQuery).data ?? [];
  const steps = trace.spans.filter((s) => s.kind === "tool" || s.kind === "model" || s.events.length || s.status === "error");
  const [all, setAll] = useState(steps.length === 0);
  const spans = all ? trace.spans : steps;
  const [sel, setSel] = useState<Sel>(() => {
    const failed = trace.spans.find((s) => s.status === "error");
    return failed ? { kind: "span", s: failed } : trace.spans[0] ? { kind: "span", s: trace.spans[0] } : trace.model_calls[0] ? { kind: "call", c: trace.model_calls[0] } : null;
  });
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <Tooltip>
          <TooltipTrigger asChild><Badge variant="outline" tabIndex={0}>{trace.instrumented ? "Agent-reported" : "No agent traces"}</Badge></TooltipTrigger>
          <TooltipContent className="max-w-72">{trace.note}</TooltipContent>
        </Tooltip>
        <span className="tabular-nums">{trace.spans.length} spans · {trace.model_calls.length} model calls · {trace.events.length} events{trace.total_ms ? ` · ${ms(trace.total_ms)}` : ""}</span>
      </div>
      <div className="grid gap-4 @3xl:grid-cols-[minmax(0,1fr)_minmax(0,22rem)]">
        <div className="min-w-0 space-y-4">
          {trace.spans.length > 0 && (
            <div className="flex items-center gap-1">
              <Button size="sm" variant={all ? "ghost" : "secondary"} className="h-7" aria-pressed={!all} onClick={() => setAll(false)} disabled={!steps.length}>Steps <span className="tabular-nums text-muted-foreground">{steps.length}</span></Button>
              <Button size="sm" variant={all ? "secondary" : "ghost"} className="h-7" aria-pressed={all} onClick={() => setAll(true)}>All spans <span className="tabular-nums text-muted-foreground">{trace.spans.length}</span></Button>
            </div>
          )}
          {spans.length > 0 && (
            <ol className="space-y-px" aria-label="Spans in time order">
              {spans.map((s) => (
                <SpanRow key={s.id} s={s} total={trace.total_ms} selected={sel?.kind === "span" && sel.s.id === s.id} onPick={() => setSel({ kind: "span", s })} />
              ))}
            </ol>
          )}
          <div className="space-y-1">
            <h4 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Model calls · EvalGo gateway</h4>
            {trace.model_calls.length ? (
              <ol className="space-y-px">
                {trace.model_calls.map((c) => (
                  <li key={c.id}>
                    <button type="button" onClick={() => setSel({ kind: "call", c })}
                            className={cn("flex w-full items-center gap-2 rounded px-2 py-1 text-left text-sm hover:bg-muted", sel?.kind === "call" && sel.c.id === c.id && "bg-muted")}>
                      <Bot className={cn("size-3.5 shrink-0", c.outcome === "ok" ? "text-muted-foreground" : "text-nogo")} aria-hidden />
                      <span className="tabular-nums">#{c.n}</span>
                      <span className="truncate font-mono text-xs">{c.model}</span>
                      {c.tools.length > 0 && <span className="truncate text-xs text-muted-foreground">→ {c.tools.join(", ")}</span>}
                      {callProblem(c, served)?.startsWith("Refused") && <Badge variant="outline" className="text-nogo">Refused</Badge>}
                      <span className="ml-auto shrink-0 text-xs tabular-nums text-muted-foreground">{c.latency_ms != null ? ms(c.latency_ms) : ""}</span>
                    </button>
                  </li>
                ))}
              </ol>
            ) : <p className="px-2 text-sm text-muted-foreground">None</p>}
          </div>
          {trace.events.length > 0 && (
            <div className="space-y-1">
              <h4 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Business events</h4>
              <ul className="space-y-1 px-2">
                {trace.events.map((e, i) => (
                  <li key={i} className="flex flex-wrap items-baseline gap-x-2 text-sm">
                    <Flag className="size-3.5 shrink-0 self-center text-go" aria-hidden />
                    <span className="font-mono text-xs">{e.name}</span>
                    {e.at_ms != null && <span className="text-xs text-muted-foreground">{ms(e.at_ms)}</span>}
                    {e.declared === false && <Badge variant="outline" className="text-wait">Not declared</Badge>}
                    <span className="min-w-0 basis-full break-all font-mono text-xs text-muted-foreground">
                      {Object.entries(e.attributes).map(([k, val]) => `${k}=${val}`).join(" · ")}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
        <aside className="min-w-0 rounded-md border p-3 @3xl:sticky @3xl:top-0 @3xl:self-start" aria-label="Selected step">
          {!sel ? <p className="text-sm text-muted-foreground">Nothing recorded</p> : sel.kind === "span" ? <SpanDetail s={sel.s} /> : <CallDetail c={sel.c} />}
        </aside>
      </div>
    </div>
  );
}

function SpanRow({ s, total, selected, onPick }: { s: TraceSpan; total: number; selected: boolean; onPick: () => void }) {
  const Icon = KIND_ICON[s.kind];
  const left = total ? (s.start_ms / total) * 100 : 0;
  const width = total ? Math.max((s.duration_ms / total) * 100, 0.6) : 0;
  return (
    <li>
      <button type="button" onClick={onPick} aria-pressed={selected}
              className={cn("grid w-full grid-cols-[minmax(0,1fr)_minmax(0,38%)] items-center gap-3 rounded px-2 py-1 text-left text-sm hover:bg-muted", selected && "bg-muted")}>
        <span className="flex min-w-0 items-center gap-1.5" style={{ paddingLeft: `${Math.min(s.depth, 6) * 12}px` }}>
          <Icon className={cn("size-3.5 shrink-0", s.status === "error" ? "text-nogo" : "text-muted-foreground")} aria-hidden />
          <span className={cn("truncate", s.kind === "tool" && "font-mono text-xs")} title={s.name}>{s.label}</span>
          {s.status === "error" && <span className="shrink-0 text-xs text-nogo">failed</span>}
          {s.events.map((e) => <Flag key={e} className="size-3 shrink-0 text-go" aria-label={`event ${e}`} />)}
        </span>
        <span className="flex items-center gap-2" aria-label={`${ms(s.duration_ms)} at ${ms(s.start_ms)}`}>
          <span className="relative h-2 flex-1 rounded-full bg-muted-foreground/10">
            <span className={cn("absolute h-2 rounded-full", s.status === "error" ? "bg-nogo" : s.kind === "model" ? "bg-wait" : "bg-go")}
                  style={{ left: `${left}%`, width: `${width}%` }} />
          </span>
          <span className="w-12 shrink-0 text-right text-xs tabular-nums text-muted-foreground">{ms(s.duration_ms)}</span>
        </span>
      </button>
    </li>
  );
}

function Row({ k, children }: { k: string; children: React.ReactNode }) {
  return <><dt className="text-muted-foreground">{k}</dt><dd className="min-w-0 break-words">{children}</dd></>;
}

function SpanDetail({ s }: { s: TraceSpan }) {
  return (
    <div className="space-y-2">
      <p className="break-all font-medium">{s.label}</p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        <Row k="Kind">{s.kind}</Row>
        <Row k="Span">{<span className="font-mono text-xs">{s.name}</span>}</Row>
        <Row k="Start">{ms(s.start_ms)}</Row>
        <Row k="Duration">{ms(s.duration_ms)}</Row>
        <Row k="Status"><span className={s.status === "error" ? "text-nogo" : ""}>{s.status}</span></Row>
        {s.error && <Row k="Error"><span className="text-nogo">{s.error}</span></Row>}
        {s.outcome && <Row k="Tool result">{s.outcome}</Row>}
        {s.events.length > 0 && <Row k="Events">{<span className="font-mono text-xs">{s.events.join(", ")}</span>}</Row>}
      </dl>
    </div>
  );
}

function CallDetail({ c }: { c: TraceModelCall }) {
  const why = callProblem(c, useQuery(gatewayModelsQuery).data ?? []);
  return (
    <div className="space-y-2">
      <p className="font-medium">Model call #{c.n}</p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        <Row k="Served"><span className="font-mono text-xs">{c.model ?? "—"}</span></Row>
        {c.asked_for && <Row k="Asked for"><span className={cn("font-mono text-xs", c.asked_for !== c.model && "text-wait")}>{c.asked_for}</span></Row>}
        <Row k="Result"><span className={c.outcome === "ok" ? "" : "text-nogo"}>{c.outcome}</span></Row>
        {why && <Row k="Why"><span className="text-nogo">{why}</span></Row>}
        {c.fault && <Row k="Injected fault">{c.fault}</Row>}
        {c.latency_ms != null && <Row k="Latency">{ms(c.latency_ms)}</Row>}
        {c.cost_usd != null && <Row k="Cost">${c.cost_usd.toFixed(5)}</Row>}
        {c.tools.length > 0 && <Row k="Tools"><span className="font-mono text-xs">{c.tools.join(", ")}</span></Row>}
      </dl>
      {c.text ? <p className="rounded bg-muted p-2 text-sm">{c.text}</p>
        : !c.tools.length && c.outcome === "ok" && <Badge variant="outline" className="text-wait">Empty reply</Badge>}
    </div>
  );
}
