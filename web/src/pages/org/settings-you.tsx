// You: where your own notifications go, and read-only API tokens for your scripts (UX §12, §13.4).
// Persona: anyone signed in. Jobs: get reminders where I look; read EvalGo's REST API from a script.
import { useQuery } from "@tanstack/react-query";
import { KeyRound, Plus } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorText } from "@/api/queries";
import { meQuery, myPrefQuery, myTokensQuery, useNewToken, useRevokeToken, useSetMyPref } from "@/api/org";
import { Ago } from "@/components/decision";
import { CopyText, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { LoadError } from "./bits";

const fail = (e: unknown) => toast.error(`Not saved: ${errorText(e)}`);

export function YouSection() {
  const me = useQuery(meQuery).data;
  return (
    <div className="space-y-8">
      <Notifications key={me?.name} />
      {me?.mode === "accounts" ? <Tokens /> : (
        <section className="space-y-1"><h2 className="font-semibold">API tokens</h2><p className="text-sm text-muted-foreground">Need sign-in to be on</p></section>
      )}
    </div>
  );
}

function Notifications() {
  const q = useQuery(myPrefQuery);
  const save = useSetMyPref();
  const [kind, setKind] = useState<string | null>(null);
  const [target, setTarget] = useState<string | null>(null);
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Not for your role." />;
  const k = kind ?? q.data.kind;
  const t = target ?? q.data.target;
  return (
    <section className="space-y-2">
      <h2 className="font-semibold">Your notifications</h2>
      <div className="flex flex-wrap items-end gap-2">
        <div className="space-y-1"><Label htmlFor="pref-kind" className="text-xs">To</Label>
          <Select value={k} onValueChange={(v) => { setKind(v); if (v === "email") setTarget(q.data.kind === "email" ? q.data.target : ""); }}>
            <SelectTrigger id="pref-kind" className="h-8 w-48"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="email">Email (local folder)</SelectItem>
              <SelectItem value="slack">Slack-shaped (local URL)</SelectItem>
              <SelectItem value="none">Only in the Inbox</SelectItem>
            </SelectContent>
          </Select></div>
        {k !== "none" && <div className="space-y-1"><Label htmlFor="pref-target" className="text-xs">{k === "email" ? "Address" : "URL"}</Label>
          <Input id="pref-target" className="h-8 w-72" value={t} onChange={(e) => setTarget(e.target.value)} /></div>}
        <Button size="sm" disabled={save.isPending} onClick={() => save.mutate({ kind: k as "email", target: k === "none" ? "" : t },
          { onSuccess: () => toast.success("Saved"), onError: fail })}>Save</Button>
      </div>
      <p className="text-xs text-muted-foreground">Assignments and mentions at once; reminders bundled hourly</p>
    </section>
  );
}

function Tokens() {
  const q = useQuery(myTokensQuery);
  const create = useNewToken();
  const revoke = useRevokeToken();
  const [label, setLabel] = useState("");
  const [shown, setShown] = useState<string | null>(null);
  return (
    <section className="space-y-2">
      <h2 className="font-semibold">API tokens</h2>
      <p className="text-xs text-muted-foreground">Read only · <code>Authorization: Bearer …</code></p>
      <form className="flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); create.mutate(label || "script", {
        onSuccess: (r) => { setShown(r.token); setLabel(""); }, onError: fail }); }}>
        <div className="space-y-1"><Label htmlFor="tok-label" className="text-xs">Label</Label>
          <Input id="tok-label" className="h-8 w-56" value={label} onChange={(e) => setLabel(e.target.value)} /></div>
        <Button size="sm" variant="outline" disabled={create.isPending}><Plus /> New token</Button>
      </form>
      {shown && <div className="space-y-1"><p className="text-sm font-medium">Shown once</p><CopyText text={shown} /></div>}
      {q.isError ? <LoadError error={q.error} retry={q.refetch} denied="Not for your role." /> : (
        <ul className="divide-y rounded-lg border">
          {(q.data ?? []).map((tk) => (
            <li key={tk.id} className="flex items-center gap-2 px-3 py-2 text-sm">
              <KeyRound className="size-4 text-muted-foreground" aria-hidden /><span className="font-medium">{tk.label}</span>
              <span className="text-xs text-muted-foreground">made <Ago at={tk.created_at} />{tk.last_used ? <> · used <Ago at={tk.last_used} /></> : " · never used"}</span>
              {tk.revoked_at ? <span className="ml-auto text-xs text-muted-foreground">revoked</span>
                : <Button size="sm" variant="ghost" className="ml-auto" onClick={() => revoke.mutate(tk.id, { onError: fail })}>Revoke</Button>}
            </li>
          ))}
          {q.data?.length === 0 && <li className="px-3 py-2 text-sm text-muted-foreground">None</li>}
        </ul>
      )}
    </section>
  );
}
