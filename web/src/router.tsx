// Every screen's state lives in the URL (tab, filters, sort, open panel), so a link
// reproduces exactly what you see and Back works (evalgo-app-ui skill).
import { createRootRoute, createRoute, createRouter, redirect, type SearchSchemaInput } from "@tanstack/react-router";
import { z } from "zod";
import { AppLayout, PageHeader } from "@/components/layout";
import { ErrorState } from "@/components/states";
import { AgentPage } from "@/pages/agent";
import { AgentsPage } from "@/pages/agents";
import { InboxPage } from "@/pages/inbox";
import { LibraryPage } from "@/pages/library";
import { NotFound } from "@/pages/not-found";
import { ReleasePage } from "@/pages/release";

const rootRoute = createRootRoute({ component: AppLayout, notFoundComponent: NotFound });

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  beforeLoad: () => { throw redirect({ to: "/agents" }); },
});

const agentsSearch = z.object({
  view: z.enum(["all", "attention"]).catch("all").default("all"),
  q: z.string().catch("").default(""),
  sort: z.enum(["name", "decision", "evaluated"]).catch("decision").default("decision"),
  peek: z.string().optional().catch(undefined),
});
const agentsRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/agents", component: AgentsPage,
  validateSearch: (s: z.input<typeof agentsSearch> & SearchSchemaInput) => agentsSearch.parse(s),
});

const agentSearch = z.object({
  tab: z.enum(["runs", "plan", "gate"]).catch("runs").default("runs"),
  kind: z.enum(["all", "real", "practice", "selftest"]).catch("all").default("all"),
  release: z.string().optional().catch(undefined),
  trial: z.string().optional().catch(undefined),
  run: z.boolean().optional().catch(undefined),         // the Run evaluation dialog is open
  rerun: z.string().optional().catch(undefined),        // …pre-filled from this release
});
const agentRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/agents/$name", component: AgentPage,
  validateSearch: (s: z.input<typeof agentSearch> & SearchSchemaInput) => agentSearch.parse(s),
});

const releaseSearch = z.object({ trial: z.string().optional().catch(undefined) });
const releaseRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/releases/$releaseId", component: ReleasePage,
  validateSearch: (s: z.input<typeof releaseSearch> & SearchSchemaInput) => releaseSearch.parse(s),
});

const inboxSearch = z.object({
  item: z.coerce.number().optional().catch(undefined),
  agent: z.string().optional().catch(undefined),
  show: z.enum(["open", "decided"]).catch("open").default("open"),
});
const inboxRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/inbox", component: InboxPage,
  validateSearch: (s: z.input<typeof inboxSearch> & SearchSchemaInput) => inboxSearch.parse(s),
});

const librarySearch = z.object({ agent: z.string().optional().catch(undefined) });
const libraryRoute = createRoute({
  getParentRoute: () => rootRoute, path: "/library", component: LibraryPage,
  validateSearch: (s: z.input<typeof librarySearch> & SearchSchemaInput) => librarySearch.parse(s),
});

const routeTree = rootRoute.addChildren([indexRoute, agentsRoute, agentRoute, releaseRoute, inboxRoute, libraryRoute]);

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
