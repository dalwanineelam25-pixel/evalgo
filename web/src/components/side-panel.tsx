// The side panel ("peek"): details beside the list without losing your place.
// Desktop: docked and non-modal, so the list stays usable (NN/g; Langfuse's peek view).
// Phone: a sheet over the page. Esc closes; J/K move through the list when given.
import { ChevronDown, ChevronUp, Maximize2, X } from "lucide-react";
import { useEffect, useSyncExternalStore, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";

const WIDE = "(min-width: 1024px)";

export function useWide(): boolean {
  return useSyncExternalStore(
    (cb) => { const m = matchMedia(WIDE); m.addEventListener("change", cb); return () => m.removeEventListener("change", cb); },
    () => matchMedia(WIDE).matches,
    () => true,
  );
}

function typing(e: KeyboardEvent): boolean {
  const t = e.target as HTMLElement | null;
  return !!t && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));
}

/** Keyboard shortcuts for a screen, ignored while someone types in a field. */
export function useKeys(keys: Record<string, () => void>, enabled = true) {
  useEffect(() => {
    if (!enabled) return;
    const onKey = (e: KeyboardEvent) => {
      if (typing(e) || e.metaKey || e.ctrlKey || e.altKey) return;
      const fn = keys[e.key];
      if (fn) { e.preventDefault(); fn(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });
}

type PanelProps = {
  title: string;
  description?: string;
  open: boolean;
  onClose: () => void;
  onPrev?: () => void;
  onNext?: () => void;
  fullPage?: { to: string; params?: Record<string, string>; search?: Record<string, string | undefined> };
  children: ReactNode;
};

export function SidePanel({ title, description, open, onClose, onPrev, onNext, fullPage, children }: PanelProps) {
  const wide = useWide();
  useKeys({ Escape: onClose, ...(onNext ? { j: onNext } : {}), ...(onPrev ? { k: onPrev } : {}) }, open);
  if (!open) return null;

  const toolbar = (
    <div className="flex items-center gap-1">
      {onPrev && <Button variant="ghost" size="icon" onClick={onPrev} aria-label="Previous (K)"><ChevronUp /></Button>}
      {onNext && <Button variant="ghost" size="icon" onClick={onNext} aria-label="Next (J)"><ChevronDown /></Button>}
      {fullPage && (
        <Button variant="ghost" size="icon" asChild aria-label="Open as a full page">
          <Link to={fullPage.to} params={fullPage.params} search={fullPage.search}><Maximize2 /></Link>
        </Button>
      )}
      <Button variant="ghost" size="icon" onClick={onClose} aria-label="Close (Esc)"><X /></Button>
    </div>
  );

  if (!wide) {
    return (
      <Sheet open onOpenChange={(o) => !o && onClose()}>
        <SheetContent side="bottom" className="h-[92dvh] gap-0 p-0" aria-describedby={undefined}>
          <SheetHeader className="flex-row items-center justify-between gap-2 border-b py-2 pl-4 pr-14">
            <SheetTitle className="truncate">{title}</SheetTitle>
            {description && <SheetDescription className="sr-only">{description}</SheetDescription>}
            <div className="flex items-center gap-1">
              {onPrev && <Button variant="ghost" size="icon" className="size-11" onClick={onPrev} aria-label="Previous"><ChevronUp /></Button>}
              {onNext && <Button variant="ghost" size="icon" className="size-11" onClick={onNext} aria-label="Next"><ChevronDown /></Button>}
            </div>
          </SheetHeader>
          <div className="overflow-y-auto p-4">{children}</div>
        </SheetContent>
      </Sheet>
    );
  }

  return (
    <aside
      aria-label={title}
      className="sticky top-14 flex h-[calc(100dvh-3.5rem)] w-[min(40rem,48%)] shrink-0 flex-col border-l bg-background"
    >
      <div className="flex items-center justify-between gap-2 border-b px-4 py-2">
        <div className="min-w-0">
          <h2 className="truncate font-semibold">{title}</h2>
          {(onPrev || onNext) && (
            <p className="text-xs text-muted-foreground"><Kbd>J</Kbd> <Kbd>K</Kbd> to move · <Kbd>Esc</Kbd> to close</p>
          )}
        </div>
        {toolbar}
      </div>
      <div className="flex-1 overflow-y-auto p-4">{children}</div>
    </aside>
  );
}
