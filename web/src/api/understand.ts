// W2's server data: the cited brief, documents, consent, source mapping, observed coverage,
// black-box connections and the skill. The backend decides every status; these hooks only
// fetch, cache and send what a person chose.
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as sdk from "./gen/sdk.gen";
import type { BlackBoxEndpointIn, ClaimReviewIn } from "./gen/types.gen";
import { sessionQuery } from "./queries";

function useToken() {
  return useQuery(sessionQuery).data?.token ?? "";
}

const LIVE = 30_000;
const H = (token: string) => ({ "X-EvalGo-Token": token });

export const briefQuery = (agent: string) => queryOptions({
  queryKey: ["w2", "brief", agent],
  queryFn: async () => (await sdk.getBriefApiUnderstandAgentBriefGet({ path: { agent }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const documentsQuery = (agent: string) => queryOptions({
  queryKey: ["w2", "documents", agent],
  queryFn: async () => (await sdk.listDocumentsApiUnderstandAgentDocumentsGet({ path: { agent }, throwOnError: true })).data,
});

export const consentPlanQuery = (agent: string) => queryOptions({
  queryKey: ["w2", "consent", agent],
  queryFn: async () => (await sdk.consentPlanApiUnderstandAgentConsentGet({ path: { agent }, throwOnError: true })).data,
});

export const mappingQuery = (agent: string) => queryOptions({
  queryKey: ["w2", "mapping", agent],
  queryFn: async () => (await sdk.getMappingApiUnderstandAgentMappingGet({ path: { agent }, throwOnError: true })).data,
});

export const coverageQuery = (agent: string) => queryOptions({
  queryKey: ["w2", "coverage", agent],
  queryFn: async () => (await sdk.getCoverageApiUnderstandAgentCoverageGet({ path: { agent }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const connectionQuery = (agent: string) => queryOptions({
  queryKey: ["w2", "connection", agent],
  queryFn: async () => (await sdk.connectionApiUnderstandAgentConnectionGet({ path: { agent }, throwOnError: true })).data,
});

export const skillQuery = (assistant: "claude-code" | "cursor" | "other") => queryOptions({
  queryKey: ["w2", "skill", assistant],
  queryFn: async () => (await sdk.getSkillApiIntegrateSkillGet({ query: { assistant }, throwOnError: true })).data,
  staleTime: Infinity,
});

function useW2<T, R>(fn: (token: string, body: T) => Promise<R>, refresh: string[][]) {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: (body: T) => fn(token, body),
    onSuccess: () => refresh.forEach((queryKey) => qc.invalidateQueries({ queryKey })),
  });
}

export function useAnswerClaim(agent: string) {
  return useW2(async (token, b: { id: string } & ClaimReviewIn) =>
    (await sdk.answerClaimApiUnderstandAgentClaimsClaimIdPost({
      path: { agent, claim_id: b.id }, body: { decision: b.decision, note: b.note, text: b.text }, headers: H(token), throwOnError: true,
    })).data, [["w2", "brief", agent], ["setup"]]);
}

export function useAttachDocument(agent: string) {
  return useW2(async (token, b: { name: string; text: string; approved: boolean }) =>
    (await sdk.attachDocumentApiUnderstandAgentDocumentsPost({ path: { agent }, body: b, headers: H(token), throwOnError: true })).data,
  [["w2", "documents", agent], ["w2", "brief", agent], ["w2", "consent", agent]]);
}

export function useChangeDocument(agent: string) {
  return useW2(async (token, b: { id: string; approved?: boolean; remove?: boolean }) =>
    (await sdk.changeDocumentApiUnderstandAgentDocumentsDocIdPost({
      path: { agent, doc_id: b.id }, body: { approved: b.approved, remove: b.remove ?? false }, headers: H(token), throwOnError: true,
    })).data, [["w2", "documents", agent], ["w2", "brief", agent], ["w2", "consent", agent]]);
}

export function useDraft(agent: string) {
  return useW2(async (token, plan: string) =>
    (await sdk.agreeAndDraftApiUnderstandAgentDraftPost({ path: { agent }, body: { plan }, headers: H(token), throwOnError: true })).data,
  [["w2", "consent", agent], ["jobs"], ["setup"]]);
}

export function useConfirmMapping(agent: string) {
  return useW2(async (token, b: { tool: string; capability: string }) =>
    (await sdk.confirmMappingApiUnderstandAgentMappingToolPost({
      path: { agent, tool: b.tool }, body: { capability: b.capability }, headers: H(token), throwOnError: true,
    })).data, [["w2", "mapping", agent]]);
}

export function useTestEndpoint() {
  return useW2(async (token, b: BlackBoxEndpointIn) =>
    (await sdk.testEndpointApiConnectEndpointTestPost({ body: b, headers: H(token), throwOnError: true })).data, []);
}

export function useConnectEndpoint() {
  return useW2(async (token, b: BlackBoxEndpointIn) =>
    (await sdk.connectEndpointApiConnectEndpointPost({ body: b, headers: H(token), throwOnError: true })).data, [["agents"], ["home"]]);
}

export function useImportTraces(agent: string) {
  return useW2(async (token, b: { name: string; content: string; title?: string }) =>
    (await sdk.importTracesApiUnderstandAgentTracesPost({ path: { agent }, body: b, headers: H(token), throwOnError: true })).data,
  [["w2", "connection", agent], ["w2", "coverage", agent], ["w2", "brief", agent], ["agents"]]);
}

export const fanoutQuery = (destination: "langfuse" | "langsmith" | "datadog" | "otlp", endpoint?: string) => queryOptions({
  queryKey: ["w2", "fanout", destination, endpoint ?? ""],
  queryFn: async () => (await sdk.fanoutConfigApiIntegrateFanoutGet({ query: { destination, endpoint: endpoint || undefined }, throwOnError: true })).data,
  retry: false,
});

export function useConnectPlatform() {
  return useW2(async (token, b: { name: string; title: string; platform: "aws-bedrock" | "azure-foundry"; definition: Record<string, unknown> }) =>
    (await sdk.connectPlatformApiConnectPlatformPost({ body: b, headers: H(token), throwOnError: true })).data, [["agents"], ["home"]]);
}
