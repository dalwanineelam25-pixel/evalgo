// Privacy and the data lifecycle (UX §13.3; Arch §14.2): redaction, retention, deletion.
// Persona: CISO. Job: decide what's redacted and how long things are kept; delete on request, with a preview.
import { useQuery } from "@tanstack/react-query";
import { Lock, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { DeleteIn } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { dashboardQuery, privacyQuery, useCan, useDelete, usePreviewDelete, useSavePrivacy } from "@/api/org";
import { LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { LoadError } from "./bits";

const fail = (e: unknown) => toast.error(`Not saved: ${errorText(e)}`);
type Cls = string;

export function PrivacySection() {
  const q = useQuery(privacyQuery);
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Needs the CISO or head of engineering role." />;
  return <PrivacyForm key={q.data.version} />;
}

function PrivacyForm() {
  const v = useQuery(privacyQuery).data!;
  const save = useSavePrivacy();
  const [redact, setRedact] = useState(v.redact);
  const [retention, setRetention] = useState(v.retention);
  const changed = JSON.stringify([redact.sort(), retention]) !== JSON.stringify([[...v.redact].sort(), v.retention]);
  return (
    <div className="space-y-8">
      <ul className="space-y-1 text-sm">
        <li className="flex flex-wrap items-center gap-2"><Badge variant="outline">Leaves this machine</Badge>{v.leaves_this_machine}</li>
        <li className="flex flex-wrap items-center gap-2"><Badge variant="outline">Product telemetry</Badge>{v.product_telemetry}</li>
        <li className="flex flex-wrap items-center gap-2"><Badge variant="outline">Always kept</Badge>{v.kept_always.join(" · ")}</li>
      </ul>

      <section className="space-y-2">
        <h2 className="font-semibold">Redact</h2>
        <ul className="space-y-1.5">
          {Object.entries(v.detectors).map(([k, label]) => {
            const locked = v.always_on.includes(k);
            return (
              <li key={k} className="flex items-center gap-2 text-sm">
                <Checkbox id={`r-${k}`} checked={locked || redact.includes(k)} disabled={locked}
                          onCheckedChange={(c) => setRedact(c ? [...redact, k] : redact.filter((x) => x !== k))} />
                <Label htmlFor={`r-${k}`} className="font-normal">{label}</Label>
                {locked && <Lock className="size-3.5 text-muted-foreground" aria-label="Always on" />}
              </li>
            );
          })}
        </ul>
        <p className="text-xs text-muted-foreground">Applied to notifications, webhooks and the activity log</p>
      </section>

      <section className="space-y-2">
        <h2 className="font-semibold">Keep for</h2>
        <ul className="space-y-2">
          {Object.entries(v.classes).map(([k, label]) => (
            <li key={k} className="flex flex-wrap items-center gap-2 text-sm">
              <span className="w-64">{label}</span>
              <Input type="number" min={1} max={3650} className="h-8 w-24" aria-label={`Days to keep ${label}`}
                     value={retention[k] ?? ""} placeholder="always"
                     onChange={(e) => setRetention({ ...retention, [k]: e.target.value ? Number(e.target.value) : null })} />
              <span className="text-muted-foreground">days</span>
              {v.would_remove[k]?.count > 0 && <Badge variant="outline" className="border-wait text-wait">{v.would_remove[k].count} past it</Badge>}
            </li>
          ))}
        </ul>
        {changed && <Button size="sm" disabled={save.isPending} onClick={() => save.mutate({ redact, retention }, { onSuccess: () => toast.success("Saved"), onError: fail })}>Save</Button>}
      </section>

      <DeleteData classes={v.classes} />
    </div>
  );
}

function DeleteData({ classes }: { classes: Record<string, string> }) {
  const can = useCan("data.delete");
  const agents = useQuery({ ...dashboardQuery, enabled: can }).data?.agents ?? [];
  const preview = usePreviewDelete();
  const del = useDelete();
  const [open, setOpen] = useState(false);
  const [agent, setAgent] = useState<string>("retention");
  const [picked, setPicked] = useState<Cls[]>(["test_conversations"]);
  const [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState("");
  if (!can) return null;
  const body = (): DeleteIn => ({ agent: agent === "retention" ? null : agent, classes: picked, reason, confirm });
  const total = preview.data ? Object.values(preview.data).reduce((n, x) => n + x.count, 0) : null;
  return (
    <section className="space-y-2">
      <h2 className="font-semibold">Delete data</h2>
      <Button variant="outline" size="sm" onClick={() => { setOpen(true); preview.reset(); setConfirm(""); }}><Trash2 /> Delete data…</Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader><DialogTitle>Delete data</DialogTitle><DialogDescription>Content is replaced by a record of who removed it, when and why. Can't be undone.</DialogDescription></DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1"><Label htmlFor="del-agent">What</Label>
              <Select value={agent} onValueChange={(a) => { setAgent(a); preview.reset(); }}>
                <SelectTrigger id="del-agent"><SelectValue /></SelectTrigger>
                <SelectContent><SelectItem value="retention">Everything past its keep-for</SelectItem>{agents.map((a) => <SelectItem key={a.agent} value={a.agent}>All of {a.agent}</SelectItem>)}</SelectContent>
              </Select></div>
            <ul className="space-y-1">
              {Object.entries(classes).map(([k, label]) => (
                <li key={k} className="flex items-center gap-2 text-sm">
                  <Checkbox id={`d-${k}`} checked={picked.includes(k as Cls)} onCheckedChange={(c) => { setPicked(c ? [...picked, k as Cls] : picked.filter((x) => x !== k)); preview.reset(); }} />
                  <Label htmlFor={`d-${k}`} className="font-normal">{label}</Label>
                  {preview.data?.[k] && <span className="text-muted-foreground">· {preview.data[k].count}</span>}
                </li>
              ))}
            </ul>
            <div className="space-y-1"><Label htmlFor="del-why">Why</Label><Input id="del-why" value={reason} onChange={(e) => setReason(e.target.value)} /></div>
            {preview.data && (
              <div className="space-y-1"><Label htmlFor="del-confirm">Type {agent} to delete {total}</Label>
                <Input id="del-confirm" value={confirm} onChange={(e) => setConfirm(e.target.value)} /></div>
            )}
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
            {!preview.data ? (
              <Button disabled={!picked.length || reason.trim().length < 3 || preview.isPending} onClick={() => preview.mutate(body(), { onError: fail })}>Show what would go</Button>
            ) : (
              <Button variant="destructive" disabled={confirm !== agent || !total || del.isPending} onClick={() => del.mutate(body(), {
                onSuccess: (r) => { toast.success(`Removed ${Object.values(r.removed).reduce((a, b) => a + b, 0)}`); setOpen(false); }, onError: fail,
              })}>Delete {total}</Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
