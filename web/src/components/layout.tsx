// The app shell: persistent sidebar (who's looking, the three destinations, the agents),
// a header with where you are and the screen's actions, and ⌘K (UX §3.1, §3.4; pick 1A).
import { useQuery } from "@tanstack/react-query";
import { Link, Outlet, useNavigate, useRouterState } from "@tanstack/react-router";
import {
  Activity, Bot, Check, ChevronRight, ChevronsUpDown, FileText, GitPullRequest, Home, Inbox, Library, ListChecks, LogIn, LogOut,
  MessagesSquare, Plus, Scale, Search, Settings, ShieldCheck, Waypoints,
} from "lucide-react";
import { createContext, Fragment, useContext, useDeferredValue, useEffect, useState, type ReactNode } from "react";
import { inboxCountQuery, searchQuery } from "@/api/queries";
import {
  CommandDialog, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList, CommandSeparator,
} from "@/components/ui/command";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Kbd } from "@/components/ui/kbd";
import { Separator } from "@/components/ui/separator";
import {
  Sidebar, SidebarContent, SidebarFooter, SidebarGroup, SidebarGroupAction, SidebarGroupContent, SidebarGroupLabel,
  SidebarHeader, SidebarInset, SidebarMenu, SidebarMenuBadge, SidebarMenuButton, SidebarMenuItem, SidebarMenuSkeleton,
  SidebarProvider, SidebarRail, SidebarTrigger, useSidebar,
} from "@/components/ui/sidebar";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { agentsSummaryQuery, meQuery, settingsOverviewQuery, useSignOut } from "@/api/ux";
import { personaLabel, setPersona, useAllowedPersonas, usePersona, type Persona } from "@/lib/persona";
import { cn } from "@/lib/utils";

const CommandContext = createContext<(open: boolean) => void>(() => {});

const NAV = [
  { to: "/agents", label: "Agents", icon: Home },
  { to: "/inbox", label: "Inbox", icon: Inbox },
  { to: "/library", label: "Library", icon: Library },
] as const;

export const DOT: Record<string, string> = {
  go: "bg-go", nogo: "bg-nogo", incomplete: "bg-wait", expired: "bg-wait", review: "bg-review", none: "bg-muted-foreground/40",
};

/** Pages that stand alone, without the sidebar (sign-in). */
const BARE = ["/login"];

export function AppLayout() {
  const path = useRouterState({ select: (s) => s.location.pathname });
  if (BARE.includes(path)) return <TooltipProvider><Outlet /><Toaster position="bottom-right" /></TooltipProvider>;
  return <Shell />;
}

function Shell() {
  const [commandOpen, setCommandOpen] = useState(false);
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
          <AppSidebar onSearch={() => setCommandOpen(true)} />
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

function AppSidebar({ onSearch }: { onSearch: () => void }) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const inbox = useQuery(inboxCountQuery).data ?? 0;
  const agents = useQuery(agentsSummaryQuery);
  const { setOpenMobile } = useSidebar();
  const close = () => setOpenMobile(false);
  return (
    <Sidebar collapsible="icon">
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton size="lg" asChild tooltip="EvalGo">
              <Link to="/agents" onClick={close}>
                <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-primary text-primary-foreground">
                  <ShieldCheck className="size-4" />
                </span>
                <span className="font-semibold">EvalGo</span>
              </Link>
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem><ViewAs onPick={close} /></SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup>
          <SidebarMenu>
            <SidebarMenuItem>
              <SidebarMenuButton onClick={onSearch} tooltip="Search (⌘K)">
                <Search /> <span>Search</span> <Kbd className="ml-auto">⌘K</Kbd>
              </SidebarMenuButton>
            </SidebarMenuItem>
            {NAV.map(({ to, label, icon: Icon }) => (
              <SidebarMenuItem key={to}>
                <SidebarMenuButton asChild isActive={to === "/agents" ? path === "/agents" : path.startsWith(to)} tooltip={label}>
                  <Link to={to} onClick={close}><Icon /> <span>{label}</span></Link>
                </SidebarMenuButton>
                {to === "/inbox" && inbox > 0 && <SidebarMenuBadge aria-label={`${inbox} waiting`}>{inbox}</SidebarMenuBadge>}
              </SidebarMenuItem>
            ))}
          </SidebarMenu>
        </SidebarGroup>
        <SidebarGroup>
          <SidebarGroupLabel>Your agents</SidebarGroupLabel>
          <SidebarGroupAction asChild title="Add agent">
            <Link to="/agents/new" onClick={close} aria-label="Add agent"><Plus /></Link>
          </SidebarGroupAction>
          <SidebarGroupContent>
            <SidebarMenu>
              {agents.isPending && Array.from({ length: 3 }, (_, i) => <SidebarMenuItem key={i}><SidebarMenuSkeleton /></SidebarMenuItem>)}
              {agents.data?.map((a) => (
                <SidebarMenuItem key={a.name}>
                  <SidebarMenuButton asChild size="sm" isActive={path.startsWith(`/agents/${a.name}`)} tooltip={`${a.name} · ${a.decision.label}`}>
                    <Link to="/agents/$name" params={{ name: a.name }} onClick={close}>
                      <Bot />
                      <span className="truncate">{a.name}</span>
                      <span className={cn("ml-auto size-2 shrink-0 rounded-full", a.gate_refuses ? DOT.nogo : DOT[a.decision.tone] ?? DOT.none)}
                            aria-label={a.gate_refuses ? `${a.decision.label}, refused at the gate` : a.decision.label} />
                    </Link>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ))}
              <SidebarMenuItem>
                <SidebarMenuButton asChild size="sm" className="text-muted-foreground" tooltip="Add agent">
                  <Link to="/agents/new" onClick={close}><Plus /> <span>Add agent</span></Link>
                </SidebarMenuButton>
              </SidebarMenuItem>
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter><AccountMenu onPick={close} /></SidebarFooter>
      <SidebarRail />
    </Sidebar>
  );
}

/** Who is signed in, settings and operations (W6's routes), and signing out. */
function AccountMenu({ onPick }: { onPick: () => void }) {
  const me = useQuery(meQuery).data;
  const settings = useQuery(settingsOverviewQuery).data;
  const signOut = useSignOut();
  const navigate = useNavigate();
  const path = useRouterState({ select: (s) => s.location.href });
  const local = !me || me.mode === "local";
  if (!local && !me.signed_in) {
    return (
      <SidebarMenu>
        <SidebarMenuItem>
          <SidebarMenuButton asChild tooltip="Sign in">
            <a href={`/login?next=${encodeURIComponent(path)}`}><LogIn /> <span>Sign in</span></a>
          </SidebarMenuButton>
        </SidebarMenuItem>
      </SidebarMenu>
    );
  }
  const who = local ? "Local operator" : me.display ?? me.name ?? "Signed in";
  const hasSettings = (settings?.sections?.length ?? 0) > 0;
  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <SidebarMenuButton tooltip={who} aria-label={`Account: ${who}`}>
              <Settings /> <span className="truncate">{who}</span>
              {local && <span className="ml-auto text-xs text-muted-foreground">No login</span>}
            </SidebarMenuButton>
          </DropdownMenuTrigger>
          <DropdownMenuContent side="top" align="start" className="w-56">
            {hasSettings && (
              <>
                <DropdownMenuItem onSelect={() => { onPick(); navigate({ to: "/settings" as string }); }}><Settings /> Settings</DropdownMenuItem>
                <DropdownMenuItem onSelect={() => { onPick(); navigate({ to: "/settings" as string, search: { section: "operations" } as never }); }}><Activity /> Operations</DropdownMenuItem>
              </>
            )}
            {!local && me?.signed_in && (
              <>
                {hasSettings && <DropdownMenuSeparator />}
                <DropdownMenuItem onSelect={() => signOut.mutate(undefined, { onSettled: () => { window.location.href = "/login"; } })}><LogOut /> Sign out</DropdownMenuItem>
              </>
            )}
            {local && !hasSettings && <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">One local operator · no login</DropdownMenuLabel>}
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarMenuItem>
    </SidebarMenu>
  );
}

const INITIALS: Record<Persona, string> = { engineer: "EN", pm: "PM", eval: "EV", release: "RO", head_product: "HP", head_eng: "HE", ciso: "CI" };

/** Who's looking. On the home it switches homes; anywhere else you keep your place. */
function ViewAs({ onPick }: { onPick: () => void }) {
  const onHome = useRouterState({ select: (s) => s.location.pathname === "/agents" });
  const persona = usePersona();
  const allowed = useAllowedPersonas();
  const navigate = useNavigate();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <SidebarMenuButton size="lg" tooltip={`View as ${personaLabel(persona)}`} aria-label={`View as: ${personaLabel(persona)}`}>
          <span className="flex size-8 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-semibold">{INITIALS[persona]}</span>
          <span className="flex min-w-0 flex-col leading-tight">
            <span className="text-xs text-muted-foreground">View as</span>
            <span className="truncate font-medium">{personaLabel(persona)}</span>
          </span>
          <ChevronsUpDown className="ml-auto" />
        </SidebarMenuButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-56">
        <DropdownMenuLabel className="text-xs text-muted-foreground">View as</DropdownMenuLabel>
        {allowed.map((p) => (
          <DropdownMenuItem key={p.key} onSelect={() => { setPersona(p.key); onPick(); if (onHome) navigate({ to: "/agents", search: { q: "" } }); }}>
            <span className="flex size-6 items-center justify-center rounded-full bg-muted text-[10px] font-semibold">{INITIALS[p.key]}</span>
            {p.label}
            {p.key === persona && <Check className="ml-auto" />}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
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

const GROUPS = [
  ["agent", "Agents", Bot], ["release", "Runs", FileText], ["trace", "Traces", Waypoints], ["inbox", "In the Inbox", ListChecks],
  ["rule", "Rules", ShieldCheck], ["scenario", "Golden conversations", MessagesSquare], ["judge", "Judges", Scale],
  ["pr", "Pull requests", GitPullRequest],
] as const;

function CommandMenu({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const navigate = useNavigate();
  const persona = usePersona();
  const allowed = useAllowedPersonas();
  const [q, setQ] = useState("");
  const deferred = useDeferredValue(q);
  const hits = useQuery({ ...searchQuery(deferred), enabled: open }).data ?? [];
  const go = (fn: () => void) => { onOpenChange(false); setQ(""); fn(); };
  return (
    <CommandDialog open={open} onOpenChange={onOpenChange} title="Search" description="Agents, runs, traces, rules, conversations, judges">
      <CommandInput placeholder="Agent, run ID, trace (S1-3), rule, judge…" value={q} onValueChange={setQ} />
      <CommandList>
        <CommandEmpty>Nothing matches “{q}”.</CommandEmpty>
        {!q && (
          <>
            <CommandGroup heading="Go to">
              {NAV.map(({ to, label, icon: Icon }) => (
                <CommandItem key={to} onSelect={() => go(() => navigate({ to }))}><Icon /> {label}</CommandItem>
              ))}
              <CommandItem onSelect={() => go(() => navigate({ to: "/agents/new" }))}><Plus /> Add agent</CommandItem>
            </CommandGroup>
            <CommandSeparator />
            <CommandGroup heading="View as">
              {allowed.map((p) => (
                <CommandItem key={p.key} value={`view as ${p.label}`} onSelect={() => go(() => { setPersona(p.key); navigate({ to: "/agents", search: { q: "" } }); })}>
                  <span className="w-4 text-center text-[10px] font-semibold">{INITIALS[p.key]}</span> {p.label}
                  {p.key === persona && <Check className="ml-auto" />}
                </CommandItem>
              ))}
            </CommandGroup>
          </>
        )}
        {GROUPS.map(([kind, heading, Icon]) => {
          const group = hits.filter((h) => h.kind === kind);
          if (!group.length) return null;
          return (
            <CommandGroup key={kind} heading={heading}>
              {group.map((h) => (
                <CommandItem
                  key={`${kind}-${h.label}-${h.detail}`}
                  value={`${h.label} ${h.detail}`}
                  onSelect={() => go(() => {
                    const agent = { to: "/agents/$name" as const, params: { name: h.agent } };
                    if (kind === "agent") navigate(agent);
                    else if (kind === "release" && h.release_id) navigate({ ...agent, search: { tab: "runs", release: h.release_id } });
                    else if (kind === "trace" && h.release_id) navigate({ ...agent, search: { tab: "traces", trace: `${h.release_id}/${h.trial_id}` } });
                    else if (kind === "inbox" && h.item != null) navigate({ to: "/inbox", search: { item: h.item } });
                    else if (kind === "pr") navigate({ ...agent, search: { tab: "gate" } });
                    else if (kind === "scenario" || kind === "judge") navigate({ ...agent, search: { tab: "evaluation" } });
                    else navigate({ to: "/library", search: { agent: h.agent } });
                  })}
                >
                  <Icon />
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
