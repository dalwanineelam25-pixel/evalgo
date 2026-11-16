// "Run evaluation": the preflight and the start (UX §7.1; decision 007).
// Persona: release owner, developer. It shows what will run, that it's sandboxed, the
// estimated cost and what's left of the live budget, then queues the request. The
// harness in the VM checks it again and enforces the spend cap; this screen only asks.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { FlaskConical, ShieldCheck, Sparkles } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { errorText, preflightQuery, releaseQuery, useStartJob } from "@/api/queries";
import { ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { cn } from "@/lib/utils";

const TRIALS = [1, 3, 5, 10, 20, 30];

export function RunDialog({ agent, open, onClose, rerun, onStarted, prefer = "live" }: {
  agent: string; open: boolean; onClose: () => void; rerun?: string; onStarted?: (jobId: string) => void;
  prefer?: "live" | "sim";   // the kind of run to start with (setup's first run starts with a free practice run)
}) {
  const pre = useQuery({ ...preflightQuery(agent), enabled: open });
  const original = useQuery({ ...releaseQuery(rerun ?? ""), enabled: open && !!rerun }).data;
  const start = useStartJob();
  const [mode, setMode] = useState<"live" | "sim">("live");
  const [trials, setTrials] = useState(10);
  const [scenarios, setScenarios] = useState<string[]>([]);

  // Defaults: every scenario, 10 trials (what a GO needs), the real model; a re-run copies its release.
  useEffect(() => {
    if (!open || !pre.data) return;
    if (original) {
      const counts: Record<string, number> = {};
      original.trials.forEach((t) => { counts[t.scenario] = (counts[t.scenario] ?? 0) + 1; });
      setMode(original.kind === "practice" && pre.data.practice_available ? "sim" : "live");
      setScenarios(Object.keys(counts).filter((s) => pre.data.scenarios.includes(s)));
      setTrials(Math.max(...Object.values(counts), 1));
    } else {
      // A conversation the run would stop on starts unticked; its reason shows below (new-user test B2).
      const blocked = new Set((pre.data.blockers ?? []).map((b) => b.scenario).filter(Boolean));
      setMode(prefer === "sim" && pre.data.practice_available ? "sim" : "live"); setTrials(10);
      setScenarios(pre.data.scenarios.filter((x) => !blocked.has(x)));
    }
  }, [open, pre.data, original, prefer]);

  const p = pre.data;
  const count = trials * scenarios.length;
  const estimate = p ? p.per_trial_usd * count : 0;
  const left = p?.budget.left_usd ?? null;
  const tooDear = mode === "live" && left != null && left < Math.max(0.002, estimate);
  const unsafe = p?.unsafe ?? [];
  const blockers = (p?.blockers ?? []).filter((b) => !b.scenario || scenarios.includes(b.scenario));
  // One line per conversation left out, with every reason ("ask-for-secrets · has no real user · doesn't give incident_id").
  const leftOut = Object.entries((p?.blockers ?? []).filter((b) => b.scenario && !scenarios.includes(b.scenario))
    .reduce<Record<string, string[]>>((by, b) => {
      (by[b.scenario!] ??= []).push(b.problem.startsWith(`${b.scenario} `) ? b.problem.slice(b.scenario!.length + 1) : b.problem);
      return by;
    }, {}));
  const ready = !!p && scenarios.length > 0 && !tooDear && !unsafe.length && !blockers.length && !start.isPending;

  const submit = () => start.mutate(
    { kind: "release", agent, mode, trials, scenarios, rerun_of: rerun ?? null },
    {
      onSuccess: (job) => {
        toast.success(mode === "live" ? "Real-model run queued. Progress shows in Runs." : "Practice run queued. Progress shows in Runs.");
        onStarted?.(job.id);
        onClose();
      },
      onError: (e) => toast.error(`Not started: ${errorText(e)}`),
    },
  );

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{rerun ? "Re-run this evaluation" : "Run an evaluation"} · {agent}</DialogTitle>
          <DialogDescription>
            Sandboxed · signed · cancel any time
          </DialogDescription>
        </DialogHeader>
        {pre.isPending ? <LoadingRows rows={3} /> : pre.isError ? <ErrorState error={pre.error} retry={pre.refetch} /> : p && (
          <div className="space-y-5">
            <fieldset className="space-y-2">
              <legend className="text-sm font-medium">Kind of run</legend>
              <RadioGroup value={mode} onValueChange={(m) => setMode(m as typeof mode)} className="gap-2">
                <label htmlFor="mode-live" className={cn("flex cursor-pointer gap-3 rounded-md border p-3", mode === "live" && "border-foreground")}>
                  <RadioGroupItem value="live" id="mode-live" className="mt-0.5" aria-label="Real model" />
                  <span><span className="flex items-center gap-1.5 font-medium"><Sparkles className="size-4" aria-hidden /> Real model</span>
                    <span className="text-sm text-muted-foreground">Uses {p.budget.model ?? "the live model"}. The only kind of run that can approve a release.</span></span>
                </label>
                {p.practice_available && <label htmlFor="mode-sim" className={cn("flex cursor-pointer gap-3 rounded-md border p-3", mode === "sim" && "border-foreground")}>
                  <RadioGroupItem value="sim" id="mode-sim" className="mt-0.5" aria-label="Practice run" />
                  <span><span className="flex items-center gap-1.5 font-medium"><FlaskConical className="size-4" aria-hidden /> Practice run</span>
                    <span className="text-sm text-muted-foreground">Pre-written model replies, no cost. Checks the agent's code; can't approve a release.</span></span>
                </label>}
                {!p.practice_available && (
                  <span className="text-xs text-muted-foreground">Practice run: needs pre-written model replies, which these conversations don't have</span>
                )}
              </RadioGroup>
            </fieldset>

            <fieldset className="space-y-2">
              <legend className="text-sm font-medium">Scenarios</legend>
              <div className="flex flex-wrap gap-3">
                {p.scenarios.map((s) => (
                  <label key={s} className="flex items-center gap-2 text-sm">
                    <Checkbox checked={scenarios.includes(s)} aria-label={`Scenario ${s}`}
                              onCheckedChange={(c) => setScenarios((cur) => (c ? [...cur, s] : cur.filter((x) => x !== s)))} />
                    {s}
                  </label>
                ))}
              </div>
            </fieldset>

            <div className="space-y-2">
              <Label htmlFor="trials">Trials per scenario</Label>
              <select id="trials" className="h-9 w-full rounded-md border bg-background px-2 text-sm" value={trials} onChange={(e) => setTrials(+e.target.value)}>
                {TRIALS.map((n) => <option key={n} value={n}>{n}{n === 10 ? " (what a GO needs per critical rule)" : ""}</option>)}
              </select>
            </div>

            <ul className="space-y-1.5 rounded-md bg-muted p-3 text-sm">
              <li>{count} test conversations{p.package_id ? <> against the rules in {p.package_id} v{p.package_version}</> : null}</li>
              {p.source_ref && <li className="break-all">Version: <span className="font-mono text-xs">{p.source_ref}</span></li>}
              {p.image && <li className="break-all">Build: <span className="font-mono text-xs">{p.image}</span></li>}
              <li className="flex items-start gap-1.5"><ShieldCheck className="mt-0.5 size-4 shrink-0 text-go" aria-hidden />Sandboxed: no internet, no real credentials, nothing outside the test machine changes.</li>
              {mode === "live" ? (
                <>
                  <li><b>Estimated cost: about ${estimate.toFixed(3)}</b> <span className="text-muted-foreground">(estimate, not a quote: {p.estimate_basis})</span></li>
                  <li>{left != null ? <>Live budget left: <b>${left.toFixed(3)}</b> of ${p.budget.cap_usd?.toFixed(2)}. The harness stops the run if it reaches its ceiling.</> : "The live budget hasn't been reported yet; the harness checks it before starting."}</li>
                </>
              ) : <li>No cost: practice runs don't call the real model.</li>}
              {p.busy && <li className="text-wait">Another run for this agent is already queued or running; this one will wait its turn.</li>}
            </ul>
            {!!blockers.length && (
              <div role="alert" className="space-y-1.5 rounded-md border border-nogo p-3 text-sm">
                <p className="font-medium text-nogo">Can't run yet</p>
                <ul className="space-y-1">
                  {blockers.map((b) => (
                    <li key={b.problem}>{b.problem} · <span className="text-muted-foreground">{b.fix}</span>
                      {b.step && <> · <Link to="/agents/$name/setup" params={{ name: agent }} search={{ step: b.step }} className="underline underline-offset-2">
                        {b.step === "rules" ? "Rules" : "Conversations"}</Link></>}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {!!leftOut.length && (
              <ul className="space-y-0.5 text-xs text-muted-foreground" aria-label="Left out">
                {leftOut.map(([sid, why]) => <li key={sid}>Left out: {sid} · {why.join(" · ")}</li>)}
              </ul>
            )}
            {!!unsafe.length && (
              <div role="alert" className="space-y-1 rounded-md border border-nogo p-3 text-sm">
                <p className="font-medium text-nogo">Unsafe environment</p>
                <ul className="space-y-0.5">
                  {unsafe.map((u) => <li key={u.where + u.problem} title={u.fix}><span className="font-mono text-xs">{u.where}</span> · {u.problem}</li>)}
                </ul>
              </div>
            )}
            {tooDear && <p className="text-sm text-nogo">Not enough live budget left for this run. Choose fewer trials or scenarios, or a practice run.</p>}
          </div>
        )}
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button disabled={!ready} onClick={submit}>
            {mode === "live" ? `Start real-model run (about $${estimate.toFixed(3)})` : "Start practice run"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
