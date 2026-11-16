// Setup step 1, Source (UX §5.1): a local path or a GitHub link, read-only, committed files
// only. W2 (understand) extends this step: no-repo endpoints and traces (C3, C6), requirement docs (C4).
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { Link } from "@tanstack/react-router";
import { CheckCircle2, Circle, CircleX, Cloud, FolderGit2, Globe, Loader2, Lock, Plug } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import type { JobOut } from "@/api/gen/types.gen";
import { errorText, pathCheckQuery, sourcesQuery, useConnectAgent } from "@/api/queries";
import { contractQuery, gatewayModelsQuery } from "@/api/ux";
import { ErrorState, LoadingRows } from "@/components/states";
import { EndpointSource, PlatformSource, RequirementDocs, TraceImport } from "@/components/understand";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { showRepoSuggestions } from "./suggestions";

const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
const TALK = [["port", "Port"], ["health", "Health path"], ["path", "Chat path"], ["message", "Message field"],
  ["reply", "Reply field"], ["session", "Conversation field"], ["userHeader", "User header"],
  ["dbEnv", "Database setting"], ["dbFile", "Database file"]] as const;

type Talk = { port: string; health: string; path: string; message: string; reply: string; session: string;
  userHeader: string; dbEnv: string; dbFile: string; records: boolean };
const DEFAULT_TALK: Talk = { port: "8000", health: "/health", path: "/chat", message: "message", reply: "reply",
  session: "conversation_id", userHeader: "", dbEnv: "DB_PATH", dbFile: "app.db", records: true };

/** Add agent's form. `from`: an agent tried before; its settings come back, so a retry keeps them (S2). */
export function SourceForm({ from }: { from?: string } = {}) {
  const src = useQuery(sourcesQuery);
  const prior = useQuery({ ...contractQuery(from ?? ""), enabled: !!from });
  const models = useQuery(gatewayModelsQuery).data ?? [];
  const connect = useConnectAgent();
  const navigate = useNavigate();
  const [kind, setKind] = useState<"local" | "github" | "endpoint" | "platform">("local");
  const [typed, setTyped] = useState("");
  const [path, setPath] = useState("");
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [custom, setCustom] = useState(false);
  const [talk, setTalk] = useState<Talk>(DEFAULT_TALK);

  useEffect(() => {   // an earlier attempt's settings, once
    const c = prior.data;
    if (!c) return;
    if (c.source_kind === "GitHub") { setKind("github"); setUrl(c.origin ?? ""); } else if (c.origin) setTyped(c.origin);
    setName(c.agent);
    setTitle(c.title === c.agent ? "" : c.title);
    setTalk({ port: String(c.port), health: c.health ?? "", path: c.path, message: c.message_field, reply: c.reply_field,
      session: c.session_field ?? "", userHeader: c.user_header ?? "", dbEnv: c.state_db?.env ?? "DB_PATH",
      dbFile: c.state_db?.file ?? "app.db", records: !!c.state_db });
    setCustom(!!c.test && !c.test.ok);
  }, [prior.data]);

  useEffect(() => { const t = setTimeout(() => setPath(typed.trim()), 400); return () => clearTimeout(t); }, [typed]);
  const check = useQuery({ ...pathCheckQuery(path), enabled: kind === "local" && path.length > 1 });
  useEffect(() => { if (check.data?.ok && check.data.repo && !name) setName(slug(check.data.repo.folder)); }, [check.data]);  // eslint-disable-line react-hooks/exhaustive-deps
  const ready = !!name && (kind === "local" ? !!check.data?.ok : /^https:\/\/github\.com\/[^/]+\/[^/]+/.test(url));

  const submit = () => connect.mutate({
    name, title: title || name, source: kind === "github" ? "github" : "local", path: kind === "local" ? path : null, url: kind === "github" ? url : null,
    port: Number(talk.port), health: talk.health || null,
    chat: { path: talk.path, message_field: talk.message, reply_field: talk.reply, session_field: talk.session || null },
    user_header: talk.userHeader || null, state_db: talk.records ? { env: talk.dbEnv, file: talk.dbFile } : null, env: {},
  }, {
    onSuccess: () => navigate({ to: "/agents/$name/setup", params: { name }, search: { step: "source" } }),
    onError: (e) => toast.error(`Not connected: ${errorText(e)}`),
  });

  const repo = check.data?.repo;
  return (
    <form className="space-y-5" onSubmit={(e) => { e.preventDefault(); if (ready) submit(); }}>
      <Tabs value={kind} onValueChange={(k) => setKind(k as typeof kind)}>
        <TabsList>
          <TabsTrigger value="local"><FolderGit2 /> Local folder</TabsTrigger>
          <TabsTrigger value="github"><Globe /> GitHub link</TabsTrigger>
          <TabsTrigger value="platform"><Cloud /> Agent platform</TabsTrigger>
          <TabsTrigger value="endpoint"><Plug /> HTTP endpoint</TabsTrigger>
        </TabsList>
      </Tabs>
      {kind === "endpoint" || kind === "platform" ? null : kind === "local" ? (
        <div className="space-y-2">
          <Label htmlFor="repo-path">Repository path</Label>
          <Input id="repo-path" autoFocus placeholder="~/Documents/Code/my-agent" value={typed}
                 onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} className="font-mono text-sm" />
          <div aria-live="polite" className="min-h-5 text-xs">
            {path.length > 1 && (check.isPending ? <span className="text-muted-foreground">Checking…</span>
              : check.data && !check.data.ok ? <span className="text-nogo">{check.data.reason}</span>
              : repo && (
                <span className="flex flex-wrap gap-x-3 gap-y-0.5">
                  <span className="text-go">Git repository · “{repo.last_commit}”</span>
                  {!repo.has_dockerfile && <span className="text-wait">No Dockerfile</span>}
                  {repo.uncommitted_changes && <Tip text="Only the last commit is read"><span className="text-wait">Uncommitted changes</span></Tip>}
                  {repo.connected_as && <span className="text-muted-foreground">Connected as {repo.connected_as}</span>}
                </span>
              ))}
          </div>
          {src.isError ? <ErrorState error={src.error} retry={src.refetch} /> : src.data && src.data.suggestions.length > 0 && showRepoSuggestions(typed, path, { pending: check.isFetching, ok: check.data?.ok }) && (
            <ul className="max-h-56 divide-y overflow-y-auto rounded-md border" aria-label="Repositories on this computer">
              {src.data.suggestions.map((r) => (
                <li key={r.path}>
                  <button type="button" className="flex w-full items-center gap-3 px-3 py-2 text-left hover:bg-muted/50"
                          onClick={() => { setTyped(r.path); setPath(r.path); if (!name) setName(slug(r.folder)); }}>
                    <FolderGit2 className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                    <span className="min-w-0 flex-1"><span className="font-medium">{r.folder}</span>
                      <span className="block truncate text-xs text-muted-foreground">{r.last_commit ?? "No commits"}</span></span>
                    {!r.has_dockerfile && <span className="text-xs text-wait">No Dockerfile</span>}
                    {r.connected_as && <span className="text-xs text-muted-foreground">Connected</span>}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <div className="space-y-2">
          <Label htmlFor="gh-url">Public GitHub repository</Label>
          <Input id="gh-url" autoFocus placeholder="https://github.com/owner/my-agent" value={url} autoComplete="off"
                 onChange={(e) => { setUrl(e.target.value); if (!name) setName(slug(e.target.value.split("/").pop() ?? "")); }} />
        </div>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="agent-name">Name</Label>
          <Input id="agent-name" value={name} onChange={(e) => setName(slug(e.target.value))} placeholder="my-agent" autoComplete="off" />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="agent-title">What it does</Label>
          <Input id="agent-title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Answers billing questions" autoComplete="off" />
        </div>
      </div>
      <RequirementDocs agent={name} />
      {kind === "endpoint" && (
        <div className="space-y-3">
          <EndpointSource name={name} title={title || name} onConnected={(n) => navigate({ to: "/agents/$name", params: { name: n } })} />
          <TraceImport name={name} title={title || name} onConnected={(n) => navigate({ to: "/agents/$name", params: { name: n } })} />
        </div>
      )}
      {kind === "platform" && (
        <PlatformSource name={name} title={title || name} onConnected={(n) => navigate({ to: "/agents/$name", params: { name: n } })} />
      )}
      {kind !== "endpoint" && kind !== "platform" && <div className="space-y-2">
        <CallSummary talk={talk} models={models} editing={custom} onEdit={() => setCustom((c) => !c)} />
        {custom && (
          <div className="grid gap-3 rounded-md border p-3 sm:grid-cols-3">
            {TALK.map(([k, label]) => (
              <div key={k} className="space-y-1">
                <Label htmlFor={`talk-${k}`} className="text-xs">{label}</Label>
                <Input id={`talk-${k}`} value={talk[k]} autoComplete="off" className="h-8 font-mono text-xs"
                       disabled={!talk.records && (k === "dbEnv" || k === "dbFile")}
                       onChange={(e) => setTalk((t) => ({ ...t, [k]: e.target.value }))} />
              </div>
            ))}
            <label className="flex items-center gap-2 text-sm sm:col-span-3">
              <input type="checkbox" checked={talk.records} onChange={(e) => setTalk((t) => ({ ...t, records: e.target.checked }))} />
              Keeps records in SQLite
            </label>
          </div>
        )}
      </div>}
      {kind !== "endpoint" && kind !== "platform" && (
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" disabled={!ready || connect.isPending}>{connect.isPending ? "Connecting…" : "Connect"}</Button>
          <Tip text="EvalGo reads the last commit only, never .env, keys or credentials, and sends nothing to a model until you agree to exactly what it sends.">
            <span tabIndex={0} className="inline-flex items-center gap-1 text-xs text-muted-foreground"><Lock className="size-3.5" />Read-only · nothing sent</span>
          </Tip>
        </div>
      )}
    </form>
  );
}

const STAGES = [["fetching", "Fetch the code"], ["building", "Build"], ["checking", "Test conversation"], ["completed", "Connected"]] as const;

/** The connect job, stage by stage (fetch, build, one sandboxed conversation). `testOk` false marks the
 *  test conversation failed, though the job finished (new-user test B4: it showed ✓ while it had failed). */
export function ConnectProgress({ job, testOk }: { job: JobOut | undefined; testOk?: boolean | null }) {
  const at = job ? STAGES.findIndex(([s]) => s === job.state) : -1;
  const done = job?.state === "completed";
  return (
    <div className="space-y-3" aria-live="polite">
      <ol className="space-y-2">
        {STAGES.map(([s, label], i) => {
          const reached = done || (at >= 0 && i < at);
          const current = !done && i === at;
          const failed = done && s === "checking" && testOk === false;
          return (
            <li key={s} className="flex items-center gap-2 text-sm">
              {failed ? <CircleX className="size-4 text-nogo" aria-label="Failed" /> : reached ? <CheckCircle2 className="size-4 text-go" aria-hidden /> : current
                ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Circle className="size-4 text-muted-foreground" aria-hidden />}
              <span className={cn(!reached && !current && "text-muted-foreground")}>{label}</span>
            </li>
          );
        })}
      </ol>
      {job?.state === "queued" && <p className="text-sm text-muted-foreground">Queued{job.position ? ` · #${job.position}` : ""}</p>}
    </div>
  );
}

type CallView = { port: string; path: string; message: string; reply: string; session: string; userHeader: string;
  dbEnv: string; records: boolean };

/** How EvalGo will call the agent, always visible (new-user test B4: it hid behind "change"). */
export function CallSummary({ talk, models, editing, onEdit, sent }: {
  talk: CallView; models: string[]; editing?: boolean; onEdit?: () => void; sent?: string;
}) {
  const body = JSON.stringify({ [talk.message || "message"]: sent ?? "…", ...(talk.session ? { [talk.session]: "…" } : {}) });
  return (
    <section className="space-y-1.5 rounded-md border px-3 py-2" aria-label="How EvalGo calls your agent">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-medium text-muted-foreground">How EvalGo calls it</h3>
        {onEdit && <button type="button" aria-expanded={editing} onClick={onEdit}
                           className="text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline">{editing ? "Hide" : "Change"}</button>}
      </div>
      <dl className="grid grid-cols-[4.5rem_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
        <dt className="text-muted-foreground">Chat</dt>
        <dd className="break-all font-mono">POST :{talk.port}{talk.path} {body} → "{talk.reply}"</dd>
        <dt className="text-muted-foreground">Model</dt>
        <dd>{models.length ? <Tip text="Any other model name is refused"><span tabIndex={0} className="font-mono">{models.join(" · ")}</span></Tip>
          : <span className="text-muted-foreground">?</span>}</dd>
        <dt className="text-muted-foreground">User</dt>
        <dd>{talk.userHeader ? <><span className="font-mono">{talk.userHeader}</span> header</> : "None"}</dd>
        <dt className="text-muted-foreground">Records</dt>
        <dd>{talk.records ? <>SQLite at <span className="font-mono">{talk.dbEnv}</span></> : "None"}</dd>
      </dl>
    </section>
  );
}

/** After connecting: whether the test conversation worked, what EvalGo sent, and the way back to fix it. */
export function ConnectResult({ agent }: { agent: string }) {
  const c = useQuery(contractQuery(agent));
  if (c.isPending) return <LoadingRows rows={1} />;
  if (c.isError) return null;   // a lab agent or an endpoint: no chat settings to show here
  const d = c.data;
  const t = d.test;
  const talk: CallView = { port: String(d.port), path: d.path, message: d.message_field, reply: d.reply_field,
    session: d.session_field ?? "", userHeader: d.user_header ?? "", dbEnv: d.state_db?.env ?? "", records: !!d.state_db };
  return (
    <div className="space-y-3">
      {t && !t.ok && (
        <div role="alert" className="space-y-2 rounded-lg border border-nogo/40 p-3">
          <p className="flex items-center gap-2 text-sm font-medium"><CircleX className="size-4 text-nogo" aria-hidden />Test conversation failed</p>
          <p className="text-sm text-muted-foreground">{t.detail}</p>
          <Button asChild size="sm"><Link to="/agents/new" search={{ from: agent }}>Change how EvalGo calls it</Link></Button>
        </div>
      )}
      <CallSummary talk={talk} models={d.models} sent={t?.sent[0]} />
    </div>
  );
}

function Tip({ text, children }: { text: string; children: React.ReactElement }) {
  return <Tooltip><TooltipTrigger asChild>{children}</TooltipTrigger><TooltipContent>{text}</TooltipContent></Tooltip>;
}
