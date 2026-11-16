// Setup step 1, Source (UX §5.1): a local path or a GitHub link, read-only, committed files
// only. W2 (understand) extends this step: no-repo endpoints and traces (C3, C6), requirement docs (C4).
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { CheckCircle2, Circle, Cloud, FolderGit2, Globe, Loader2, Lock, Plug } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import type { JobOut } from "@/api/gen/types.gen";
import { errorText, pathCheckQuery, sourcesQuery, useConnectAgent } from "@/api/queries";
import { ErrorState } from "@/components/states";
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

export function SourceForm() {
  const src = useQuery(sourcesQuery);
  const connect = useConnectAgent();
  const navigate = useNavigate();
  const [kind, setKind] = useState<"local" | "github" | "endpoint" | "platform">("local");
  const [typed, setTyped] = useState("");
  const [path, setPath] = useState("");
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [custom, setCustom] = useState(false);
  const [talk, setTalk] = useState({ port: "8000", health: "/health", path: "/chat", message: "message", reply: "reply",
    session: "conversation_id", userHeader: "", dbEnv: "DB_PATH", dbFile: "app.db", records: true });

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
        <button type="button" className="text-sm text-muted-foreground hover:text-foreground" aria-expanded={custom} onClick={() => setCustom((c) => !c)}>
          <span className="font-mono text-xs">POST {talk.path}</span> · port {talk.port} · {custom ? "hide" : "change"}
        </button>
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

/** The connect job, stage by stage (fetch, build, one sandboxed conversation). */
export function ConnectProgress({ job }: { job: JobOut | undefined }) {
  const at = job ? STAGES.findIndex(([s]) => s === job.state) : -1;
  const done = job?.state === "completed";
  return (
    <div className="space-y-3" aria-live="polite">
      <ol className="space-y-2">
        {STAGES.map(([s, label], i) => {
          const reached = done || (at >= 0 && i < at);
          const current = !done && i === at;
          return (
            <li key={s} className="flex items-center gap-2 text-sm">
              {reached ? <CheckCircle2 className="size-4 text-go" aria-hidden /> : current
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

function Tip({ text, children }: { text: string; children: React.ReactElement }) {
  return <Tooltip><TooltipTrigger asChild>{children}</TooltipTrigger><TooltipContent>{text}</TooltipContent></Tooltip>;
}
