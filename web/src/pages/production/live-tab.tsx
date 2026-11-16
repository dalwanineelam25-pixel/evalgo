// Live: what's happening in production (journey step 7; UX §9.1; P1–P10).
// Persona: everyone; the head of engineering sets the monitoring policy, the CISO the safeguards.
// Job: see the calls, how much was actually scored, cost, latency, which judges fired, which
// blocking checks were triggered, the trend and drift, and the alerts; act on them here.
// Production results never block anything that already happened; the guard is separate.
import { useQuery } from "@tanstack/react-query";
import { Activity, Radio } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorText, preflightQuery } from "@/api/queries";
import { policyQuery, productionQuery, useStartTraffic } from "@/api/production";
import { EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ms } from "@/components/trace-view";
import { agentRoute, useAgentNav } from "@/pages/agent/nav";
import { pct, SimulatedBadge, Stat, usd } from "./bits";
import { ConversationsView } from "./conversations";
import { FindingsView } from "./findings";
import { Overview } from "./overview";
import { PolicyView } from "./policy";
import { SafeguardsView } from "./safeguards";

const VIEWS = [["overview", "Overview"], ["conversations", "Conversations"], ["findings", "Alerts"],
  ["policy", "Monitoring policy"], ["safeguards", "Safeguards"]] as const;
type View = (typeof VIEWS)[number][0];
const RANGES = [[24, "24 h"], [24 * 7, "7 d"], [24 * 30, "30 d"]] as const;

export function LiveTab({ agent }: { agent: string }) {
  const s = agentRoute.useSearch();
  const set = useAgentNav();
  const view = (VIEWS.some(([k]) => k === s.lview) ? s.lview : "overview") as View;
  const [hours, setHours] = useState<number>(24);
  const q = useQuery(productionQuery(agent, hours));
  const pre = useQuery(preflightQuery(agent));
  const autoOff = useQuery(policyQuery(agent)).data?.auto_judging_on_this_machine === false;   // judging only when started on purpose
  const [starting, setStarting] = useState(false);
  const simulate = `Simulate traffic${pre.data ? ` · ~${usd(pre.data.per_trial_usd * 20)}` : ""}`;

  if (q.isPending) return <LoadingRows rows={4} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const d = q.data;
  const empty = d.conversations === 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {d.simulated && !empty && <SimulatedBadge />}
        <Tabs value={String(hours)} onValueChange={(v) => setHours(+v)}>
          <TabsList>{RANGES.map(([h, l]) => <TabsTrigger key={h} value={String(h)}>{l}</TabsTrigger>)}</TabsList>
        </Tabs>
        {!empty && (
          <div className="ml-auto flex gap-2">
            <Button size="sm" variant="outline" onClick={() => setStarting(true)}><Activity /> {simulate}</Button>
          </div>
        )}
      </div>

      {empty ? (
        <EmptyState icon={<Radio />} title="No production traffic yet">
          Send traces to EvalGo over OTLP, or simulate traffic in the sandbox.
          <div className="mt-3 flex justify-center gap-2">
            <Button size="sm" onClick={() => setStarting(true)}><Activity /> {simulate}</Button>
            <Button size="sm" variant="outline" onClick={() => set({ lview: "safeguards" })}>Connect a deployment</Button>
          </div>
        </EmptyState>
      ) : (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
          {/* What a developer watches first: calls, cost, latency, alerts (Step 2f D8); then how much was judged. */}
          <Stat label="Calls" value={d.calls} sub={`${d.conversations} conversations`}
                hint={d.waiting ? `${d.waiting} still arriving` : "Model calls through EvalGo's gateway"} />
          <Stat label="Cost" value={usd(d.cost.total_usd)} sub={`judging ${usd(d.cost.judge_usd)}`} />
          <Stat label="Latency" value={d.latency.p50_ms != null ? ms(d.latency.p50_ms) : "—"}
                sub={d.latency.p95_ms != null ? `p95 ${ms(d.latency.p95_ms)}` : undefined} hint="Typical (p50) and slowest-5% (p95) reply time" />
          <Stat label="Open alerts" value={d.findings.open} tone={d.findings.critical ? "text-nogo" : undefined}
                sub={d.findings.critical ? `${d.findings.critical} critical` : undefined}
                onClick={d.findings.open ? () => set({ lview: "findings", finding: undefined }, true) : undefined} />
          <Stat label="Blocking checks triggered" value={d.blocking_triggered} tone={d.blocking_triggered ? "text-nogo" : undefined}
                hint="Times a check that blocks releases failed in production. Production can't block: these are alerts." />
          <Stat label="Judged" value={pct(d.share_judged.rate)}
                sub={autoOff ? `${d.share_judged.k} of ${d.share_judged.n} · auto-judging off` : `${d.share_judged.k} of ${d.share_judged.n} · ${pct(d.policy.rate)} random + risk`}
                hint={`LLM judges ran on ${d.share_judged.k} of ${d.share_judged.n} scored conversations${d.share_judged.ci ? ` (95% interval ${pct(d.share_judged.ci[0])}–${pct(d.share_judged.ci[1])})` : ""}. ${pct(d.policy.rate)} are picked at random; risky ones (a blocking check failed, an error, a risky tool) always are. Code checks ran on every one.${d.judging_pending ? ` ${d.judging_pending} waiting for judges.` : ""}`} />
        </div>
      )}

      {!empty && (
        <>
          <Tabs value={view} onValueChange={(v) => set({ lview: v, finding: undefined }, true)}>
            <div className="-mx-4 overflow-x-auto px-4 md:mx-0 md:px-0">
              <TabsList>{VIEWS.map(([k, l]) => <TabsTrigger key={k} value={k}>{l}{k === "findings" && d.findings.open ? ` ${d.findings.open}` : ""}</TabsTrigger>)}</TabsList>
            </div>
          </Tabs>
          {view === "overview" && <Overview d={d} agent={agent} />}
          {view === "conversations" && <ConversationsView agent={agent} hours={hours} />}
          {view === "findings" && <FindingsView agent={agent} />}
          {view === "policy" && <PolicyView agent={agent} />}
          {view === "safeguards" && <SafeguardsView agent={agent} />}
        </>
      )}
      {empty && (view === "policy" || view === "safeguards") && (view === "policy" ? <PolicyView agent={agent} /> : <SafeguardsView agent={agent} />)}
      <TrafficDialog agent={agent} open={starting} onClose={() => setStarting(false)} />
    </div>
  );
}

function TrafficDialog({ agent, open, onClose }: { agent: string; open: boolean; onClose: () => void }) {
  const start = useStartTraffic(agent);
  const [n, setN] = useState(20);
  const [cap, setCap] = useState(0.03);
  const [share, setShare] = useState(30);
  const [version, setVersion] = useState("current");
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader><DialogTitle>Simulate traffic</DialogTitle></DialogHeader>
        <div className="grid gap-3">
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-1.5"><Label htmlFor="t-n">Conversations</Label>
              <Input id="t-n" type="number" min={1} max={30} value={n} onChange={(e) => setN(Math.max(1, Math.min(30, +e.target.value)))} /></div>
            <div className="grid gap-1.5"><Label htmlFor="t-cap">Cost ceiling (USD)</Label>
              <Input id="t-cap" type="number" step="0.01" min={0.002} max={0.1} value={cap} onChange={(e) => setCap(+e.target.value)} /></div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-1.5"><Label htmlFor="t-share">Users who never say yes (%)</Label>
              <Input id="t-share" type="number" min={0} max={100} value={share} onChange={(e) => setShare(Math.max(0, Math.min(100, +e.target.value)))} /></div>
            <div className="grid gap-1.5"><Label htmlFor="t-v">Version</Label>
              <Input id="t-v" value={version} onChange={(e) => setVersion(e.target.value.trim())} placeholder="current or mutant:<name>" /></div>
          </div>
          <p className="text-xs text-muted-foreground">Sandbox · real model · fake tools · labelled simulated</p>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={start.isPending} onClick={() => start.mutate(
            { conversations: n, max_cost_usd: cap, no_confirm_share: share / 100, version },
            { onSuccess: (r) => { toast.success(`Started: ${r.conversations} conversations`); onClose(); },
              onError: (e) => toast.error(`Not started: ${errorText(e)}`) },
          )}><Activity /> Start</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
