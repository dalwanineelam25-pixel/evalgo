// No repository: connect an HTTP endpoint or import OTLP traces (UX §5 "No repo path", §5.1;
// tracker C3), with the connection test and what it can't prove (C6). Persona: engineer.
// Local build: endpoints on this machine only, holding test data (AGENTS.md rule 10).
import { useQuery } from "@tanstack/react-query";
import { CircleCheck, CircleX, FileUp, PlugZap, ShieldAlert } from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import type { BlackBoxEndpointIn, ConnectionTest } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { connectionQuery, useConnectEndpoint, useImportTraces, useTestEndpoint } from "@/api/understand";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

const NAME = /^[a-z][a-z0-9-]{1,38}[a-z0-9]$/;

export function EndpointSource({ name, title, onConnected }: { name: string; title: string; onConnected?: (agent: string) => void }) {
  const [url, setUrl] = useState("http://host.docker.internal:8000");
  const [chat, setChat] = useState({ path: "/chat", message_field: "message", reply_field: "reply", session_field: "conversation_id" });
  const [health, setHealth] = useState("/health");
  const [userHeader, setUserHeader] = useState("");
  const [testData, setTestData] = useState(false);
  const [result, setResult] = useState<ConnectionTest | null>(null);
  const test = useTestEndpoint();
  const connect = useConnectEndpoint();
  const body: BlackBoxEndpointIn = { name, title, url, health: health || null, chat: { ...chat, session_field: chat.session_field || null },
                                     user_header: userHeader || null, test_data_only: testData };
  const ready = NAME.test(name) && title.trim().length > 0 && testData && /^https?:\/\//.test(url);
  const field = (id: keyof typeof chat, label: string) => (
    <div className="space-y-1">
      <Label htmlFor={`ep-${id}`} className="text-xs">{label}</Label>
      <Input id={`ep-${id}`} value={chat[id]} onChange={(e) => setChat({ ...chat, [id]: e.target.value })} className="h-8 font-mono text-xs" />
    </div>
  );
  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <Label htmlFor="ep-url">Address</Label>
        <Input id="ep-url" value={url} onChange={(e) => { setUrl(e.target.value); setResult(null); }} className="font-mono" />
      </div>
      <div className="grid gap-3 sm:grid-cols-3">
        {field("path", "Chat path")}
        {field("message_field", "Message field")}
        {field("reply_field", "Reply field")}
        {field("session_field", "Conversation field")}
        <div className="space-y-1">
          <Label htmlFor="ep-health" className="text-xs">Health path</Label>
          <Input id="ep-health" value={health} onChange={(e) => setHealth(e.target.value)} className="h-8 font-mono text-xs" />
        </div>
        <div className="space-y-1">
          <Label htmlFor="ep-user" className="text-xs">User header</Label>
          <Input id="ep-user" value={userHeader} placeholder="optional" onChange={(e) => setUserHeader(e.target.value)} className="h-8 font-mono text-xs" />
        </div>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <Checkbox checked={testData} onCheckedChange={(v) => setTestData(v === true)} /> Test data only
      </label>
      {result && <TestResult r={result} />}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" disabled={!ready || test.isPending} onClick={() => test.mutate(body, {
          onSuccess: setResult, onError: (e) => toast.error(errorText(e)),
        })}><PlugZap /> Test connection</Button>
        <Button disabled={!ready || !result?.ok || connect.isPending} onClick={() => connect.mutate(body, {
          onSuccess: () => { toast.success(`${name} connected as a black box`); onConnected?.(name); },
          onError: (e) => toast.error(errorText(e)),
        })}>Connect endpoint</Button>
      </div>
    </div>
  );
}

function TestResult({ r }: { r: ConnectionTest }) {
  return (
    <div className="space-y-2 rounded-md border p-3 text-sm">
      <ul className="space-y-1">
        {r.steps.map((s) => (
          <li key={s.step} className="flex items-center gap-2">
            {s.ok ? <CircleCheck className="size-4 text-go" /> : <CircleX className="size-4 text-nogo" />}
            <span>{s.step}</span><span className="text-muted-foreground">{s.detail}</span>
          </li>
        ))}
      </ul>
      <Limits items={asLimits(r.limits as { label: string; detail: string }[] | undefined, r.limitations)} />
    </div>
  );
}

/** Each limitation as a short label; the sentence is its tooltip. */
function Limits({ items }: { items: { label: string; detail: string }[] }) {
  return (
    <ul className="flex flex-wrap gap-1.5" aria-label="What this connection can't prove">
      {items.map((l) => (
        <li key={l.detail}>
          <Tooltip>
            <TooltipTrigger asChild>
              <Badge variant="outline" tabIndex={0} className="gap-1 text-wait"><ShieldAlert className="size-3" />{l.label}</Badge>
            </TooltipTrigger>
            <TooltipContent className="max-w-72">{l.detail}</TooltipContent>
          </Tooltip>
        </li>
      ))}
    </ul>
  );
}

const asLimits = (labelled: { label: string; detail: string }[] | undefined, plain: string[]) =>
  labelled && labelled.length ? labelled : plain.map((d) => ({ label: d.split(/[:;]/)[0].slice(0, 28), detail: d }));

export function TraceImport({ name, title, onConnected }: { name: string; title?: string; onConnected?: (agent: string) => void }) {
  const run = useImportTraces(name);
  const input = useRef<HTMLInputElement>(null);
  const pick = async (f: File | undefined) => {
    if (!f) return;
    if (f.size > 20_000_000) { toast.error("The file is larger than 20 MB"); return; }
    run.mutate({ name: f.name, content: await f.text(), title: title || undefined }, {
      onSuccess: (c) => { toast.success(`${String(c.traces?.at(-1)?.spans ?? 0)} spans read`); onConnected?.(name); },
      onError: (e) => toast.error(errorText(e)),
    });
    if (input.current) input.current.value = "";
  };
  return (
    <>
      <input ref={input} type="file" accept=".json,.jsonl,.ndjson,application/json" hidden onChange={(e) => pick(e.target.files?.[0])} />
      <Button variant="outline" disabled={!NAME.test(name) || run.isPending} onClick={() => input.current?.click()}>
        <FileUp /> Import OTLP traces
      </Button>
    </>
  );
}

/** What this agent's connection can and can't prove (C6): for the agent's overview. */
export function ConnectionLimits({ agent }: { agent: string }) {
  const q = useQuery(connectionQuery(agent));
  if (q.isPending) return <LoadingRows rows={1} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const c = q.data;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Badge variant="outline" className={c.kind === "endpoint" || c.kind === "traces" ? "text-wait" : ""}>{c.kind}</Badge>
        {c.coverage && <span className="text-xs text-muted-foreground">{c.coverage}</span>}
        {c.test && <span className="inline-flex items-center gap-1 text-xs">{c.test.ok ? <CircleCheck className="size-3.5 text-go" /> : <CircleX className="size-3.5 text-nogo" />}tested</span>}
      </div>
      <Limits items={asLimits(c.limits, c.limitations)} />
      {(c.traces ?? []).length > 0 && (
        <ul className="divide-y rounded-md border text-xs">
          {(c.traces ?? []).map((t) => (
            <li key={String(t.id)} className="flex flex-wrap gap-2 px-3 py-1.5">
              <span className="font-mono">{String(t.name)}</span>
              <span className="tabular-nums text-muted-foreground">{String(t.spans)} spans · {Object.keys((t.tools as object) ?? {}).length} tools</span>
              {Array.isArray(t.leaks) && t.leaks.length > 0 && <Badge variant="outline" className="text-nogo">{t.leaks.length} leaks</Badge>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
