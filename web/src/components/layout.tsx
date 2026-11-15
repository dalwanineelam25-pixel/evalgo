// The app shell: persistent sidebar (Agents, Inbox, Library), a header with where you
// are and the screen's actions, and ⌘K "Go to…" (UX §3.1, §3.4; evalgo-app-ui skill).
import { useQuery } from "@tanstack/react-query";
import { Link, Outlet, useNavigate, useRouterState } from "@tanstack/react-router";
import { Bot, ChevronRight, FileText, Inbox, Library, ListChecks, Search, ShieldCheck } from "lucide-react";
import { createContext, Fragment, useContext, useDeferredValue, useEffect, useState, type ReactNode } from "react";
import { inboxCountQuery, searchQuery } from "@/api/queries";
import {
  CommandDialog, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList,
} from "@/components/ui/command";
import { Kbd } from "@/components/ui/kbd";
import { Separator } from "@/components/ui/separator";
import {
  Sidebar, SidebarContent, SidebarFooter, SidebarGroup, SidebarGroupContent, SidebarGroupLabel, SidebarHeader,
  SidebarInset, SidebarMenu, SidebarMenuBadge, SidebarMenuButton, SidebarMenuItem, SidebarProvider, SidebarRail,
  SidebarTrigger,
} from "@/components/ui/sidebar";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";

const CommandContext = createContext<(open: boolean) => void>(() => {});

const NAV = [
  { to: "/agents", label: "Agents", icon: Bot },
  { to: "/inbox", label: "Inbox", icon: Inbox },
  { to: "/library", label: "Library", icon: Library },
] as const;

export function AppLayout() {
  const [commandOpen, setCommandOpen] = useState(false);
  const path = useRouterState({ select: (s) => s.location.pathname });
  const inbox = useQuery(inboxCountQuery).data ?? 0;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "k" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); setCommandOpen((o) => !o); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <TooltipProvider>
      <CommandContext.Provider value={setCommandOpen}>
        <SidebarProvider>
          <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-2 focus:z-50 focus:rounded-md focus:bg-background focus:px-3 focus:py-2">
            Skip to content
          </a>
          <Sidebar collapsible="icon">
            <SidebarHeader>
              <SidebarMenu>
                <SidebarMenuItem>
                  <SidebarMenuButton size="lg" asChild tooltip="EvalGo">
                    <Link to="/agents">
                      <span className="flex size-8 items-center justify-center rounded-md bg-primary text-primary-foreground">
                        <ShieldCheck className="size-4" />
                      </span>
                      <span className="flex flex-col leading-tight">
                        <span className="font-semibold">EvalGo</span>
                        <span className="text-xs text-muted-foreground">Release gate for AI agents</span>
                      </span>
                    </Link>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
            </SidebarHeader>
            <SidebarContent>
              <SidebarGroup>
                <SidebarMenu>
                  <SidebarMenuItem>
                    <SidebarMenuButton onClick={() => setCommandOpen(true)} tooltip="Go to… (⌘K)">
                      <Search /> <span>Go to…</span> <Kbd className="ml-auto">⌘K</Kbd>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                </SidebarMenu>
              </SidebarGroup>
              <SidebarGroup>
                <SidebarGroupLabel>Release gate</SidebarGroupLabel>
                <SidebarGroupContent>
                  <SidebarMenu>
                    {NAV.map(({ to, label, icon: Icon }) => (
                      <SidebarMenuItem key={to}>
                        <SidebarMenuButton asChild isActive={path.startsWith(to)} tooltip={label}>
                          <Link to={to}><Icon /> <span>{label}</span></Link>
                        </SidebarMenuButton>
                        {to === "/inbox" && inbox > 0 && <SidebarMenuBadge aria-label={`${inbox} waiting`}>{inbox}</SidebarMenuBadge>}
                      </SidebarMenuItem>
                    ))}
                  </SidebarMenu>
                </SidebarGroupContent>
              </SidebarGroup>
            </SidebarContent>
            <SidebarFooter>
              <p className="px-2 text-xs text-muted-foreground group-data-[collapsible=icon]:hidden">
                Local operator · no login yet
              </p>
            </SidebarFooter>
            <SidebarRail />
          </Sidebar>
          <SidebarInset id="main" className="min-w-0">
            <Outlet />
          </SidebarInset>
          <CommandMenu open={commandOpen} onOpenChange={setCommandOpen} />
          <Toaster position="bottom-right" />
        </SidebarProvider>
      </CommandContext.Provider>
    </TooltipProvider>
  );
}

export function useCommandMenu() {
  return useContext(CommandContext);
}

export type Crumb = { label: string; to?: string; params?: Record<string, string> };

/** The context header: where you are, and this screen's actions on the right. */
export function PageHeader({ crumbs, actions }: { crumbs: Crumb[]; actions?: ReactNode }) {
  return (
    <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center gap-2 border-b bg-background/95 px-4 backdrop-blur">
      <SidebarTrigger className="-ml-1" aria-label="Show or hide the sidebar" />
      <Separator orientation="vertical" className="mr-1 !h-4" />
      <nav aria-label="Breadcrumb" className="min-w-0 flex-1">
        <ol className="flex min-w-0 items-center gap-1 text-sm">
          {crumbs.map((c, i) => (
            <Fragment key={i}>
              {i > 0 && <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />}
              <li className="min-w-0 truncate">
                {c.to && i < crumbs.length - 1
                  ? <Link to={c.to} params={c.params} className="text-muted-foreground hover:text-foreground">{c.label}</Link>
                  : <span aria-current="page" className="font-medium">{c.label}</span>}
              </li>
            </Fragment>
          ))}
        </ol>
      </nav>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </header>
  );
}

function CommandMenu({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const deferred = useDeferredValue(q);
  const hits = useQuery({ ...searchQuery(deferred), enabled: open }).data ?? [];
  const go = (fn: () => void) => { onOpenChange(false); setQ(""); fn(); };
  return (
    <CommandDialog open={open} onOpenChange={onOpenChange} title="Go to…" description="Find an agent, a release or a rule">
      <CommandInput placeholder="Agent, release ID or rule…" value={q} onValueChange={setQ} />
      <CommandList>
        <CommandEmpty>Nothing matches “{q}”.</CommandEmpty>
        {!q && (
          <CommandGroup heading="Go to">
            {NAV.map(({ to, label, icon: Icon }) => (
              <CommandItem key={to} onSelect={() => go(() => navigate({ to }))}><Icon /> {label}</CommandItem>
            ))}
          </CommandGroup>
        )}
        {(["agent", "release", "inbox", "rule"] as const).map((kind) => {
          const group = hits.filter((h) => h.kind === kind);
          if (!group.length) return null;
          return (
            <CommandGroup key={kind} heading={{ agent: "Agents", release: "Releases", inbox: "Waiting in the Inbox", rule: "Approved rules" }[kind]}>
              {group.map((h) => (
                <CommandItem
                  key={`${kind}-${h.label}-${h.detail}`}
                  value={`${h.label} ${h.detail}`}
                  onSelect={() => go(() => {
                    if (kind === "agent") navigate({ to: "/agents/$name", params: { name: h.agent } });
                    else if (kind === "release" && h.release_id) navigate({ to: "/releases/$releaseId", params: { releaseId: h.release_id } });
                    else if (kind === "inbox" && h.item != null) navigate({ to: "/inbox", search: { item: h.item } });
                    else navigate({ to: "/library", search: { agent: h.agent } });
                  })}
                >
                  {kind === "agent" ? <Bot /> : kind === "release" ? <FileText /> : kind === "inbox" ? <ListChecks /> : <Library />}
                  <span className="truncate">{h.label}</span>
                  <span className="ml-auto truncate text-xs text-muted-foreground">{h.detail}</span>
                </CommandItem>
              ))}
            </CommandGroup>
          );
        })}
      </CommandList>
    </CommandDialog>
  );
}
