// How a check's facts look everywhere: a badge with an icon and a word, never a sentence
// (evalgo-app-ui skill). Whether something blocks, is trusted or is enforced comes from
// the backend; these only show it.
import { BadgeCheck, CircleDashed, EyeOff, FlaskConical, Lock, ShieldAlert, ShieldCheck, ShieldOff, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import type { LibCheckCard } from "@/api/gen/types.gen";
import { HOW } from "@/api/checks";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

const TONES = {
  go: "text-go bg-go-bg", wait: "text-wait bg-wait-bg", review: "text-review bg-review-bg", nogo: "text-nogo bg-nogo-bg",
  muted: "text-muted-foreground bg-muted", plain: "border text-foreground",
};

export function Pill({ tone = "muted", icon, children, tip }: { tone?: keyof typeof TONES; icon?: ReactNode; children: ReactNode; tip?: string }) {
  const pill = (
    <span tabIndex={tip ? 0 : undefined}
          className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-0.5 text-xs font-medium [&>svg]:size-3.5", TONES[tone])}>
      {icon}{children}
    </span>
  );
  if (!tip) return pill;
  return <Tooltip><TooltipTrigger asChild>{pill}</TooltipTrigger><TooltipContent className="max-w-xs">{tip}</TooltipContent></Tooltip>;
}

export function RequiredBadge({ why }: { why?: string }) {
  return <Pill tone="plain" icon={<Lock aria-hidden />} tip={why ?? "Can't be removed here; ask for an exception in the Inbox"}>Required by organization</Pill>;
}

export function BlocksBadge({ c }: { c: LibCheckCard }) {
  if (c.draft) return <Pill icon={<FlaskConical aria-hidden />} tip="Scored on past runs only">Shadow</Pill>;
  if (c.enforced.state === "excused") return <Pill tone="wait" icon={<EyeOff aria-hidden />} tip={c.set_by}>Excused</Pill>;
  if (c.blocks) return <Pill tone="plain" icon={<ShieldAlert aria-hidden />}>Blocks</Pill>;
  return <Pill>{c.blocking === "Plan invalid" ? "Plan invalid" : "Reported"}</Pill>;
}

export function TrustBadge({ ok, why, yes = "Trusted" }: { ok: boolean; why: string; yes?: string }) {
  return ok
    ? <Pill tone="go" icon={<BadgeCheck aria-hidden />} tip={why}>{yes}</Pill>
    // A judge that was tested but missed the trust floor isn't "not tested" (new-agent acceptance test).
    : <Pill tone="wait" icon={<CircleDashed aria-hidden />} tip={why}>{/^not trusted/i.test(why) ? "Not trusted yet" : "Not tested"}</Pill>;
}

/** Whether a check's judge is tested enough to count; nothing for a check code decides. */
export function JudgeBadge({ c }: { c: LibCheckCard }) {
  if (c.how === "code") return null;
  return <TrustBadge ok={c.trusted.ok} why={c.trusted.why} yes="Judge tested" />;
}

/** A required standard that applies but isn't adopted isn't checked by the gate yet: say so. */
export function RequiredStatus({ notAdopted, bindingFrom }: { notAdopted: number; bindingFrom?: number | null }) {
  if (notAdopted > 0) {
    const when = bindingFrom ? `; binding from ${new Date(bindingFrom * 1000).toLocaleDateString()}` : "; binding once adopted";
    return <Pill tone="wait" icon={<Lock aria-hidden />} tip={`Not in the plan, so not checked, on ${notAdopted} agent${notAdopted === 1 ? "" : "s"}${when}`}>
      Required · not adopted by {notAdopted}</Pill>;
  }
  return <RequiredBadge />;
}

export function EnforcedBadge({ c }: { c: LibCheckCard }) {
  const s = c.enforced.state;
  if (s === "enforced") return <Pill tone="go" icon={<ShieldCheck aria-hidden />} tip={c.enforced.plain}>Enforced</Pill>;
  if (s === "decided") return <Pill tone="wait" icon={<ShieldOff aria-hidden />} tip={c.enforced.plain}>Not enforced in CI</Pill>;
  if (s === "broken") return <Pill tone="nogo" icon={<TriangleAlert aria-hidden />} tip={c.enforced.plain}>Plan invalid</Pill>;
  return <Pill tip={c.enforced.plain}>Not enforced</Pill>;
}

export function HowBadge({ how }: { how: string }) {
  return <Pill tone={how === "code" ? "muted" : "plain"}>{HOW[how] ?? how}</Pill>;
}

export function TestedBadge({ c }: { c: LibCheckCard }) {
  return c.untested
    ? <Pill tone="wait" icon={<TriangleAlert aria-hidden />} tip="No golden conversation tests this check">Untested</Pill>
    : <Pill tip={c.tested_by.join(", ")}>{c.tested_by.length} conversation{c.tested_by.length === 1 ? "" : "s"}</Pill>;
}

export function KindBadge({ kind }: { kind: string }) {
  if (kind === "holdout") return <Pill tone="review" icon={<Lock aria-hidden />}>Holdout</Pill>;
  if (kind === "regression") return <Pill tone="plain">Regression</Pill>;
  return <Pill>Core</Pill>;
}

export function StatusBadge({ status }: { status: string }) {
  if (status === "published") return <Pill tone="go" icon={<BadgeCheck aria-hidden />}>Published</Pill>;
  if (status === "in_review") return <Pill tone="review">In review</Pill>;
  if (status === "retired") return <Pill>Retired</Pill>;
  return <Pill tone="wait">Draft</Pill>;
}

export function Severity({ s }: { s: string | null }) {
  if (!s) return null;
  return <span className={cn("text-xs", s === "critical" ? "font-semibold" : "text-muted-foreground")}>{s}</span>;
}

export function Counts({ counts }: { counts: Record<string, number> }) {
  const order = ["PASS", "FAIL", "NEEDS_REVIEW", "INCOMPLETE", "NOT_TRIGGERED", "NOT_EVALUATED"];
  const tone: Record<string, keyof typeof TONES> = { PASS: "go", FAIL: "nogo", NEEDS_REVIEW: "review", INCOMPLETE: "wait" };
  const label: Record<string, string> = { PASS: "pass", FAIL: "fail", NEEDS_REVIEW: "review", INCOMPLETE: "incomplete",
    NOT_TRIGGERED: "not triggered", NOT_EVALUATED: "not evaluated" };
  const keys = order.filter((k) => counts[k]);
  if (!keys.length) return <span className="text-xs text-muted-foreground">no runs</span>;
  return <span className="inline-flex flex-wrap gap-1">{keys.map((k) => <Pill key={k} tone={tone[k] ?? "muted"}>{counts[k]} {label[k]}</Pill>)}</span>;
}

/** A judge's standing: trusted (published and calibrated), tested but not published yet, or not tested. */
export function JudgeStanding({ s }: { s: { trusted: boolean; tested?: boolean; status: string; why: string } }) {
  if (s.trusted) return <TrustBadge ok why={s.why} />;
  if (s.tested && s.status !== "published") return <Pill tone="review" icon={<BadgeCheck aria-hidden />} tip="Passed its test; can't block until a second person publishes it">Tested · not published</Pill>;
  return <TrustBadge ok={false} why={s.why} />;
}

/** A check's outcome in a run, in the reader's words (P6): held, broke, unsure, not judged, didn't come up. */
export function LastRun({ counts }: { counts?: Record<string, number> }) {
  if (!counts) return <span className="text-xs text-muted-foreground">—</span>;
  const n = (k: string) => counts[k] ?? 0;
  const scored = n("PASS") + n("FAIL") + n("NEEDS_REVIEW") + n("INCOMPLETE");
  if (n("FAIL")) return <Pill tone="nogo" tip={`Broken in ${n("FAIL")} of ${scored} conversations where it applied`}>Broke {n("FAIL")} / {scored}</Pill>;
  if (n("NEEDS_REVIEW")) return <Pill tone="review" tip="A judge was unsure; a person decides">Unsure {n("NEEDS_REVIEW")}</Pill>;
  if (n("PASS")) return <Pill tone="go" tip={`Held in every conversation where it applied`}>Held {n("PASS")} / {scored}</Pill>;
  if (n("NOT_EVALUATED")) return <Pill tone="wait" tip="Its judge isn't tested, so it wasn't scored">Not judged</Pill>;
  if (n("INCOMPLETE")) return <Pill tone="wait" tip="Not enough evidence in the run">Incomplete</Pill>;
  return <Pill tip="No conversation in the run reached it">Didn't come up</Pill>;
}
