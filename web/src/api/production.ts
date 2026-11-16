// Server data for the Live and Improve tabs (W5: production and learning). The backend decides
// every outcome, finding status and safeguard state; these hooks fetch, cache and send the token.
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as sdk from "./gen/sdk.gen";
import type {
  CaseDecision, ContainmentIn, FindingAction, GuardIn, GuardStep, KeyIn, PolicyIn, PrIn, ReevaluateIn, TrafficIn, VerdictIn,
} from "./gen/types.gen";
import { sessionQuery } from "./queries";

const LIVE = 10_000;

function useToken() {
  return useQuery(sessionQuery).data?.token ?? "";
}

function headers(token: string) {
  return { "X-EvalGo-Token": token };
}

export const productionQuery = (name: string, hours: number) => queryOptions({
  queryKey: ["production", name, hours],
  queryFn: async () => (await sdk.productionHomeApiAgentsNameProductionGet({ path: { name }, query: { hours }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const productionConversationsQuery = (name: string, hours: number, only: "all" | "failed" | "sampled", check?: string) =>
  queryOptions({
    queryKey: ["production-conversations", name, hours, only, check ?? null],
    queryFn: async () => (await sdk.productionConversationsApiAgentsNameProductionConversationsGet({
      path: { name }, query: { hours, only, check }, throwOnError: true,
    })).data,
    refetchInterval: LIVE,
  });

export const productionConversationQuery = (agent: string, conversation: string) => queryOptions({
  queryKey: ["production-conversation", agent, conversation],
  queryFn: async () => (await sdk.productionConversationApiProductionAgentConversationsConversationGet({
    path: { agent, conversation }, throwOnError: true,
  })).data,
});

export const orgProductionQuery = (hours = 24) => queryOptions({
  queryKey: ["production-org", hours],
  queryFn: async () => (await sdk.productionOrgApiProductionGet({ query: { hours }, throwOnError: true })).data,
  refetchInterval: 30_000,
});

export const policyQuery = (name: string) => queryOptions({
  queryKey: ["monitoring-policy", name],
  queryFn: async () => (await sdk.getPolicyApiAgentsNameProductionPolicyGet({ path: { name }, throwOnError: true })).data,
});

export const findingsQuery = (name: string, status?: string) => queryOptions({
  queryKey: ["findings", name, status ?? null],
  queryFn: async () => (await sdk.listFindingsApiAgentsNameFindingsGet({ path: { name }, query: { status }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const findingQuery = (id: number) => queryOptions({
  queryKey: ["finding", id],
  queryFn: async () => (await sdk.getFindingApiFindingsFindingIdGet({ path: { finding_id: id }, throwOnError: true })).data,
});

export const safeguardsQuery = (name: string) => queryOptions({
  queryKey: ["safeguards", name],
  queryFn: async () => (await sdk.getSafeguardsApiAgentsNameSafeguardsGet({ path: { name }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const keysQuery = (name: string) => queryOptions({
  queryKey: ["ingest-keys", name],
  queryFn: async () => (await sdk.listKeysApiAgentsNameProductionKeysGet({ path: { name }, throwOnError: true })).data,
});

export const improveQuery = (name: string, show: "open" | "all") => queryOptions({
  queryKey: ["improve", name, show],
  queryFn: async () => (await sdk.improveApiAgentsNameImproveGet({ path: { name }, query: { show }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const historyQuery = (agent?: string) => queryOptions({
  queryKey: ["learning-history", agent ?? null],
  queryFn: async () => (await sdk.historyApiLearningHistoryGet({ query: { agent }, throwOnError: true })).data,
});

export const patternsQuery = queryOptions({
  queryKey: ["learning-patterns"],
  queryFn: async () => (await sdk.patternsApiLearningPatternsGet({ throwOnError: true })).data,
});

export const verdictMarksQuery = (name: string) => queryOptions({
  queryKey: ["verdict-marks", name],
  queryFn: async () => (await sdk.verdictMarksApiAgentsNameVerdictsGet({ path: { name }, throwOnError: true })).data,
});

/** After any change: everything production and learning shows for this agent. */
function useRefresh() {
  const qc = useQueryClient();
  return () => ["production", "production-conversations", "findings", "finding", "safeguards", "improve", "learning-history",
    "learning-patterns", "monitoring-policy", "verdict-marks", "ingest-keys", "jobs"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
}

export function useFindingAction() {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async ({ id, body }: { id: number; body: FindingAction }) =>
      (await sdk.findingActionApiFindingsFindingIdActionsPost({ path: { finding_id: id }, body, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useProposeCase() {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (id: number) =>
      (await sdk.proposeCaseApiFindingsFindingIdRegressionCasePost({ path: { finding_id: id }, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useDecideCase() {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async ({ id, body }: { id: number; body: CaseDecision }) =>
      (await sdk.decideCaseApiLearningItemIdCasePost({ path: { item_id: id }, body, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useProposeFix() {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (id: number) =>
      (await sdk.proposeFixApiFindingsFindingIdFixPost({ path: { finding_id: id }, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useFixStep() {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (a: { id: number; step: "pr"; body: PrIn } | { id: number; step: "reevaluate"; body: ReevaluateIn }
      | { id: number; step: "measure" } | { id: number; step: "reject"; reason: string }) => {
      const base = { path: { item_id: a.id }, headers: headers(token), throwOnError: true } as const;
      if (a.step === "pr") return (await sdk.linkPrApiLearningItemIdPrPost({ ...base, body: a.body })).data;
      if (a.step === "reevaluate") return (await sdk.reevaluateApiLearningItemIdReevaluatePost({ ...base, body: a.body })).data;
      if (a.step === "reject") return (await sdk.rejectFixApiLearningItemIdRejectPost({ ...base, body: { reason: a.reason } })).data;
      return (await sdk.measureApiLearningItemIdMeasurePost({ ...base, body: {} })).data;
    },
    onSuccess: refresh,
  });
}

export function useMarkVerdict() {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (body: VerdictIn) =>
      (await sdk.markVerdictApiVerdictsPost({ body, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useDecidePattern() {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async ({ id, decision, reason }: { id: number; decision: "approve" | "reject"; reason: string }) =>
      (await sdk.decidePatternApiLearningPatternsPatternIdPost({
        path: { pattern_id: id }, body: { decision, reason }, headers: headers(token), throwOnError: true,
      })).data,
    onSuccess: refresh,
  });
}

export function useSavePolicy(name: string) {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (body: PolicyIn) =>
      (await sdk.putPolicyApiAgentsNameProductionPolicyPut({ path: { name }, body, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useJudgeNow(name: string) {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async () =>
      (await sdk.judgeNowApiAgentsNameProductionJudgeNowPost({ path: { name }, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useStartTraffic(name: string) {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (body: TrafficIn) =>
      (await sdk.startTrafficApiAgentsNameProductionTrafficPost({ path: { name }, body, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useNewKey(name: string) {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (body: KeyIn) =>
      (await sdk.newKeyApiAgentsNameProductionKeysPost({ path: { name }, body, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useRevokeKey() {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (id: string) =>
      (await sdk.revokeApiProductionKeysKeyIdRevokePost({ path: { key_id: id }, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useGuard(name: string) {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (a: { kind: "draft"; body: GuardIn } | { kind: "step"; body: GuardStep }) =>
      a.kind === "draft"
        ? (await sdk.draftGuardApiAgentsNameSafeguardsGuardPost({ path: { name }, body: a.body, headers: headers(token), throwOnError: true })).data
        : (await sdk.guardStepApiAgentsNameSafeguardsGuardStepPost({ path: { name }, body: a.body, headers: headers(token), throwOnError: true })).data,
    onSuccess: refresh,
  });
}

export function useContainment(name: string) {
  const token = useToken();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: async (a: { kind: "request"; body: ContainmentIn } | { kind: "decide"; id: number; decision: "approve" | "reject" }) =>
      a.kind === "request"
        ? (await sdk.requestContainmentApiAgentsNameSafeguardsContainmentPost({ path: { name }, body: a.body, headers: headers(token), throwOnError: true })).data
        : (await sdk.decideContainmentApiSafeguardsContainmentCidPost({
          path: { cid: a.id }, body: { decision: a.decision }, headers: headers(token), throwOnError: true,
        })).data,
    onSuccess: refresh,
  });
}
