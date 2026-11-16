// Every screen has every state (UX §15): loading, empty, error. Never a blank page.
import { Check, Copy, Lock, TriangleAlert } from "lucide-react";
import { useState, type ReactNode } from "react";
import { errorStatus, errorText } from "@/api/queries";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

export function LoadingRows({ rows = 4 }: { rows?: number }) {
  return (
    <div className="space-y-3" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => <Skeleton key={i} className="h-14 w-full" />)}
    </div>
  );
}

export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const status = errorStatus(error);
  if (status === 401 || status === 403) {
    return (
      <Alert>
        <Lock />
        <AlertTitle>{status === 401 ? "Sign in to see this" : "You don't have access to this"}</AlertTitle>
        <AlertDescription>
          <p>{errorText(error)}</p>
          {status === 401 && <Button variant="outline" size="sm" className="mt-2" asChild><a href="/login">Sign in</a></Button>}
        </AlertDescription>
      </Alert>
    );
  }
  return (
    <Alert variant="destructive">
      <TriangleAlert />
      <AlertTitle>EvalGo couldn't load this</AlertTitle>
      <AlertDescription>
        <p>{errorText(error)} Nothing was changed.</p>
        {retry && <Button variant="outline" size="sm" className="mt-2" onClick={retry}>Try again</Button>}
      </AlertDescription>
    </Alert>
  );
}

export function EmptyState({ icon, title, children }: { icon: ReactNode; title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-2 rounded-lg border border-dashed px-6 py-12 text-center">
      <div className="text-muted-foreground [&>svg]:size-8">{icon}</div>
      <h3 className="font-semibold">{title}</h3>
      <div className="max-w-md text-sm text-muted-foreground">{children}</div>
    </div>
  );
}

export function CopyButton({ text, label = "Copy", className }: { text: string; label?: string; className?: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button
      variant="ghost" size="sm" className={className ?? "h-7 shrink-0"}
      onClick={() => navigator.clipboard.writeText(text).then(() => { setDone(true); setTimeout(() => setDone(false), 1500); })}
    >
      {done ? <Check /> : <Copy />} {done ? "Copied" : label}
    </Button>
  );
}

/** A command or ID people copy into a terminal or a ticket. */
export function CopyText({ text }: { text: string }) {
  return (
    <div className="flex items-center gap-2 rounded-md bg-muted px-3 py-2 font-mono text-xs">
      <code className="min-w-0 flex-1 break-all">{text}</code>
      <CopyButton text={text} />
    </div>
  );
}

/** Raw data stays one click deeper, with Copy (AGENTS.md rule 12). */
export function TechnicalView({ label, data }: { label: string; data: unknown }) {
  const text = JSON.stringify(data, null, 2);
  return (
    <details className="group rounded-lg border">
      <summary className="cursor-pointer list-none px-4 py-3 text-sm text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
        <span className="mr-2 inline-block transition-transform group-open:rotate-90">▸</span>{label}
      </summary>
      <div className="space-y-2 border-t p-3">
        <CopyButton text={text} label="Copy all" className="h-7" />
        <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-3 font-mono text-xs">{text}</pre>
      </div>
    </details>
  );
}
