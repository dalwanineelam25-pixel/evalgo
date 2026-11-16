// Test the judge behind one of an agent's checks, from the check itself (E2; acceptance gaps J1/J6).
// Persona: evaluation owner. Job: make this judge trustworthy enough to block. Label the judge's own
// past answers here; "Make test set" turns the labels into the Library draft's cases; testing,
// a second person's publish and "Use the tested judge" make it count. Trust is the server's call.
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { checkJudgeAnswersQuery, checkJudgeQuery, useAdopt, useJudgeTestSet, useLabel } from "@/api/checks";
import type { JudgeQueueItem } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import { ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Pill } from "./badges";

export function JudgeTest({ agent, rule }: { agent: string; rule: string }) {
  const q = useQuery(checkJudgeQuery(agent, rule));
  const make = useJudgeTestSet(agent);
  const adopt = useAdopt(agent);
  const [labelling, setLabelling] = useState(false);
  if (q.isPending) return <LoadingRows rows={1} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const j = q.data;
  if (j.trusted) return null;
  const library = j.library_status && (
    <Button size="sm" variant="ghost" asChild>
      <Link to="/library" search={{ tab: "judges", kind: "judge", id: j.judge }}>
        {j.library_status === "published" ? "Published" : j.library_status === "in_review" ? "Waiting to publish" : "Draft"} v{j.library_version} in the Library <ArrowRight />
      </Link>
    </Button>
  );
  return (
    <section className="space-y-3 rounded-md border p-3" aria-label="Test this judge">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">Test this judge</h3>
        <Pill tone="wait">Can't block until tested</Pill>
      </div>
      {j.adoptable ? (
        <Button size="sm" disabled={adopt.isPending}
                onClick={() => adopt.mutate({ kind: "judge", id: j.judge, version: j.library_version! }, {
                  onSuccess: () => { toast.success("This check now uses the tested judge"); q.refetch(); },
                  onError: (e) => toast.error(errorText(e)) })}>Use the tested judge</Button>
      ) : labelling ? (
        <Labeller agent={agent} rule={rule} oid={j.judge} onDone={() => { setLabelling(false); q.refetch(); }} />
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant={j.labelled ? "outline" : "default"} disabled={!j.to_label} onClick={() => setLabelling(true)}>
            Label its answers
          </Button>
          {j.labelled > 0 && (
            <Button size="sm" disabled={make.isPending} onClick={() => make.mutate(rule, {
              onSuccess: (r) => { toast.success(`Test set: ${r.cases} labelled case${r.cases === 1 ? "" : "s"}`); q.refetch(); },
              onError: (e) => toast.error(errorText(e)) })}>Make test set · {j.labelled} labelled</Button>
          )}
          {library}
          {!j.to_label && !j.labelled && !j.library_status && <span className="text-xs text-muted-foreground">No answers to label until a run uses it</span>}
        </div>
      )}
    </section>
  );
}

function Labeller({ agent, rule, oid, onDone }: { agent: string; rule: string; oid: string; onDone: () => void }) {
  const q = useQuery(checkJudgeAnswersQuery(agent, rule));
  const label = useLabel(oid);
  const empty = q.data?.length === 0;
  useEffect(() => { if (empty) onDone(); }, [empty, onDone]);
  if (q.isPending) return <LoadingRows rows={2} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const item = q.data[0];
  if (!item) return null;
  const sure = item.ai_label === "PASS" || item.ai_label === "FAIL";
  const said = item.ai_label === "PASS" ? "pass" : item.ai_label === "FAIL" ? "fail" : "unsure";
  const send = (verdict: "correct" | "incorrect" | "unclear", human?: "PASS" | "FAIL") =>
    label.mutate({ item: item as JudgeQueueItem, verdict, human_label: human ?? null, reason: "labelled on the agent's check" },
      { onSuccess: () => q.refetch(), onError: (e) => toast.error(errorText(e)) });
  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-muted-foreground tabular-nums">{q.data.length} to label · {item.trial_id}</p>
      {item.user && <p className="rounded-md bg-muted px-3 py-2">{item.user}</p>}
      <p className="rounded-md border px-3 py-2">{item.reply}</p>
      <p>Judge said <b>{said}</b>.{sure && " Right?"}</p>
      <div className="flex flex-wrap gap-2">
        {sure ? <>
          <Button size="sm" disabled={label.isPending} onClick={() => send("correct")}>Right</Button>
          <Button size="sm" variant="outline" disabled={label.isPending}
                  onClick={() => send("incorrect", item.ai_label === "PASS" ? "FAIL" : "PASS")}>Wrong: it should {item.ai_label === "PASS" ? "fail" : "pass"}</Button>
        </> : <>
          <Button size="sm" variant="outline" disabled={label.isPending} onClick={() => send("incorrect", "PASS")}>It passes</Button>
          <Button size="sm" variant="outline" disabled={label.isPending} onClick={() => send("incorrect", "FAIL")}>It fails</Button>
        </>}
        <Button size="sm" variant="ghost" disabled={label.isPending} onClick={() => send("unclear")}>Can't tell</Button>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={onDone}>Done</Button>
      </div>
    </div>
  );
}
