// The workspace's URL state, for every tab: read it, and change part of it.
import { getRouteApi } from "@tanstack/react-router";

export const AGENT_TABS = ["overview", "evaluation", "runs", "traces", "gate", "live", "improve"] as const;

export const agentRoute = getRouteApi("/agents/$name");
export type AgentSearch = ReturnType<typeof agentRoute.useSearch>;

export function useAgentNav() {
  const navigate = agentRoute.useNavigate();
  return (patch: Partial<AgentSearch>, replace = false) => navigate({ search: (s) => ({ ...s, ...patch }), replace });
}

/** Open a test conversation's trace in the drawer, from any tab. */
export const traceKey = (releaseId: string, trialId: string) => `${releaseId}/${trialId}`;
