// How a release decision and a rule outcome look everywhere: always an icon and a
// word, never colour alone; red only for a broken rule (decision 005, kept in 006).
import { CircleCheck, CircleDashed, CircleHelp, CircleMinus, CircleX, Clock, FlaskConical } from "lucide-react";
import type { CiGate, Decision } from "@/api/gen/types.gen";
import { cn } from "@/lib/utils";

const TONE: Record<string, string> = {
  go: "text-go bg-go-bg",
  nogo: "text-nogo bg-nogo-bg",
  incomplete: "text-wait bg-wait-bg",
  expired: "text-wait bg-wait-bg",
  review: "text-review bg-review-bg",
  none: "text-muted-foreground bg-muted",
};
const TEXT: Record<string, string> = {
  go: "text-go", nogo: "text-nogo", incomplete: "text-wait", expired: "text-wait", review: "text-review",
  none: "text-muted-foreground",
};
const ICON = { go: CircleCheck, nogo: CircleX, incomplete: CircleDashed, expired: Clock, review: CircleHelp, none: CircleMinus };

/** The one next action for an agent's current decision, the same on the header and the Overview, so a
 *  screen never offers three primary buttons at once (cold walkthrough, 16 Nov). The backend decides the
 *  decision and its readiness; this only picks the button for it. */
export type NextAction = "open_newer" | "adopt" | "gate" | "inbox" | "open_failing" | "run" | "wire" | null;

export function nextAction(r: {
  decision: { code?: string | null }; superseded_by?: string | null; readiness?: string | null; release_id?: string | null;
  runnable?: boolean | null; ci: { enforced: boolean };
}): NextAction {
  const code = r.decision.code ?? null;
  if (r.superseded_by) return "open_newer";
  if (r.readiness === "standards") return "adopt";
  if (r.readiness === "gate") return "gate";
  if (code === "NEEDS_REVIEW") return "inbox";
  if ((code === "NO_GO" || code === "INCOMPLETE") && r.release_id) return "open_failing";
  if (r.runnable === false) return null;
  if (code === null || code === "EXPIRED" || code === "REEVALUATE" || code === "NOT_CLEARED") return "run";
  if (!r.ci.enforced) return "wire";
  return null;
}

export function DecisionBadge({ decision, size = "sm" }: { decision: Decision; size?: "sm" | "lg" }) {
  const Icon = ICON[decision.tone as keyof typeof ICON] ?? CircleMinus;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap rounded-md font-semibold tracking-wide",
        size === "lg" ? "px-2.5 py-1 text-base [&>svg]:size-4.5" : "px-1.5 py-0.5 text-xs [&>svg]:size-3.5",
        TONE[decision.tone] ?? TONE.none,
      )}
    >
      <Icon aria-hidden />
      {decision.label}
    </span>
  );
}

export function OutcomeText({ label, tone, className }: { label: string; tone: string; className?: string }) {
  return <span className={cn("font-medium", TEXT[tone] ?? TEXT.none, className)}>{label}</span>;
}

export function PracticeBadge() {
  return (
    <span className="inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-xs font-medium text-muted-foreground">
      <FlaskConical className="size-3.5" aria-hidden /> Practice run
    </span>
  );
}

export function CiStatus({ ci, detail = true }: { ci: CiGate; detail?: boolean }) {
  return (
    <div className="space-y-0.5">
      <div className={cn("text-sm font-semibold", { go: "text-go", nogo: "text-nogo", wait: "text-wait" }[ci.tone])}>{ci.status}</div>
      {detail && <div className="text-sm">{ci.plain}</div>}
      {detail && <div className="text-xs text-muted-foreground">{ci.note}</div>}
    </div>
  );
}

/** Relative time with the full date and zone on hover (UX §2: timezone-aware timestamps). */
export function Ago({ at }: { at: number | null | undefined }) {
  if (!at) return <span>never</span>;
  const d = Math.floor(Date.now() / 1000 - at);
  const s = Math.abs(d);
  const span = s >= 86400 ? `${Math.floor(s / 86400)} d` : s >= 3600 ? `${Math.floor(s / 3600)} h` : `${Math.max(1, Math.floor(s / 60))} min`;
  const text = d >= 0 ? `${span} ago` : `in ${span}`;   // an expiry is usually ahead: "in 13 d", never "0 min ago"
  return <time dateTime={new Date(at * 1000).toISOString()} title={fullTime(at)}>{text}</time>;
}

export function fullTime(at: number): string {
  return new Date(at * 1000).toLocaleString(undefined, {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZoneName: "short",
  });
}
