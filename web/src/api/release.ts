// W4's server data: decisions after a run (exceptions, reviews), comparison with the approved
// release, exports, quick checks, schedules, audit packs and the deploy gate. The backend and the
// harness decide everything; these hooks only fetch, cache and send what a person chose.
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as sdk from "./gen/sdk.gen";
import type { AgentScheduleIn, ReleaseReviewIn, WaiverRequestIn } from "./gen/types.gen";
import { sessionQuery } from "./queries";

const LIVE = 30_000;

function useToken() {
  return useQuery(sessionQuery).data?.token ?? "";
}

export const decisionsQuery = (releaseId: string) => queryOptions({
  queryKey: ["w4", "decisions", releaseId],
  queryFn: async () => (await sdk.decisionsApiReleasesReleaseIdDecisionsGet({ path: { release_id: releaseId }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const compareQuery = (releaseId: string, against?: string) => queryOptions({
  queryKey: ["w4", "compare", releaseId, against ?? ""],
  queryFn: async () => (await sdk.compareReleaseApiReleasesReleaseIdCompareGet({
    path: { release_id: releaseId }, query: against ? { with: against } : {}, throwOnError: true,
  })).data,
});

export const changesQuery = (agent: string) => queryOptions({
  queryKey: ["w4", "changes", agent],
  queryFn: async () => (await sdk.changesApiAgentsNameChangesGet({ path: { name: agent }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const schedulesQuery = (agent: string) => queryOptions({
  queryKey: ["w4", "schedules", agent],
  queryFn: async () => (await sdk.schedulesApiAgentsNameSchedulesGet({ path: { name: agent }, throwOnError: true })).data,
});

export const auditPacksQuery = (agent: string) => queryOptions({
  queryKey: ["w4", "audit-packs", agent],
  queryFn: async () => (await sdk.auditPacksApiAgentsNameAuditPacksGet({ path: { name: agent }, throwOnError: true })).data,
  refetchInterval: 10_000,
});

export const deployGateQuery = (agent: string) => queryOptions({
  queryKey: ["w4", "deploy-gate", agent],
  queryFn: async () => (await sdk.deployGateViewApiAgentsNameDeployGateGet({ path: { name: agent }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const rescoresQuery = (agent: string) => queryOptions({
  queryKey: ["w4", "rescores", agent],
  queryFn: async () => (await sdk.rescoresApiAgentsNameRescoresGet({ path: { name: agent }, throwOnError: true })).data,
});

export const quickCheckQuery = (agent: string, tree: string) => queryOptions({
  queryKey: ["w4", "quick-check", agent, tree],
  queryFn: async () => (await sdk.smokeApiGateSmokeGet({ query: { agent, tree }, throwOnError: true })).data,
  enabled: /^[0-9a-f]{40}$/.test(tree),
});

export function useRequestException(releaseId: string) {
  const token = useToken(), qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: WaiverRequestIn) => (await sdk.requestExceptionApiReleasesReleaseIdExceptionsPost({
      path: { release_id: releaseId }, body, headers: { "X-EvalGo-Token": token }, throwOnError: true,
    })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["w4", "decisions", releaseId] }),
  });
}

export function useDecideException(releaseId: string) {
  const token = useToken(), qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, action }: { id: number; action: "approve" | "reject" }) =>
      (await sdk.decideExceptionApiExceptionsExcIdPost({
        path: { exc_id: id }, body: { action, note: "" }, headers: { "X-EvalGo-Token": token }, throwOnError: true,
      })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["w4", "decisions", releaseId] }),
  });
}

export function useDecideReview(releaseId: string) {
  const token = useToken(), qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ReleaseReviewIn) => (await sdk.decideReviewApiReleasesReleaseIdReviewPost({
      path: { release_id: releaseId }, body, headers: { "X-EvalGo-Token": token }, throwOnError: true,
    })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["w4", "decisions", releaseId] }),
  });
}

export function useSetSchedule(agent: string) {
  const token = useToken(), qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ trigger, body }: { trigger: "change" | "daily" | "weekly" | "backfill"; body: AgentScheduleIn }) =>
      (await sdk.setScheduleApiAgentsNameSchedulesTriggerPut({
        path: { name: agent, trigger }, body, headers: { "X-EvalGo-Token": token }, throwOnError: true,
      })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["w4", "schedules", agent] }),
  });
}

export function useMakeAuditPack(agent: string) {
  const token = useToken(), qc = useQueryClient();
  return useMutation({
    mutationFn: async () => (await sdk.makeAuditPackApiAgentsNameAuditPacksPost({
      path: { name: agent }, headers: { "X-EvalGo-Token": token }, throwOnError: true,
    })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["w4", "audit-packs", agent] }),
  });
}

export function usePromote(agent: string) {
  const token = useToken(), qc = useQueryClient();
  return useMutation({
    mutationFn: async (releaseId: string) => (await sdk.promoteApiReleasesReleaseIdPromotePost({
      path: { release_id: releaseId }, headers: { "X-EvalGo-Token": token }, throwOnError: true,
    })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["w4", "deploy-gate", agent] }),
  });
}

export function useRescore(agent: string) {
  const token = useToken(), qc = useQueryClient();
  return useMutation({
    mutationFn: async () => (await sdk.startApiJobsPost({
      body: { kind: "rescore", agent }, headers: { "X-EvalGo-Token": token }, throwOnError: true,
    })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["w4", "rescores", agent] }),
  });
}
