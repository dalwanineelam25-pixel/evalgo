// Server data for the persona homes, the Add agent setup and the Traces tab (W1).
// The backend decides every status; these hooks only fetch, cache and send the token.
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as sdk from "./gen/sdk.gen";
import { sessionQuery } from "./queries";
import type { Persona } from "@/lib/persona";

const LIVE = 30_000;

export const homeQuery = (persona: Persona, filter?: string, q = "") => queryOptions({
  queryKey: ["home", persona, filter ?? null, q],
  queryFn: async () => (await sdk.homeApiHomeGet({ query: { as: persona, filter, q }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

/** Names and decisions only, for the sidebar on every page. */
export const agentsSummaryQuery = queryOptions({
  queryKey: ["agents-summary"],
  queryFn: async () => (await sdk.agentsSummaryApiAgentsSummaryGet({ throwOnError: true })).data,
  refetchInterval: LIVE,
});

/** Polls fast while a step's job is moving. */
export const setupQuery = (name: string) => queryOptions({
  queryKey: ["setup", name],
  queryFn: async () => (await sdk.getSetupApiAgentsNameSetupGet({ path: { name }, throwOnError: true })).data,
  refetchInterval: (q) => (q.state.data?.steps.some((s) => s.status === "running") ? 2_000 : 10_000),
  retry: (n, e) => n < 1 && !(e && typeof e === "object" && "detail" in e),
});

export const tracesQuery = (name: string, kind: "all" | "real" | "practice" | "selftest", show: "all" | "failed" | "stopped", q: string) =>
  queryOptions({
    queryKey: ["traces", name, kind, show, q],
    queryFn: async () => (await sdk.tracesApiAgentsNameTracesGet({ path: { name }, query: { kind, show, q }, throwOnError: true })).data,
    refetchInterval: LIVE,
  });

/** How EvalGo calls an agent connected from its repository, and whether the test conversation worked. */
export const contractQuery = (name: string) => queryOptions({
  queryKey: ["contract", name],
  queryFn: async () => (await sdk.contractApiAgentsNameContractGet({ path: { name }, throwOnError: true })).data,
  retry: false,
});

/** The model names EvalGo's gateway serves; any other name is refused. */
export const gatewayModelsQuery = queryOptions({
  queryKey: ["gateway-models"],
  queryFn: async () => (await sdk.getGatewayModelsApiGatewayModelsGet({ throwOnError: true })).data.names,
  staleTime: Infinity,
});

function useToken() {
  return useQuery(sessionQuery).data?.token ?? "";
}

function refresh(qc: ReturnType<typeof useQueryClient>, name: string) {
  ["setup", "home", "agent"].forEach((k) => qc.invalidateQueries({ queryKey: k === "home" ? [k] : [k, name] }));
}

export function useConfirmBrief(name: string) {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: async (note: string) =>
      (await sdk.confirmBriefApiAgentsNameBriefConfirmPost({
        path: { name }, body: { note }, headers: { "X-EvalGo-Token": token }, throwOnError: true,
      })).data,
    onSuccess: (data) => { qc.setQueryData(["setup", name], data); refresh(qc, name); },
  });
}

export function useSkipStep(name: string) {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: async ({ step, undo = false }: { step: "tracing" | "gate"; undo?: boolean }) => {
      const opts = { path: { name, step }, headers: { "X-EvalGo-Token": token }, throwOnError: true } as const;
      return (undo ? await sdk.undoSkipApiAgentsNameSetupStepSkipDelete(opts) : await sdk.skipStepApiAgentsNameSetupStepSkipPost(opts)).data;
    },
    onSuccess: (data) => { qc.setQueryData(["setup", name], data); refresh(qc, name); },
  });
}

// --- who is signed in and what they may see (W6's /api/auth/me) -----------------------------

export const meQuery = queryOptions({
  queryKey: ["me"],
  queryFn: async () => (await sdk.meApiAuthMeGet({ throwOnError: true })).data as Awaited<ReturnType<typeof sdk.meApiAuthMeGet>>["data"] & { personas?: string[] },
  staleTime: 60_000,
});

export const settingsOverviewQuery = queryOptions({
  queryKey: ["settings-overview"],
  queryFn: async () => (await sdk.overviewApiSettingsOverviewGet({ throwOnError: true })).data as { sections?: unknown[] },
  staleTime: 60_000,
  retry: false,
});

export function useSignOut() {
  const token = useToken();
  return useMutation({
    mutationFn: async () => { await sdk.logoutApiAuthLogoutPost({ headers: { "X-EvalGo-Token": token }, throwOnError: true }); },
  });
}
