// Every screen's state lives in the URL (tab, filters, sort, open drawer), so a link
// reproduces exactly what you see and Back works (evalgo-app-ui skill).
// Shared hub file: other workstreams add their own search keys here, one line each.
import {
  createRootRoute, createRoute, createRouter, lazyRouteComponent, redirect, stripSearchParams, type SearchSchemaInput,
} from "@tanstack/react-router";
import { z } from "zod";
import { AppLayout, PageHeader } from "@/components/layout";
import { ErrorState } from "@/components/states";
import { AgentPage } from "@/pages/agent";
import { AGENT_TABS } from "@/pages/agent/nav";
import { HomePage } from "@/pages/home";
import { NotFound } from "@/pages/not-found";
import { SETTINGS_SECTIONS, SettingsPage } from "@/pages/org/settings";   // W6
import { TeamPage } from "@/pages/org/team-overview";   // W6

// Pages away from the homes load on first visit, so the app opens fast (one bundle was 1.1 MB).
const SetupPage = lazyRouteComponent(() => import("@/pages/setup"), "SetupPage");
const ReleasePage = lazyRouteComponent(() => import("@/pages/release"), "ReleasePage");
const InboxPage = lazyRouteComponent(() => import("@/pages/inbox"), "InboxPage");
const LibraryPage = lazyRouteComponent(() => import("@/pages/library/index"), "LibraryPage");
const LoginPage = lazyRouteComponent(() => import("@/pages/org/login"), "LoginPage");   // W6

const rootRoute = createRootRoute({ component: AppLayout, notFoundComponent: NotFound });

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  beforeLoad: () => { throw redirect({ to: "/agents" }); },
});

const PERSONA = z.enum(["engineer", "pm", "eval", "release", "head_product", "head_eng", "ciso"]);

// The Agents destination is each person's home (UX pick 1A).
const homeSearch = z.object({
  as: PERSONA.optional().catch(undefined),             // a shared link can set who's looking
  filter: z.string().optional().catch(undefined),      // a number card filters the table
  q: z.string().catch("").default(""),
  peek: z.string().optional().catch(undefined),
});
const agentsRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/agents", component: HomePage,
  validateSearch: (s: z.input<typeof homeSearch> & SearchSchemaInput) => homeSearch.parse(s),
  search: { middlewares: [stripSearchParams({ q: "" })] },     // defaults stay out of the URL
});

// Add agent: a full page, resumable (UX pick 2A).
const STEP = z.enum(["source", "read", "brief", "tracing", "conversations", "rules", "first_run", "result", "gate", "done"]);
const setupSearch = z.object({ step: STEP.optional().catch(undefined), job: z.string().optional().catch(undefined),
  from: z.string().optional().catch(undefined) });   // Add agent: start from an earlier attempt's settings (W1)
const newAgentRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/agents/new", component: SetupPage,
  validateSearch: (s: z.input<typeof setupSearch> & SearchSchemaInput) => setupSearch.parse(s),
});
const setupRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/agents/$name/setup", component: SetupPage,
  validateSearch: (s: z.input<typeof setupSearch> & SearchSchemaInput) => setupSearch.parse(s),
});

const agentSearch = z.object({
  tab: z.enum(AGENT_TABS).catch("overview").default("overview"),
  // Runs
  kind: z.enum(["all", "real", "practice", "selftest"]).catch("all").default("all"),
  release: z.string().optional().catch(undefined),      // the run open in the side panel
  trial: z.string().optional().catch(undefined),        // …and a test conversation inside it
  run: z.boolean().optional().catch(undefined),         // the Run evaluation dialog is open
  rerun: z.string().optional().catch(undefined),        // …pre-filled from this release
  // Traces: the trace drawer opens from any tab: "<release_id>/<trial_id>"
  trace: z.string().optional().catch(undefined),
  show: z.enum(["all", "failed", "stopped"]).catch("all").default("all"),
  tq: z.string().catch("").default(""),
  // Overview: the brief drawer
  brief: z.boolean().optional().catch(undefined),
  // Live and Improve (W5)
  live: z.string().optional().catch(undefined),         // an open simulated conversation: "<session>/<id>"
  lview: z.string().optional().catch(undefined),
  // Evaluation (W3): a check or a test conversation in the drawer, and the golden set's kind filter
  check: z.string().optional().catch(undefined),
  scenario: z.string().optional().catch(undefined),
  gkind: z.enum(["all", "core", "regression", "holdout"]).catch("all").default("all"),
  finding: z.coerce.string().optional().catch(undefined),   // ?finding=12 arrives as a number
  lconv: z.string().optional().catch(undefined),
  iview: z.string().optional().catch(undefined),
  item: z.coerce.string().optional().catch(undefined),
});
const agentRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/agents/$name", component: AgentPage,
  validateSearch: (s: z.input<typeof agentSearch> & SearchSchemaInput) => agentSearch.parse(s),
  search: { middlewares: [stripSearchParams({ tab: "overview", kind: "all", show: "all", tq: "", gkind: "all" })] },
});

const releaseSearch = z.object({ trial: z.string().optional().catch(undefined) });
const releaseRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/releases/$releaseId", component: ReleasePage,
  validateSearch: (s: z.input<typeof releaseSearch> & SearchSchemaInput) => releaseSearch.parse(s),
});

const inboxSearch = z.object({
  item: z.coerce.number().optional().catch(undefined),
  agent: z.string().optional().catch(undefined),
  show: z.enum(["open", "mine", "decided"]).catch("open").default("open"),
});
const inboxRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/inbox", component: InboxPage,
  validateSearch: (s: z.input<typeof inboxSearch> & SearchSchemaInput) => inboxSearch.parse(s),
  search: { middlewares: [stripSearchParams({ show: "open" })] },     // W6: the default stays out of the URL
});

// Library (W3): the tab, its filter and the object open in the drawer
const librarySearch = z.object({
  agent: z.string().optional().catch(undefined),
  tab: z.enum(["standards", "judges", "packs", "policies"]).catch("standards").default("standards"),
  filter: z.enum(["all", "required", "drafts", "recent"]).catch("all").default("all"),
  kind: z.string().optional().catch(undefined),
  id: z.string().optional().catch(undefined),
  version: z.string().optional().catch(undefined),
  view: z.enum(["overview", "queue"]).catch("overview").default("overview"),
  new: z.coerce.boolean().optional().catch(undefined),   // risk and org: a home's "New standard" opens the dialog
});
const libraryRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/library", component: LibraryPage,
  validateSearch: (s: z.input<typeof librarySearch> & SearchSchemaInput) => librarySearch.parse(s),
  search: { middlewares: [stripSearchParams({ tab: "standards", filter: "all", view: "overview" })] },   // W3: defaults stay out
});

// W6: sign-in, the team overview (enforcement map, cross-team view) and settings
const loginSearch = z.object({ next: z.string().optional().catch(undefined) });
const loginRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/login", component: LoginPage,
  validateSearch: (s: z.input<typeof loginSearch> & SearchSchemaInput) => loginSearch.parse(s),
});
const teamSearch = z.object({
  by: z.enum(["agent", "team", "risk_tier", "capability"]).catch("agent").default("agent"),
  peek: z.string().optional().catch(undefined),
});
const teamRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/team", component: TeamPage,
  validateSearch: (s: z.input<typeof teamSearch> & SearchSchemaInput) => teamSearch.parse(s),
});
const settingsSearch = z.object({
  section: z.enum(SETTINGS_SECTIONS).optional().catch(undefined),
  actor: z.string().optional().catch(undefined),
  agent: z.string().optional().catch(undefined),
  action: z.string().optional().catch(undefined),
  template: z.string().optional().catch(undefined),
});
const settingsRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/settings", component: SettingsPage,
  validateSearch: (s: z.input<typeof settingsSearch> & SearchSchemaInput) => settingsSearch.parse(s),
});

const routeTree = rootRoute.addChildren([
  indexRoute, agentsRoute, newAgentRoute, setupRoute, agentRoute, releaseRoute, inboxRoute, libraryRoute,
  loginRoute, teamRoute, settingsRoute,   // W6
]);

export const router = createRouter({
  routeTree,
  defaultPreload: "intent",
  // A fault in one screen shows an error with a way out, never a blank app (UX §15.2).
  defaultErrorComponent: ({ error, reset }) => (
    <>
      <PageHeader crumbs={[{ label: "Something went wrong" }]} />
      <div className="p-6"><ErrorState error={error} retry={reset} /></div>
    </>
  ),
});

declare module "@tanstack/react-router" {
  interface Register { router: typeof router }
}
