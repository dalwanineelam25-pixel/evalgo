// Small pieces shared by W6's screens: number cards, the denied state, short hashes.
import { Lock, LogIn } from "lucide-react";
import type { ReactNode } from "react";
import { EmptyState, ErrorState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** A count of something you can open, with what it's out of. Never a score. */
export function StatCard({ label, value, of, tone, onClick, active }: {
  label: string; value: ReactNode; of?: number; tone?: "go" | "nogo" | "wait"; onClick?: () => void; active?: boolean;
}) {
  const body = (
    <>
      <div className={cn("text-2xl font-semibold tabular-nums", tone && { go: "text-go", nogo: "text-nogo", wait: "text-wait" }[tone])}>
        {value}{of != null && <span className="text-base font-normal text-muted-foreground"> / {of}</span>}
      </div>
      <div className="text-xs text-muted-foreground">{label}</div>
    </>
  );
  return onClick
    ? <button onClick={onClick} aria-pressed={active} className={cn("rounded-lg border px-4 py-3 text-left hover:bg-muted/50", active && "border-primary bg-muted")}>{body}</button>
    : <div className="rounded-lg border px-4 py-3">{body}</div>;
}

/** 403 is its own state: what's needed, never a broken page (UX §15.2). */
export function Denied({ what }: { what: string }) {
  return <EmptyState icon={<Lock />} title="Not available to your role">{what}</EmptyState>;
}

export function isDenied(error: unknown): boolean {
  return !!error && typeof error === "object" && "detail" in error && typeof error.detail === "string"
    && /right|role|team you're not in/i.test(error.detail);
}

export function Hash({ value }: { value: string }) {
  return <code className="font-mono text-xs text-muted-foreground" title={value}>{value.replace(/^sha256:/, "").slice(0, 12)}</code>;
}

export function money(usd: number | null | undefined): string {
  if (usd == null) return "—";
  return usd < 0.01 && usd > 0 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`;
}

export function isSignedOut(error: unknown): boolean {
  return !!error && typeof error === "object" && "detail" in error && error.detail === "Sign in to do this.";
}

/** 401: the way in, never a raw error (accounts mode). */
export function SignedOut() {
  const next = typeof window === "undefined" ? "/" : window.location.pathname + window.location.search;
  return (
    <EmptyState icon={<LogIn />} title="Signed out">
      <Button asChild className="mt-2"><a href={`/login?next=${encodeURIComponent(next)}`}>Sign in</a></Button>
    </EmptyState>
  );
}

/** The right state for a failed load: signed out, not allowed, or a real error. */
export function LoadError({ error, retry, denied }: { error: unknown; retry?: () => void; denied: string }) {
  if (isSignedOut(error)) return <SignedOut />;
  if (isDenied(error)) return <Denied what={denied} />;
  return <ErrorState error={error} retry={retry} />;
}
