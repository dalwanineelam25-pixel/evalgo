// Truth status (Arch §4.3) as a badge with an icon and a word, and a citation as a small mono
// file:line with the quoted text one hover away. The backend decides both; this only shows them.
import { CircleHelp, FileCode2, Lightbulb, Search, ShieldCheck, UserCheck } from "lucide-react";
import type { BriefCitation } from "@/api/gen/types.gen";
import { Badge } from "@/components/ui/badge";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export type Truth = "verified" | "inferred" | "recommended" | "unknown";

const TRUTH: Record<Truth, { label: string; icon: typeof ShieldCheck; tone: string; tip: string }> = {
  verified: { label: "Verified", icon: ShieldCheck, tone: "text-go border-go/40", tip: "An approved document or a person says so. Can gate a release once it's a required check." },
  inferred: { label: "Inferred", icon: Search, tone: "text-muted-foreground", tip: "From code, a trace, the README or an unapproved document. Never policy by itself." },
  recommended: { label: "Recommended", icon: Lightbulb, tone: "text-review border-review/40", tip: "Suggested by a capability playbook. Applies only once the owner adopts it." },
  unknown: { label: "Unknown", icon: CircleHelp, tone: "text-wait border-wait/40", tip: "Missing, conflicting, or the cited text isn't in the file." },
};

export function TruthBadge({ status, className }: { status: Truth; className?: string }) {
  const t = TRUTH[status];
  const Icon = t.icon;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge variant="outline" tabIndex={0} className={cn("shrink-0 gap-1", t.tone, className)}><Icon className="size-3" />{t.label}</Badge>
      </TooltipTrigger>
      <TooltipContent className="max-w-64">{t.tip}</TooltipContent>
    </Tooltip>
  );
}

export function CiteChip({ c }: { c: BriefCitation }) {
  const where = c.kind === "person" ? c.quote
    : c.kind === "playbook" ? "playbook"
    : `${c.file ?? "?"}${c.line ? `:${c.line}` : ""}`;
  const Icon = c.kind === "person" ? UserCheck : FileCode2;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className={cn("inline-flex max-w-full items-center gap-1 truncate rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]",
          !c.verified && "text-wait line-through decoration-wait/60")}>
          <Icon className="size-3 shrink-0" /><span className="truncate">{where}</span>
        </span>
      </TooltipTrigger>
      <TooltipContent className="max-w-80 font-mono text-xs">
        {c.verified ? `“${c.quote}”` : `Not found: ${c.why ?? "the quote isn't in the file"}`}
        {c.note && <div className="mt-1 font-sans text-muted-foreground">{c.note}</div>}
      </TooltipContent>
    </Tooltip>
  );
}
