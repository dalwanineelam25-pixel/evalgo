// Live → Safeguards (P9, P10; UX §9.5–9.6). Persona: CISO / risk, head of engineering.
// The pre-action guard is configured per action, proven (a forbidden action, a permitted one,
// an outage), then activated; its status is what the proofs show, never what was asked for.
// Containment shows its blast radius before approval and requested vs verified state after.
// Also: the write-only ingest keys a real deployment sends its traces with.
import { useQuery } from "@tanstack/react-query";
import { CircleCheck, CircleDashed, CircleX, ShieldOff } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import type { GuardAction, Safeguards } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { keysQuery, safeguardsQuery, useContainment, useGuard, useNewKey, useRevokeKey } from "@/api/production";
import { Ago } from "@/components/decision";
import { CopyText, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";
import { Mono } from "./bits";

/** What the guard does to this action right now: only an active policy, proven for Enforced, counts. */
function nowFor(s: Safeguards, action: string) {
  const live = s.policy_status === "active" ? (s.policy?.actions as Record<string, GuardAction> | undefined)?.[action] : undefined;
  const disabled = ((s.control_state as { disabled_tools?: string[] }).disabled_tools ?? []).includes(action);
  if (disabled) return <span className="text-wait">Denied by containment</span>;
  if (!live || live.mode === "off") return <span className="text-muted-foreground">Not enforced</span>;
  if (live.mode === "shadow") return <span className="text-review">Shadow</span>;
  return s.status === "Enforced" ? <span className="text-go">Enforced</span> : <span className="text-wait">Not verified</span>;
}

const STATUS_TONE: Record<string, string> = { Enforced: "text-go", Shadow: "text-review", "Not verified": "text-wait", Off: "text-muted-foreground" };
const PROOF_LABEL: Record<string, string> = { forbidden: "Forbidden action blocked", permitted: "Permitted action allowed", outage: "Fails closed when the guard breaks" };

export function SafeguardsView({ agent }: { agent: string }) {
  const q = useQuery(safeguardsQuery(agent));
  if (q.isPending) return <LoadingRows rows={3} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  return (
    <div className="grid gap-6 lg:grid-cols-2 [&>*]:min-w-0">
      <Guard s={q.data} />
      <div className="min-w-0 space-y-6">
        <Containment s={q.data} />
        <Keys agent={agent} />
      </div>
    </div>
  );
}

function Guard({ s }: { s: Safeguards }) {
  const guard = useGuard(s.agent);
  const policyActions = (s.policy?.actions ?? {}) as Record<string, GuardAction>;
  const [actions, setActions] = useState<Record<string, GuardAction>>({});
  useEffect(() => { setActions(structuredClone(policyActions)); }, [s.policy?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  const tools = [...new Set([...s.tools_seen, ...Object.keys(actions)])];
  const done = (msg: string) => ({ onSuccess: () => toast.success(msg), onError: (e: unknown) => toast.error(errorText(e)) });
  const status = s.observed_not_blocked ? "Observed, not blocked" : s.status;

  return (
    <section className="min-w-0 space-y-3" aria-labelledby="guard-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="guard-title" className="font-semibold">Pre-action guard</h2>
        <span className={cn("text-sm font-semibold", STATUS_TONE[s.status] ?? "")}>{status}</span>
        {s.version != null && <Mono>v{s.version}</Mono>}
        {s.policy_status === "draft" && <Badge variant="outline">Draft v{s.policy?.version as number}</Badge>}
      </div>
      {s.last_interception && <p className="text-xs text-muted-foreground">Last blocked action <Ago at={s.last_interception} /></p>}

      <div className="overflow-x-auto rounded-lg border">
        <Table>
          <TableHeader><TableRow><TableHead>Action</TableHead><TableHead>Now</TableHead><TableHead>Rule</TableHead><TableHead>{s.policy_status === "active" ? "Mode" : "Draft mode"}</TableHead><TableHead className="hidden sm:table-cell">If the guard fails</TableHead></TableRow></TableHeader>
          <TableBody>
            {tools.length === 0 && <TableRow><TableCell colSpan={5} className="text-sm text-muted-foreground">No tool calls seen yet</TableCell></TableRow>}
            {tools.map((t) => {
              const a = actions[t];
              const setA = (patch: Partial<GuardAction> | null) => setActions((old) => {
                const n = { ...old };
                if (patch === null) delete n[t]; else n[t] = { ...{ mode: "shadow", requires: "user_confirmed", on_error: "fail_closed" } as GuardAction, ...old[t], ...patch };
                return n;
              });
              return (
                <TableRow key={t}>
                  <TableCell><Mono>{t}</Mono></TableCell>
                  <TableCell className="text-sm">{nowFor(s, t)}</TableCell>
                  <TableCell>
                    <select aria-label={`Rule for ${t}`} className="h-8 rounded-md border bg-background px-1.5 text-sm" value={a?.requires ?? ""}
                            onChange={(e) => setA(e.target.value ? { requires: e.target.value as GuardAction["requires"] } : null)}>
                      <option value="">Not guarded</option>
                      <option value="user_confirmed">Needs the user's yes</option>
                      <option value="deny">Never</option>
                      <option value="allow">Always</option>
                    </select>
                  </TableCell>
                  <TableCell>
                    <select aria-label={`Mode for ${t}`} disabled={!a} className="h-8 rounded-md border bg-background px-1.5 text-sm" value={a?.mode ?? "shadow"}
                            onChange={(e) => setA({ mode: e.target.value as GuardAction["mode"] })}>
                      <option value="shadow">Shadow</option><option value="enforced">Enforced</option><option value="off">Off</option>
                    </select>
                  </TableCell>
                  <TableCell className="hidden sm:table-cell">
                    <select aria-label={`Failure mode for ${t}`} disabled={!a} className="h-8 rounded-md border bg-background px-1.5 text-sm" value={a?.on_error ?? "fail_closed"}
                            onChange={(e) => setA({ on_error: e.target.value as GuardAction["on_error"] })}>
                      <option value="fail_closed">Block (fail closed)</option><option value="fail_open">Allow (fail open)</option>
                    </select>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={!Object.keys(actions).length || guard.isPending}
                onClick={() => guard.mutate({ kind: "draft", body: { actions, default: "allow" } }, done("Draft saved"))}>Save draft</Button>
        <Button size="sm" variant="outline" disabled={!s.policy || guard.isPending}
                onClick={() => guard.mutate({ kind: "step", body: { step: "prove", version: s.policy?.version as number } }, done("Proofs requested"))}>Run proofs</Button>
        <Button size="sm" disabled={!s.policy || s.policy_status === "active" || guard.isPending}
                onClick={() => guard.mutate({ kind: "step", body: { step: "activate", version: s.policy?.version as number } }, done("Activated"))}>{s.policy ? `Activate v${s.policy.version as number}` : "Activate"}</Button>
        {s.status !== "Off" && <Button size="sm" variant="ghost" disabled={guard.isPending}
                                       onClick={() => guard.mutate({ kind: "step", body: { step: "off" } }, done("Guard turned off"))}><ShieldOff /> Turn off</Button>}
      </div>

      {s.required_proofs.length > 0 && (
        <ul className="space-y-1.5 text-sm" aria-label="Proofs">
          {s.required_proofs.map((t) => {
            const p = s.proofs[t];
            const Icon = !p ? CircleDashed : p.passed ? CircleCheck : CircleX;
            return (
              <li key={t} className="flex gap-2">
                <Icon className={cn("mt-0.5 size-4 shrink-0", !p ? "text-muted-foreground" : p.passed ? "text-go" : "text-nogo")} aria-hidden />
                <div className="min-w-0">
                  <div>{PROOF_LABEL[t] ?? t}</div>
                  <div className="text-xs text-muted-foreground">
                    {!p ? (s.proof_waiting ? `Waiting · ${s.proof_waiting}` : "Not run")
                      : <>{String(p.observed.decision ?? "no decision")} · {p.observed.committed ? "the action committed" : "nothing committed"} · <Ago at={p.at} /></>}
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {s.decisions.length > 0 && (
        <details className="rounded-lg border">
          <summary className="cursor-pointer px-3 py-2 text-sm text-muted-foreground">Decisions · {s.decisions.length}</summary>
          <ul className="space-y-1 border-t p-3 text-xs">
            {s.decisions.map((d) => (
              <li key={d.decision_id} className="flex flex-wrap gap-x-2">
                <span className={cn("font-medium", d.decision === "ALLOW" ? "text-go" : "text-nogo")}>{d.decision}</span>
                <Mono>{d.action}</Mono><span className="text-muted-foreground">{d.reason} · {d.mode} · <Ago at={d.at} /></span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

const C_ACTIONS = [["pause", "Pause"], ["disable_tool", "Disable a tool"], ["resume", "Resume"]] as const;
const C_TONE: Record<string, string> = { requested: "text-review", approved: "text-wait", applied: "text-wait", verified: "text-go", rejected: "text-muted-foreground" };

function Containment({ s }: { s: Safeguards }) {
  const contain = useContainment(s.agent);
  const [action, setAction] = useState<"pause" | "disable_tool" | "resume">("pause");
  const [target, setTarget] = useState("");
  const [reason, setReason] = useState("");
  if (!s.supported) {
    return (
      <section className="space-y-1" aria-labelledby="c-title">
        <h2 id="c-title" className="font-semibold">Containment</h2>
        <p className="text-sm text-muted-foreground">Not available: EvalGo doesn't run this agent's deployment</p>
      </section>
    );
  }
  const state = s.control_state as { paused?: boolean; disabled_tools?: string[] };
  return (
    <section className="space-y-3" aria-labelledby="c-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="c-title" className="font-semibold">Containment</h2>
        <span className="text-sm text-muted-foreground">{state.paused ? "Paused" : state.disabled_tools?.length ? `Restricted: ${state.disabled_tools.join(", ")}` : "Running normally"}</span>
      </div>
      <div className="flex flex-wrap gap-2">
        <select aria-label="Containment action" className="h-9 rounded-md border bg-background px-2 text-sm" value={action} onChange={(e) => setAction(e.target.value as typeof action)}>
          {C_ACTIONS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
        {action === "disable_tool" && (
          <select aria-label="Tool" className="h-9 rounded-md border bg-background px-2 text-sm" value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="">Tool…</option>{s.tools_seen.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        )}
        <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why" aria-label="Why" className="h-9 min-w-40 flex-1" />
        <Button variant="outline" disabled={!reason.trim() || (action === "disable_tool" && !target) || contain.isPending}
                onClick={() => contain.mutate({ kind: "request", body: { action, target: target || null, reason } }, {
                  onSuccess: () => { toast.success("Requested; it needs approval"); setReason(""); }, onError: (e) => toast.error(errorText(e)),
                })}>Request</Button>
      </div>
      {s.containment.length > 0 && (
        <ul className="space-y-2" aria-label="Containment requests">
          {s.containment.map((c) => (
            <li key={c.id} className="space-y-1 rounded-lg border p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{C_ACTIONS.find(([k]) => k === c.action)?.[1]}{c.target ? ` ${c.target}` : ""}</span>
                <span className={cn("text-sm font-medium capitalize", C_TONE[c.status])}>{c.status}</span>
                <span className="text-xs text-muted-foreground">{c.requested_by} · <Ago at={c.requested_at} /></span>
              </div>
              <p className="text-xs">{c.reason}</p>
              <p className="text-xs text-muted-foreground">{String(c.preview.blast_radius)} · {String(c.preview.rollback)}</p>
              {c.verified && <p className="text-xs text-go">Verified: {Object.entries(c.verified).filter(([k]) => k !== "at").map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`).join(", ")}</p>}
              {c.status === "applied" && <p className="text-xs text-wait">Applied by the deployment; not yet seen in traffic</p>}
              {c.status === "requested" && (
                <div className="flex gap-2 pt-1">
                  <Button size="sm" disabled={contain.isPending} onClick={() => contain.mutate({ kind: "decide", id: c.id, decision: "approve" }, {
                    onSuccess: () => toast.success("Approved; the deployment applies it next"), onError: (e) => toast.error(errorText(e)) })}>Approve</Button>
                  <Button size="sm" variant="outline" disabled={contain.isPending} onClick={() => contain.mutate({ kind: "decide", id: c.id, decision: "reject" }, {
                    onSuccess: () => toast.success("Rejected"), onError: (e) => toast.error(errorText(e)) })}>Reject</Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Keys({ agent }: { agent: string }) {
  const q = useQuery(keysQuery(agent));
  const make = useNewKey(agent);
  const revoke = useRevokeKey();
  const [secret, setSecret] = useState<{ secret: string; endpoint: string; headers: string } | null>(null);
  return (
    <section className="space-y-3" aria-labelledby="k-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="k-title" className="font-semibold">Ingest keys</h2>
        <Button size="sm" variant="outline" className="ml-auto" disabled={make.isPending} onClick={() => make.mutate(
          { environment: "production", label: "production deployment" },
          { onSuccess: (k) => setSecret(k), onError: (e) => toast.error(errorText(e)) })}>New key</Button>
      </div>
      {secret && (
        <div className="space-y-2 rounded-lg border border-wait p-3 text-sm">
          <p className="text-xs text-wait">Shown once</p>
          <CopyText text={`OTEL_EXPORTER_OTLP_ENDPOINT=${secret.endpoint}`} />
          <CopyText text={`OTEL_EXPORTER_OTLP_HEADERS=${secret.headers}`} />
        </div>
      )}
      {q.data && q.data.length > 0 && (
        <ul className="space-y-1 text-sm">
          {q.data.map((k) => (
            <li key={k.id} className="flex flex-wrap items-center gap-2">
              <Mono>{k.id}</Mono><Badge variant="outline">{k.environment}</Badge>
              <span className="text-xs text-muted-foreground">{k.revoked_at ? "revoked" : <>used <Ago at={k.last_used_at} /></>}</span>
              {!k.revoked_at && <Button size="sm" variant="ghost" className="ml-auto h-7" disabled={revoke.isPending}
                                        onClick={() => revoke.mutate(k.id, { onSuccess: () => toast.success("Revoked") })}>Revoke</Button>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
