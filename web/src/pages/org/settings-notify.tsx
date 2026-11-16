// Notifications and webhooks (UX §9.4, §12, §13.4): local destinations only, signed webhooks,
// a delivery log, and the local test sink. Persona: head of engineering.
import { useQuery } from "@tanstack/react-query";
import { Bell, Plus, Send, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { ChannelIn } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { notificationsQuery, useAddChannel, useRemoveChannel, useTestChannel } from "@/api/org";
import { Ago } from "@/components/decision";
import { CopyText, EmptyState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";
import { LoadError } from "./bits";

const fail = (e: unknown) => toast.error(`Not saved: ${errorText(e)}`);
const KINDS: Record<ChannelIn["kind"], { label: string; placeholder: string }> = {
  webhook: { label: "Webhook", placeholder: "http://127.0.0.1:8080/api/notify/sink/my-hook" },
  slack: { label: "Slack-shaped (local)", placeholder: "http://127.0.0.1:8080/api/notify/sink/team-slack" },
  email: { label: "Email (local folder)", placeholder: "oncall@example.test" },
  file: { label: "File", placeholder: "ops-log" },
};

export function NotificationsSection() {
  const q = useQuery(notificationsQuery);
  const remove = useRemoveChannel();
  const test = useTestChannel();
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Needs head of engineering." />;
  const v = q.data;
  return (
    <div className="space-y-8">
      <section className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <h2 className="font-semibold">Destinations</h2>
          <AddDestination events={v.events} severities={v.severities} />
        </div>
        <p className="flex flex-wrap gap-2 text-xs text-muted-foreground"><Badge variant="outline">This machine only</Badge><Badge variant="outline">Webhooks signed · Standard Webhooks</Badge></p>
        {v.channels.length === 0 ? (
          <EmptyState icon={<Bell />} title="No destinations">People still get their own email-folder notifications.</EmptyState>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader><TableRow><TableHead>Name</TableHead><TableHead>Where</TableHead><TableHead className="hidden md:table-cell">Events</TableHead><TableHead /></TableRow></TableHeader>
              <TableBody>
                {v.channels.map((c) => (
                  <TableRow key={c.id}>
                    <TableCell><div className="font-medium">{c.name}</div><div className="text-xs text-muted-foreground">{KINDS[c.kind as ChannelIn["kind"]]?.label ?? c.kind}{c.signed && " · signed"}</div></TableCell>
                    <TableCell className="max-w-64 truncate font-mono text-xs" title={c.target}>{c.target}</TableCell>
                    <TableCell className="hidden md:table-cell text-xs">{c.events.length ? c.events.join(", ") : "all"} · {c.min_severity}+</TableCell>
                    <TableCell className="text-right whitespace-nowrap">
                      <Button size="sm" variant="ghost" disabled={test.isPending} onClick={() => test.mutate(c.id, {
                        onSuccess: (r) => r.status === "sent" ? toast.success("Delivered") : toast.error(`Not delivered: ${r.error ?? r.status}`),
                        onError: fail,
                      })}><Send /> Test</Button>
                      <Button size="sm" variant="ghost" aria-label={`Remove ${c.name}`} onClick={() => remove.mutate(c.id, { onError: fail })}><Trash2 /></Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>

      <section className="space-y-2">
        <h2 className="font-semibold">Deliveries</h2>
        <p className="flex flex-wrap gap-3 text-sm">
          {(["sent", "pending", "failed"] as const).map((s) => <span key={s} className={cn(s === "failed" && v.counts.failed && "text-nogo")}>{v.counts[s] ?? 0} {s}</span>)}
        </p>
        {v.deliveries.length > 0 && (
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader><TableRow><TableHead>Event</TableHead><TableHead>To</TableHead><TableHead>Status</TableHead><TableHead className="hidden md:table-cell">When</TableHead></TableRow></TableHeader>
              <TableBody>
                {v.deliveries.map((d) => (
                  <TableRow key={d.id}>
                    <TableCell className="text-sm"><div className="line-clamp-1">{d.title}</div><div className="font-mono text-xs text-muted-foreground">{d.type}</div></TableCell>
                    <TableCell className="text-sm">{d.to}<span className="text-xs text-muted-foreground"> · {d.kind}</span></TableCell>
                    <TableCell className={cn("text-sm", d.status === "failed" && "text-nogo", d.status === "sent" && "text-go")} title={d.error ?? undefined}>
                      {d.status}{d.attempts > 1 && ` · ${d.attempts} tries`}</TableCell>
                    <TableCell className="hidden md:table-cell text-sm"><Ago at={d.sent_at ?? d.created_at} /></TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>

      {v.received.length > 0 && (
        <section className="space-y-2">
          <h2 className="font-semibold">Received by the local test sink</h2>
          <ul className="space-y-1">
            {v.received.map((r) => (
              <li key={r.id} className="flex items-center gap-2 text-sm">
                <Badge variant="outline" className={r.signature_ok ? "border-go text-go" : "border-nogo text-nogo"}>{r.signature_ok ? "signature ok" : "bad signature"}</Badge>
                <span className="font-mono text-xs">{r.channel}</span>
                <span className="line-clamp-1 text-muted-foreground">{String((r.body as { title?: string; text?: string })?.title ?? (r.body as { text?: string })?.text ?? "")}</span>
                <span className="ml-auto text-xs text-muted-foreground"><Ago at={r.received_at} /></span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function AddDestination({ events, severities }: { events: Record<string, string>; severities: string[] }) {
  const add = useAddChannel();
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<ChannelIn["kind"]>("webhook");
  const [name, setName] = useState("");
  const [target, setTarget] = useState("");
  const [event, setEvent] = useState("all");
  const [sev, setSev] = useState("info");
  const [secret, setSecret] = useState<string | null>(null);
  const close = () => { setOpen(false); setSecret(null); setName(""); setTarget(""); };
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}><Plus /> Add destination</Button>
      <Dialog open={open} onOpenChange={(o) => !o && close()}>
        <DialogContent>
          <DialogHeader><DialogTitle>{secret ? "Signing secret" : "Add destination"}</DialogTitle>
            <DialogDescription>{secret ? "Shown once. The receiver checks each delivery's signature with it." : "Only addresses on this machine."}</DialogDescription></DialogHeader>
          {secret ? <CopyText text={secret} /> : (
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-2">
                <div className="space-y-1"><Label htmlFor="ch-kind">Type</Label>
                  <Select value={kind} onValueChange={(k) => setKind(k as ChannelIn["kind"])}>
                    <SelectTrigger id="ch-kind"><SelectValue /></SelectTrigger>
                    <SelectContent>{Object.entries(KINDS).map(([k, x]) => <SelectItem key={k} value={k}>{x.label}</SelectItem>)}</SelectContent>
                  </Select></div>
                <div className="space-y-1"><Label htmlFor="ch-name">Name</Label><Input id="ch-name" value={name} onChange={(e) => setName(e.target.value.toLowerCase())} /></div>
              </div>
              <div className="space-y-1"><Label htmlFor="ch-target">{kind === "email" ? "Address" : kind === "file" ? "File name" : "URL"}</Label>
                <Input id="ch-target" value={target} placeholder={KINDS[kind].placeholder} onChange={(e) => setTarget(e.target.value)} /></div>
              <div className="grid grid-cols-2 gap-2">
                <div className="space-y-1"><Label htmlFor="ch-event">Events</Label>
                  <Select value={event} onValueChange={setEvent}>
                    <SelectTrigger id="ch-event"><SelectValue /></SelectTrigger>
                    <SelectContent><SelectItem value="all">All events</SelectItem>{Object.entries(events).map(([k, l]) => <SelectItem key={k} value={k}>{l}</SelectItem>)}</SelectContent>
                  </Select></div>
                <div className="space-y-1"><Label htmlFor="ch-sev">From severity</Label>
                  <Select value={sev} onValueChange={setSev}>
                    <SelectTrigger id="ch-sev"><SelectValue /></SelectTrigger>
                    <SelectContent>{severities.map((s) => <SelectItem key={s} value={s}>{s}</SelectItem>)}</SelectContent>
                  </Select></div>
              </div>
            </div>
          )}
          <DialogFooter>
            {secret ? <Button onClick={close}>Done</Button> : <>
              <Button variant="ghost" onClick={close}>Cancel</Button>
              <Button disabled={!name || !target || add.isPending} onClick={() => add.mutate(
                { kind, name, target, events: event === "all" ? [] : [event], min_severity: sev as ChannelIn["min_severity"] },
                { onSuccess: (r) => { if (r.secret) setSecret(r.secret); else { toast.success("Added"); close(); } }, onError: fail })}>Add destination</Button>
            </>}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
