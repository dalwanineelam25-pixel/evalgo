// Small shared pieces for the Live and Improve tabs: stat tiles, severity and status, money,
// rates with their denominator. Always an icon or a word with a colour, never colour alone.
import { FlaskConical } from "lucide-react";
import type { ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export const usd = (v: number | null | undefined) =>
  v == null ? "—" : v === 0 ? "$0" : v < 0.0001 ? "<$0.0001" : v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`;

export const pct = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v * 100)}%`);

export function Stat({ label, value, sub, tone, hint, onClick }: {
  label: string; value: ReactNode; sub?: ReactNode; tone?: string; hint?: string; onClick?: () => void;
}) {
  const inner = (
    <>
      <div className="truncate text-xs text-muted-foreground">{label}</div>
      <div className={cn("text-xl font-semibold tabular-nums", tone)}>{value}</div>
      {sub && <div className="truncate text-xs text-muted-foreground tabular-nums">{sub}</div>}
    </>
  );
  const body = onClick
    ? <button type="button" onClick={onClick} className="min-w-0 rounded-lg border px-3 py-2 text-left hover:bg-muted/50">{inner}</button>
    : <div className="min-w-0 rounded-lg border px-3 py-2">{inner}</div>;
  if (!hint) return body;
  return (
    <Tooltip>
      <TooltipTrigger asChild><div tabIndex={0}>{body}</div></TooltipTrigger>
      <TooltipContent className="max-w-xs">{hint}</TooltipContent>
    </Tooltip>
  );
}

export function SimulatedBadge() {
  return (
    <Badge variant="outline" className="text-wait border-wait/40"><FlaskConical aria-hidden /> Simulated traffic</Badge>
  );
}

const SEV: Record<string, string> = { critical: "text-nogo bg-nogo-bg", major: "text-wait bg-wait-bg", minor: "text-muted-foreground bg-muted" };

export function Severity({ severity }: { severity: string }) {
  return <span className={cn("rounded px-1.5 py-0.5 text-xs font-medium capitalize", SEV[severity] ?? SEV.minor)}>{severity}</span>;
}

const STATUS: Record<string, [string, string]> = {
  new: ["New", "text-nogo"], investigating: ["Investigating", "text-wait"], confirmed: ["Confirmed", "text-nogo"],
  dismissed: ["Dismissed", "text-muted-foreground"], fix_proposed: ["Fix proposed", "text-review"], resolved: ["Resolved", "text-go"],
};

export function FindingStatus({ status, as }: { status: string; as?: string | null }) {
  const [label, tone] = STATUS[status] ?? [status, "text-muted-foreground"];
  return <span className={cn("text-sm font-medium", tone)}>{label}{as ? ` · ${as.replace("_", " ")}` : ""}</span>;
}

const OUTCOME: Record<string, [string, string]> = {
  PASS: ["Pass", "text-go"], FAIL: ["Fail", "text-nogo"], INCOMPLETE: ["Can't check", "text-wait"],
  NOT_TRIGGERED: ["Didn't apply", "text-muted-foreground"], NEEDS_REVIEW: ["Judge unsure", "text-review"], INFO: ["Note", "text-muted-foreground"],
};

export function Outcome({ outcome }: { outcome: string }) {
  const [label, tone] = OUTCOME[outcome] ?? [outcome, "text-muted-foreground"];
  return <span className={cn("text-sm font-medium", tone)}>{label}</span>;
}

export function RateText({ k, n, ci }: { k: number; n: number; ci?: number[] | null }) {
  if (!n) return <span className="text-muted-foreground">—</span>;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="tabular-nums">{k} of {n}</span>
      </TooltipTrigger>
      <TooltipContent>{ci ? `95% interval ${pct(ci[0])}–${pct(ci[1])}` : `${pct(k / n)}`}</TooltipContent>
    </Tooltip>
  );
}

export function Mono({ children }: { children: ReactNode }) {
  return <span className="font-mono text-xs">{children}</span>;
}

/** A conversation's short name: "c004" from a deployment's id, else its last part. */
export const convName = (id: string) => id.match(/-(c\d{3}[\w-]*)$/)?.[1] ?? id.slice(-12);

/** The rule blocks a release when it fails in a release run; in production a failure is an alert. */
export function BlockingRule() {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0}><Badge variant="outline" className="text-nogo">Blocking rule</Badge></span>
      </TooltipTrigger>
      <TooltipContent className="max-w-xs">Blocks a release when it fails in a release run. In production it raises an alert; it can't undo what happened.</TooltipContent>
    </Tooltip>
  );
}
