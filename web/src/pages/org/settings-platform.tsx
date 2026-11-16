// Connections, configuration as code, plugins and the playbook registry, compliance evidence
// (UX §13.1, §13.4; Arch §13.3, §13.6, §14.3, §16 R3). Persona: head of engineering; auditor for compliance.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link } from "@tanstack/react-router";
import { CircleCheck, CircleMinus, CircleX, Download, FileCheck2, PlugZap } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorText } from "@/api/queries";
import {
  complianceQuery, complianceTemplatesQuery, configQuery, configVersionsQuery, connectionsQuery, dashboardQuery, pluginsQuery,
  registryQuery, useApplyConfig, useCan, useInstallPlaybook, usePlanConfig, useRunPluginChecks, type ConfigChange,
} from "@/api/org";
import { Ago } from "@/components/decision";
import { CopyButton, EmptyState, ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { FanoutConfig } from "@/components/understand/fanout";
import { cn } from "@/lib/utils";
import { Hash, LoadError } from "./bits";

const fail = (e: unknown) => toast.error(`Not done: ${errorText(e)}`);
const route = getRouteApi("/settings");

// --- connections: only what's connected (UX §13.1) -----------------------------------------------

const CONN: Record<string, string> = { sources: "Source repositories", model: "Model provider", ci: "CI gates",
  traces: "Production trace intake", alerts: "Alert destinations" };

export function ConnectionsSection() {
  const q = useQuery(connectionsQuery);
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const sections = Object.entries(q.data).filter(([, rows]) => rows.length);
  return (
    <div className="space-y-6">
      {!sections.length && <EmptyState icon={<PlugZap />} title="Nothing connected">Connected agents, CI and destinations appear here.</EmptyState>}
      {sections.map(([k, rows]) => (
        <section key={k} className="space-y-2">
          <h2 className="font-semibold">{CONN[k] ?? k}</h2>
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader><TableRow><TableHead>What</TableHead><TableHead>Status</TableHead><TableHead className="hidden md:table-cell">Scope</TableHead><TableHead className="hidden md:table-cell">Leaves this machine</TableHead></TableRow></TableHeader>
              <TableBody>
                {rows.map((r, i) => (
                  <TableRow key={i}>
                    <TableCell className="text-sm">{r.agent && <Link to="/agents/$name" params={{ name: r.agent }} className="font-medium hover:underline">{r.agent}</Link>}
                      <div className={cn(r.agent && "text-xs text-muted-foreground")}>{r.what}{r.budget && ` · ${r.budget}`}</div></TableCell>
                    <TableCell className={cn("text-sm", /Connected$/.test(r.status) ? "text-go" : "text-wait")}>{r.status}{r.last_seen && <div className="text-xs text-muted-foreground"><Ago at={r.last_seen} /></div>}</TableCell>
                    <TableCell className="hidden md:table-cell text-xs text-muted-foreground">{r.scope ?? r.target}</TableCell>
                    <TableCell className="hidden md:table-cell text-xs">{r.leaves}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </section>
      ))}
      <section className="space-y-2">
        <h2 className="font-semibold">Trace export to your own tool</h2>
        <FanoutConfig />
      </section>
    </div>
  );
}

// --- configuration as code (Arch §13.3) -----------------------------------------------------------

export function ConfigSection() {
  const current = useQuery(configQuery);
  const versions = useQuery(configVersionsQuery);
  const plan = usePlanConfig();
  const apply = useApplyConfig();
  const [text, setText] = useState("");
  const [asking, setAsking] = useState(false);
  if (current.isError) return <LoadError error={current.error} retry={current.refetch} denied="Needs head of engineering." />;
  const changes = plan.data?.changes;
  return (
    <div className="space-y-6">
      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold">evalgo-org.yaml</h2>
          {current.data && <div className="flex gap-1">
            <CopyButton text={current.data} />
            <Button size="sm" variant="ghost" asChild><a href="/api/settings/config" download="evalgo-org.yaml"><Download /> Download</a></Button>
          </div>}
        </div>
        {current.isPending ? <LoadingRows rows={3} /> : <pre className="max-h-72 overflow-auto rounded-md bg-muted p-3 font-mono text-xs">{current.data}</pre>}
      </section>
      <section className="space-y-2">
        <h2 className="font-semibold">Apply a reviewed file</h2>
        <Textarea value={text} onChange={(e) => { setText(e.target.value); plan.reset(); }} rows={8} className="font-mono text-xs" aria-label="Org configuration YAML"
                  placeholder="format: evalgo-org/v1alpha1" />
        <div className="flex gap-2">
          <Button variant="outline" size="sm" disabled={!text.trim() || plan.isPending} onClick={() => plan.mutate(text, { onError: fail })}>Show changes</Button>
          {changes && changes.length > 0 && <Button size="sm" onClick={() => setAsking(true)}>Apply {changes.length} change{changes.length === 1 ? "" : "s"}</Button>}
          {changes && changes.length === 0 && <span className="self-center text-sm text-muted-foreground">No changes</span>}
        </div>
        {changes && changes.length > 0 && <Diff changes={changes} />}
      </section>
      {versions.data && versions.data.length > 0 && (
        <section className="space-y-1">
          <h2 className="font-semibold">Applied versions</h2>
          <ul className="space-y-1 text-sm">{versions.data.map((v) => <li key={v.version}>v{v.version} · {v.applied_by} · <Ago at={v.applied_at} /> · <Hash value={v.sha256} /></li>)}</ul>
        </section>
      )}
      <Dialog open={asking} onOpenChange={setAsking}>
        <DialogContent>
          <DialogHeader><DialogTitle>Apply {changes?.length} change(s)?</DialogTitle><DialogDescription>Recorded as a new version in the activity log.</DialogDescription></DialogHeader>
          {changes && <Diff changes={changes} />}
          <DialogFooter>
            <Button variant="ghost" onClick={() => setAsking(false)}>Cancel</Button>
            <Button disabled={apply.isPending} onClick={() => apply.mutate(text, {
              onSuccess: (r) => { toast.success(`Applied as v${r.version}`); setAsking(false); setText(""); plan.reset(); }, onError: fail,
            })}>Apply</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function Diff({ changes }: { changes: ConfigChange[] }) {
  const show = (v: unknown) => (v == null ? "—" : typeof v === "string" ? v : JSON.stringify(v));
  return (
    <ul className="max-h-64 space-y-1 overflow-auto rounded-md border p-2 font-mono text-xs">
      {changes.map((c, i) => (
        <li key={i}><span className="text-muted-foreground">{c.section}{c.key && `.${c.key}`}</span>{" "}
          <span className="text-nogo line-through">{show(c.before)}</span> → <span className="text-go">{show(c.after)}</span></li>
      ))}
    </ul>
  );
}

// --- plugins and the playbook registry (Arch §13.6, §16 R3) ----------------------------------------

export function PluginsSection() {
  const q = useQuery(pluginsQuery);
  const reg = useQuery(registryQuery);
  const run = useRunPluginChecks();
  const install = useInstallPlaybook();
  const canDraft = useCan("check.draft");
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Needs head of engineering." />;
  return (
    <div className="space-y-8">
      <section className="space-y-2">
        <h2 className="font-semibold">Plugins</h2>
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Plugin</TableHead><TableHead>Does</TableHead><TableHead className="hidden md:table-cell">Content</TableHead><TableHead>Plugin checks</TableHead></TableRow></TableHeader>
            <TableBody>
              {q.data.plugins.map((p) => (
                <TableRow key={`${p.id}-${p.digest}`}>
                  <TableCell><div className="font-mono text-sm">{p.id}</div><div className="text-xs text-muted-foreground">v{p.version} · {p.origin}{!p.approved && " · not approved, not loaded"}</div></TableCell>
                  <TableCell className="text-sm">{p.kind_label}</TableCell>
                  <TableCell className="hidden md:table-cell"><Hash value={p.digest} /></TableCell>
                  <TableCell>
                    <div className="flex flex-wrap items-center gap-2">
                      {p.checks ? (
                        <Badge variant="outline" className={p.checks.passed ? "border-go text-go" : "border-nogo text-nogo"}
                               title={p.checks.results.map((r) => `${r.passed ? "✓" : "✗"} ${r.check}: ${r.detail}`).join("\n")}>
                          {p.checks.passed ? "Meets the plugin contract" : "Fails the plugin contract"} · {p.checks.results.filter((r) => r.passed).length}/{p.checks.results.length}
                        </Badge>
                      ) : <span className="text-sm text-muted-foreground">not checked</span>}
                      {p.origin === "built in" && <Button size="sm" variant="ghost" disabled={run.isPending} onClick={() => run.mutate(p.id, { onError: fail })}>Run checks</Button>}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
        <p className="text-xs text-muted-foreground">Entry-point group <code>{q.data.group}</code> · {q.data.checks_version} · not a security review</p>
      </section>

      <section className="space-y-2">
        <h2 className="font-semibold">Playbook registry</h2>
        {reg.isPending ? <LoadingRows rows={2} /> : reg.isError ? <ErrorState error={reg.error} retry={reg.refetch} /> : reg.data.length === 0 ? (
          <EmptyState icon={<FileCheck2 />} title="No shared playbooks yet">Published Library standards can be shared here for other teams to install.</EmptyState>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader><TableRow><TableHead>Playbook</TableHead><TableHead>Published</TableHead><TableHead>Content</TableHead><TableHead /></TableRow></TableHeader>
              <TableBody>
                {reg.data.map((b) => (
                  <TableRow key={`${b.id}@${b.version}`}>
                    <TableCell><div className="font-medium">{b.title}</div><div className="text-xs text-muted-foreground">{b.kind} · {b.id} v{b.version}</div></TableCell>
                    <TableCell className="text-sm">{b.publisher} · <Ago at={b.published_at} /></TableCell>
                    <TableCell><Hash value={b.sha256} />{!b.intact && <Badge variant="outline" className="ml-1 border-nogo text-nogo">changed</Badge>}</TableCell>
                    <TableCell className="text-right">{canDraft && b.intact && <Button size="sm" variant="outline" disabled={install.isPending}
                      onClick={() => install.mutate({ id: b.id, version: b.version }, { onSuccess: () => toast.success("Added to the Library as a draft"), onError: fail })}>Install as draft</Button>}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>
    </div>
  );
}

// --- compliance evidence templates (E5; never "certified") ------------------------------------------

const STATUS = {
  present: { icon: CircleCheck, cls: "text-go", label: "Evidence held" },
  partial: { icon: CircleMinus, cls: "text-wait", label: "Partly" },
  missing: { icon: CircleX, cls: "text-nogo", label: "Missing" },
} as const;

export function CompliancePanel() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const templates = useQuery(complianceTemplatesQuery);
  const agents = useQuery(dashboardQuery).data?.agents ?? [];
  const template = search.template ?? templates.data?.templates[0]?.id;
  const agent = search.agent ?? agents[0]?.agent;
  const report = useQuery({ ...complianceQuery(template ?? "", agent ?? ""), enabled: !!template && !!agent });
  const set = (patch: { template?: string; agent?: string }) => navigate({ search: (s) => ({ ...s, ...patch }), replace: true });
  if (templates.isPending) return <LoadingRows />;
  if (templates.isError) return <ErrorState error={templates.error} retry={templates.refetch} />;
  return (
    <div className="space-y-4">
      {/* Step 2f R4: one honest line, never "certified"; the backend's full notice is in the tooltip */}
      <p className="inline-flex rounded-md border border-wait px-2 py-1 text-xs font-medium text-wait" title={templates.data.notice}>
        Evidence template · not a certification</p>
      <div className="flex flex-wrap items-center gap-2">
        <Select value={template} onValueChange={(t) => set({ template: t })}>
          <SelectTrigger className="w-80" aria-label="Framework"><SelectValue /></SelectTrigger>
          <SelectContent>{templates.data.templates.map((t) => <SelectItem key={t.id} value={t.id}>{t.title}</SelectItem>)}</SelectContent>
        </Select>
        <Select value={agent} onValueChange={(a) => set({ agent: a })}>
          <SelectTrigger className="w-48" aria-label="Agent"><SelectValue placeholder="Agent" /></SelectTrigger>
          <SelectContent>{agents.map((a) => <SelectItem key={a.agent} value={a.agent}>{a.agent}</SelectItem>)}</SelectContent>
        </Select>
        {template && agent && <div className="ml-auto flex gap-1">
          <Button size="sm" variant="outline" asChild><a href={`/api/compliance/templates/${template}/agents/${agent}/export?format=html`} target="_blank" rel="noreferrer"><Download /> Printable</a></Button>
          <Button size="sm" variant="outline" asChild><a href={`/api/compliance/templates/${template}/agents/${agent}/export?format=json`}><Download /> JSON</a></Button>
        </div>}
      </div>
      {report.isPending ? <LoadingRows /> : report.isError ? (<LoadError error={report.error} retry={report.refetch} denied="Needs the auditor, CISO, release owner or head of engineering role." />) : (
        <>
          <p className="flex flex-wrap gap-3 text-sm">
            {(["present", "partial", "missing"] as const).map((s) => <span key={s} className={STATUS[s].cls}>{report.data.counts[s] ?? 0} {STATUS[s].label.toLowerCase()}</span>)}
          </p>
          <ul className="space-y-3">
            {report.data.items.map((i) => {
              const S = STATUS[i.status as keyof typeof STATUS] ?? STATUS.missing;
              return (
                <li key={i.ref} className="rounded-lg border p-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <S.icon className={cn("size-4", S.cls)} aria-hidden /><span className="font-mono text-xs text-muted-foreground">{i.ref}</span>
                    <span className="font-medium">{i.heading}</span><span className={cn("ml-auto text-sm", S.cls)}>{S.label}</span>
                  </div>
                  <ul className="mt-2 space-y-1 text-sm">
                    {i.evidence.map((e) => {
                      const E = STATUS[e.status as keyof typeof STATUS] ?? STATUS.missing;
                      return (
                        <li key={e.id} className="flex flex-wrap items-baseline gap-2">
                          <E.icon className={cn("size-3.5 shrink-0 self-center", E.cls)} aria-label={E.label} />
                          <span>{e.label}</span><span className="text-muted-foreground">{e.found}</span>
                          {e.link && <a href={e.link} className="text-xs underline">open</a>}
                        </li>
                      );
                    })}
                  </ul>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </div>
  );
}
