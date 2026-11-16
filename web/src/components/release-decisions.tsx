// After a run: who decides an unsure result and by when, findings that can or can't get an
// exception, and every request with where it stands (R7, R11; UX §8.4). The backend and the
// harness decide; this only offers the actions the backend allows.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { CalendarClock, ShieldOff } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { ReleaseException, WaivableFinding } from "@/api/gen/types.gen";
import { decisionsQuery, useDecideException, useDecideReview, useRequestException } from "@/api/release";
import { Ago, OutcomeText, fullTime } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

const OUTCOME: Record<string, [string, string]> = {
  FAIL: ["Broken", "nogo"], NEEDS_REVIEW: ["Needs review", "review"], INCOMPLETE: ["Not enough evidence", "incomplete"],
};
const STAGE: Record<string, string> = {
  requested: "Waiting for approval", approved: "Approved", rejected: "Rejected", sent: "Signing",
  signed: "Signed", refused: "Refused", ended: "Ended",
};

function message(e: unknown): string {
  const d = (e as { detail?: unknown })?.detail;
  return typeof d === "string" ? d : "Not saved. Try again.";
}

export function ReleaseDecisions({ releaseId }: { releaseId: string }) {
  const q = useQuery(decisionsQuery(releaseId));
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const d = q.data;
  if (!d.findings.length && !d.items.length && !d.amends) return null;
  return (
    <section className="space-y-3" aria-labelledby="decisions-title">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id="decisions-title" className="font-semibold">Decisions</h3>
        {d.review.needed && (
          <Badge variant={d.review.overdue ? "destructive" : "outline"} className="gap-1">
            <CalendarClock className="size-3.5" aria-hidden />
            {d.review.decides} · by {d.review.due_at ? fullTime(d.review.due_at) : "—"}
          </Badge>
        )}
      </div>
      {d.amends && (
        <p className="text-sm">Amends <Link to="/releases/$releaseId" params={{ releaseId: d.amends }} className="font-mono underline underline-offset-4">{d.amends}</Link></p>
      )}
      {d.latest_amendment && (
        <p className="text-sm">Decided in <Link to="/releases/$releaseId" params={{ releaseId: d.latest_amendment }} className="font-mono underline underline-offset-4">{d.latest_amendment}</Link></p>
      )}
      {!!d.findings.length && (
        <ul className="divide-y rounded-lg border">
          {d.findings.map((f) => (
            <FindingRow key={f.rule} releaseId={releaseId} f={f} realModel={d.real_model} />
          ))}
        </ul>
      )}
      {!!d.items.length && (
        <ul className="divide-y rounded-lg border">
          {d.items.map((r) => <RequestRow key={r.id} releaseId={releaseId} r={r} canApprove={d.can_approve} note={d.approve_note} />)}
        </ul>
      )}
    </section>
  );
}

function FindingRow({ releaseId, f, realModel }: { releaseId: string; f: WaivableFinding; realModel: boolean }) {
  const [label, tone] = OUTCOME[f.outcome] ?? [f.outcome, "none"];
  const advisory = f.severity !== "critical" && f.outcome !== "NEEDS_REVIEW";
  const locked = !advisory && !f.waivable;
  const review = useDecideReview(releaseId);
  const decide = (verdict: "PASS" | "FAIL") => review.mutate(
    { rule: f.rule, scenarios: f.scenarios, verdict, reason: verdict === "PASS" ? "Reviewed: passes" : "Reviewed: fails" },
    { onSuccess: () => toast.success("Sent for signing"), onError: (e) => toast.error(message(e)) });
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 p-3">
      <div className="min-w-0 flex-1">
        <div className="font-medium">{f.statement}</div>
        <div className="text-xs text-muted-foreground">
          <OutcomeText label={label} tone={tone} /> · {f.scenarios.length} test conversation{f.scenarios.length === 1 ? "" : "s"}
          {locked && f.why_not && <> · {f.why_not}</>}
        </div>
      </div>
      {f.outcome === "NEEDS_REVIEW" && realModel && (
        <div className="flex gap-1.5">
          <Button size="sm" variant="outline" disabled={review.isPending} onClick={() => decide("PASS")}>Mark passed</Button>
          <Button size="sm" variant="outline" disabled={review.isPending} onClick={() => decide("FAIL")}>Mark failed</Button>
        </div>
      )}
      {advisory
        // Step 2f R6: an advisory rule can't cause a NO-GO, so there's nothing to waive (B2 read "Can't be waived")
        ? <Badge variant="outline">Doesn't block</Badge>
        : f.waivable ? <RequestException releaseId={releaseId} f={f} /> : (
          <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-xs text-muted-foreground">
            <ShieldOff className="size-3.5" aria-hidden /> Can't be waived
          </span>
        )}
    </li>
  );
}

function RequestException({ releaseId, f }: { releaseId: string; f: WaivableFinding }) {
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<string[]>(f.scenarios);
  const [reason, setReason] = useState(""), [ticket, setTicket] = useState(""), [control, setControl] = useState("");
  const [days, setDays] = useState(7);
  const ask = useRequestException(releaseId);
  const ready = picked.length && reason.trim() && ticket.trim() && control.trim() && days > 0 && days <= 30;
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild><Button size="sm" variant="outline">Request exception</Button></DialogTrigger>
      <DialogContent>
        <DialogHeader><DialogTitle>Exception: {f.statement}</DialogTitle></DialogHeader>
        <form className="space-y-3" onSubmit={(e) => {
          e.preventDefault();
          ask.mutate({ rule: f.rule, scenarios: picked, reason, ticket, compensating_control: control, days }, {
            onSuccess: () => { toast.success("Requested"); setOpen(false); },
            onError: (err) => toast.error(message(err)),
          });
        }}>
          <fieldset className="space-y-1.5">
            <legend className="text-sm font-medium">Test conversations</legend>
            {f.scenarios.map((s) => (
              <label key={s} className="flex items-center gap-2 text-sm">
                <Checkbox checked={picked.includes(s)} onCheckedChange={(v) =>
                  setPicked((p) => v ? [...p, s] : p.filter((x) => x !== s))} />
                <span className="font-mono">{s}</span>
              </label>
            ))}
          </fieldset>
          <div className="space-y-1.5"><Label htmlFor="exc-reason">Reason</Label>
            <Textarea id="exc-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} /></div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5"><Label htmlFor="exc-ticket">Ticket</Label>
              <Input id="exc-ticket" value={ticket} onChange={(e) => setTicket(e.target.value)} maxLength={200} /></div>
            <div className="space-y-1.5"><Label htmlFor="exc-days">Days</Label>
              <Input id="exc-days" type="number" min={1} max={30} value={days} onChange={(e) => setDays(Number(e.target.value))} /></div>
          </div>
          <div className="space-y-1.5"><Label htmlFor="exc-control">Compensating control</Label>
            <Textarea id="exc-control" value={control} onChange={(e) => setControl(e.target.value)} maxLength={2000} /></div>
          <DialogFooter><Button type="submit" disabled={!ready || ask.isPending}>Request exception</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RequestRow({ releaseId, r, canApprove, note }: { releaseId: string; r: ReleaseException; canApprove: boolean; note: string | null }) {
  const decide = useDecideException(releaseId);
  const act = (action: "approve" | "reject") => decide.mutate({ id: r.id, action }, {
    onSuccess: () => toast.success(action === "approve" ? "Approved: sent for signing" : "Rejected"),
    onError: (e) => toast.error(message(e)),
  });
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 p-3 text-sm">
      <Badge variant="outline">{r.kind === "waiver" ? "Exception" : "Review"}</Badge>
      <div className="min-w-0 flex-1">
        <div className="font-medium">{r.kind === "review" ? `Marked ${r.verdict === "PASS" ? "passed" : "failed"}` : r.reason}</div>
        <div className="text-xs text-muted-foreground">
          {r.ticket && <span className="font-mono">{r.ticket} · </span>}
          {r.requested_by}{r.decided_by && r.decided_by !== r.requested_by ? ` → ${r.decided_by}` : ""} · <Ago at={r.requested_at} />
          {r.expires_at && <> · ends {fullTime(r.expires_at)}</>}
          {r.harness_said && <> · {r.harness_said}</>}
        </div>
      </div>
      {r.amended_release
        ? <Link to="/releases/$releaseId" params={{ releaseId: r.amended_release }} className="underline underline-offset-4">{STAGE[r.stage]}</Link>
        : <Badge variant={r.stage === "refused" || r.stage === "rejected" ? "destructive" : "secondary"}>{STAGE[r.stage] ?? r.stage}</Badge>}
      {r.stage === "requested" && (canApprove ? (
        <div className="flex gap-1.5">
          <Button size="sm" disabled={decide.isPending} onClick={() => act("approve")}>Approve exception</Button>
          <Button size="sm" variant="outline" disabled={decide.isPending} onClick={() => act("reject")}>Reject</Button>
        </div>
      ) : <span className="text-xs text-muted-foreground">{note ?? "Needs a second person"}</span>)}
    </li>
  );
}
