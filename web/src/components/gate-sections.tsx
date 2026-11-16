// The Gate tab's W4 sections: code for every pipeline (G6, G9), when evaluations run on their own
// (R5), the deploy gate (G7, local stand-in) and the audit pack (E4). Labels and data only.
import { useQuery } from "@tanstack/react-query";
import { Archive, Boxes, CalendarClock, Download } from "lucide-react";
import { toast } from "sonner";
import type { AgentSchedule } from "@/api/gen/types.gen";
import { agentQuery, snippetsQuery } from "@/api/queries";
import { auditPacksQuery, deployGateQuery, schedulesQuery, useMakeAuditPack, useSetSchedule } from "@/api/release";
import { Ago, fullTime } from "@/components/decision";
import { CopyButton, EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

function message(e: unknown): string {
  const d = (e as { detail?: unknown })?.detail;
  return typeof d === "string" ? d : "Not saved. Try again.";
}

export function PipelineSnippets({ agent }: { agent: string }) {
  const q = useQuery(snippetsQuery(agent));
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const code: [string, string, string, string][] = [
    ["hook", "Pre-push", q.data.pre_push, ".git/hooks/pre-push"],
    ["gitlab", "GitLab CI", q.data.gitlab_ci ?? "", ".gitlab-ci.yml"],
    ["jenkins", "Jenkins", q.data.jenkinsfile ?? "", "Jenkinsfile"],
    ["script", "Any script", q.data.check_command, "shell"],
  ];
  return (
    <section className="space-y-2" aria-labelledby="code-title">
      <div className="flex items-center gap-2">
        <h2 id="code-title" className="font-semibold">Pipeline code</h2>
        <Badge variant="outline" title="EvalGo can't see whether these pipelines block a merge">Not enforced by EvalGo</Badge>
      </div>
      <Tabs defaultValue="hook">
        <TabsList>{code.map(([k, label]) => <TabsTrigger key={k} value={k}>{label}</TabsTrigger>)}</TabsList>
        {code.map(([k, label, text, file]) => (
          <TabsContent key={k} value={k} className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-xs text-muted-foreground">{file}</span>
              {k === "hook" && <HookSeen agent={agent} />}
              <CopyButton text={text} label={`Copy ${label}`} className="ml-auto border" />
            </div>
            <pre className="max-h-64 overflow-auto rounded-md bg-muted p-3 font-mono text-xs">{text}</pre>
          </TabsContent>
        ))}
      </Tabs>
    </section>
  );
}

export const HOOK_WHERE = "pre-push hook or script";   // how the gate API records a hook's check (ci_api.py)

/** Proof the hook is installed and asking EvalGo: its latest check, as the gate API recorded it. */
export function HookSeen({ agent }: { agent: string }) {
  const checks = useQuery(agentQuery(agent)).data?.checks ?? [];
  const seen = checks.filter((c) => c.where === HOOK_WHERE).sort((a, b) => b.at - a.at)[0];
  if (!seen) return <Badge variant="outline" className="text-muted-foreground">Not seen from a hook yet</Badge>;
  return (
    <Badge variant="outline" title={seen.reason} className={seen.passed ? "text-go" : "text-nogo"}>
      Seen from your hook: {seen.passed ? "Passed" : "Blocked"} · <Ago at={seen.at} />
    </Badge>
  );
}

const TRIGGER: Record<string, string> = { change: "On change (quick check)", daily: "Daily", weekly: "Weekly", backfill: "Re-score weekly" };

export function Schedules({ agent }: { agent: string }) {
  const q = useQuery(schedulesQuery(agent));
  const set = useSetSchedule(agent);
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const flip = (s: AgentSchedule, enabled: boolean) => set.mutate(
    { trigger: s.trigger, body: { enabled, hour: s.hour, weekday: s.weekday, mode: s.mode, max_cost_usd: s.max_cost_usd } },
    { onSuccess: () => toast.success(enabled ? "On" : "Off"), onError: (e) => toast.error(message(e)) });
  return (
    <section className="space-y-2" aria-labelledby="schedules-title">
      <h2 id="schedules-title" className="flex items-center gap-1.5 font-semibold"><CalendarClock className="size-4" aria-hidden /> Schedules</h2>
      <div className="rounded-lg border">
        <Table>
          <TableHeader><TableRow><TableHead>On</TableHead><TableHead>When</TableHead><TableHead>Model</TableHead><TableHead>Last</TableHead></TableRow></TableHeader>
          <TableBody>
            {q.data.map((s) => (
              <TableRow key={s.trigger}>
                <TableCell><Checkbox aria-label={`${TRIGGER[s.trigger]} on`} checked={s.enabled} disabled={set.isPending}
                  onCheckedChange={(v) => flip(s, v === true)} /></TableCell>
                <TableCell>{TRIGGER[s.trigger]}{["daily", "weekly", "backfill"].includes(s.trigger) && <span className="text-muted-foreground"> · {String(s.hour).padStart(2, "0")}:00 UTC</span>}</TableCell>
                <TableCell>{s.trigger === "backfill" ? "—" : s.mode === "live" ? `Real model · ≤ $${s.max_cost_usd}` : "Practice"}</TableCell>
                <TableCell className="text-muted-foreground">{s.last_job ? <Ago at={s.last_at} /> : "—"}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </section>
  );
}

export function DeployGateSection({ agent }: { agent: string }) {
  const q = useQuery(deployGateQuery(agent));
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const d = q.data;
  return (
    <section className="space-y-2" aria-labelledby="deploy-title">
      <div className="flex items-center gap-2">
        <h2 id="deploy-title" className="flex items-center gap-1.5 font-semibold"><Boxes className="size-4" aria-hidden /> Deploy gate</h2>
        <Badge variant="outline" title="A local registry and deploy step in the VM, not your deploy system">Local stand-in</Badge>
      </div>
      {d.promoted.length ? (
        <div className="rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Image</TableHead><TableHead>Release</TableHead><TableHead>GO until</TableHead></TableRow></TableHeader>
            <TableBody>
              {d.promoted.map((p) => (
                <TableRow key={String(p.image)}>
                  <TableCell className="font-mono text-xs">{String(p.image).replace(/@sha256:(.{12}).*/, "@sha256:$1…")}</TableCell>
                  <TableCell className="font-mono text-xs">{String(p.release_id)}</TableCell>
                  <TableCell className="text-muted-foreground">{p.expires_at ? fullTime(Number(p.expires_at)) : "—"}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : <p className="text-sm text-muted-foreground">Deploy not checked</p>}
      {!!d.deploys.length && (
        <ul className="divide-y rounded-lg border text-sm">
          {d.deploys.slice(0, 10).map((r, i) => (
            <li key={i} className="flex flex-wrap items-center gap-2 p-2.5">
              <span className={cn("font-medium", r.allowed ? "text-go" : "text-nogo")}>{r.allowed ? "Allowed" : "Blocked"}</span>
              <span className="min-w-0 flex-1 truncate">{r.reason}</span>
              <span className="text-muted-foreground"><Ago at={r.at} /></span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function AuditPacks({ agent }: { agent: string }) {
  const q = useQuery(auditPacksQuery(agent));
  const make = useMakeAuditPack(agent);
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const build = () => make.mutate(undefined, { onSuccess: () => toast.success("Pack made: signing"), onError: (e) => toast.error(message(e)) });
  return (
    <section className="space-y-2" aria-labelledby="audit-title">
      <div className="flex items-center gap-2">
        <h2 id="audit-title" className="flex items-center gap-1.5 font-semibold"><Archive className="size-4" aria-hidden /> Audit packs</h2>
        <Button size="sm" variant="outline" className="ml-auto" disabled={make.isPending} onClick={build}>Make audit pack</Button>
      </div>
      {q.data.length ? (
        <ul className="divide-y rounded-lg border text-sm">
          {q.data.map((p) => (
            <li key={p.pack} className="flex flex-wrap items-center gap-2 p-2.5">
              <span className="font-mono text-xs">{p.pack}</span>
              <span className="text-muted-foreground">{p.files} files · <Ago at={p.created_at} /></span>
              <Badge variant={p.signed ? "secondary" : "outline"} className="ml-auto">{p.signed ? "Signed" : p.harness_said ? "Not signed" : "Signing"}</Badge>
              <a href={`/api/agents/${encodeURIComponent(agent)}/audit-packs/${p.pack}.zip`} download
                 className={cn(buttonVariants({ variant: "outline", size: "sm" }))}><Download aria-hidden /> Download</a>
            </li>
          ))}
        </ul>
      ) : <EmptyState icon={<Archive />} title="No audit packs">Every signed result, decision and check for this agent, in one signed file</EmptyState>}
    </section>
  );
}
