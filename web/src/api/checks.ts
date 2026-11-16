// W3's server data: the Library, each agent's plan and check cards, judges and the golden
// set. The backend decides everything (trust, enforcement, holdout visibility); these hooks
// only fetch, cache and send what a person chose.
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as sdk from "./gen/sdk.gen";
import type { LibAdoptIn, LibDraftDecision, LibDraftIn, LibExceptionIn, GoldenKindIn, JudgeLabelIn, JudgeNewIn, GoldenPackIn, LibPromoteIn, JudgeReviewIn } from "./gen/types.gen";
import { sessionQuery } from "./queries";

const LIVE = 30_000;

export const catalogQuery = queryOptions({
  queryKey: ["w3", "catalog"],
  queryFn: async () => (await sdk.catalogApiLibraryCatalogGet({ throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const evaluatorsQuery = queryOptions({
  queryKey: ["w3", "evaluators"],
  queryFn: async () => (await sdk.evaluatorsApiLibraryEvaluatorsGet({ throwOnError: true })).data,
  staleTime: Infinity,
});

export const objectQuery = (kind: string, oid: string, version: string) => queryOptions({
  queryKey: ["w3", "object", kind, oid, version],
  queryFn: async () => (await sdk.objectDetailApiLibraryObjectsKindOidVersionGet({ path: { kind, oid, version }, throwOnError: true })).data,
});

export const planQuery = (name: string) => queryOptions({
  queryKey: ["w3", "plan", name],
  queryFn: async () => (await sdk.planApiAgentsNamePlanGet({ path: { name }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const impactQuery = (name: string, kind: string, id: string, version: string) => queryOptions({
  queryKey: ["w3", "impact", name, kind, id, version],
  queryFn: async () => (await sdk.impactApiAgentsNamePlanImpactGet({ path: { name }, query: { kind, id, version }, throwOnError: true })).data,
});

export const draftsQuery = (name: string) => queryOptions({
  queryKey: ["w3", "drafts", name],
  queryFn: async () => (await sdk.draftsApiAgentsNameChecksDraftsGet({ path: { name }, throwOnError: true })).data,
});

export const goldenQuery = (name: string) => queryOptions({
  queryKey: ["w3", "golden", name],
  queryFn: async () => (await sdk.goldenSetApiAgentsNameGoldenGet({ path: { name }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const coverageQuery = (name: string) => queryOptions({
  queryKey: ["w3", "coverage", name],
  queryFn: async () => (await sdk.coverageApiAgentsNameGoldenCoverageGet({ path: { name }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const qualityQuery = (name: string) => queryOptions({
  queryKey: ["w3", "quality", name],
  queryFn: async () => (await sdk.qualityApiAgentsNameGoldenQualityGet({ path: { name }, throwOnError: true })).data,
});

export const holdoutQuery = (name: string) => queryOptions({
  queryKey: ["w3", "holdout", name],
  queryFn: async () => (await sdk.holdoutApiAgentsNameGoldenHoldoutGet({ path: { name }, throwOnError: true })).data,
});

export const judgesQuery = queryOptions({
  queryKey: ["w3", "judges"],
  queryFn: async () => (await sdk.listJudgesApiJudgesGet({ throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const judgeQuery = (oid: string, agent?: string) => queryOptions({
  queryKey: ["w3", "judge", oid, agent ?? ""],
  queryFn: async () => (await sdk.judgeApiJudgesOidGet({ path: { oid }, query: agent ? { agent } : {}, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const judgeQueueQuery = (oid: string) => queryOptions({
  queryKey: ["w3", "queue", oid],
  queryFn: async () => (await sdk.queueApiJudgesOidQueueGet({ path: { oid }, throwOnError: true })).data,
});

function useHeaders() {
  const token = useQuery(sessionQuery).data?.token ?? "";
  return { "X-EvalGo-Token": token };
}

/** Every W3 change refreshes every W3 view (and the agent and Inbox views that show its effects). */
function useW3Mutation<T, R>(fn: (headers: { "X-EvalGo-Token": string }, body: T) => Promise<R>) {
  const qc = useQueryClient();
  const headers = useHeaders();
  return useMutation({
    mutationFn: (body: T) => fn(headers, body),
    onSuccess: () => ["w3", "agent", "agents", "inbox", "inbox-count", "library"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
}

export const useAdopt = (name: string) => useW3Mutation(async (headers, body: LibAdoptIn) =>
  (await sdk.adoptApiAgentsNamePlanAdoptPost({ path: { name }, body, headers, throwOnError: true })).data);

export const useRemoveCheck = (name: string) => useW3Mutation(async (headers, rule: string) =>
  (await sdk.removeApiAgentsNamePlanRemovePost({ path: { name }, body: { rule }, headers, throwOnError: true })).data);

export const useRestoreCheck = (name: string) => useW3Mutation(async (headers, rule: string) =>
  (await sdk.restoreApiAgentsNamePlanRestorePost({ path: { name }, body: { rule }, headers, throwOnError: true })).data);

export const useAskException = (name: string) => useW3Mutation(async (headers, body: LibExceptionIn) =>
  (await sdk.askExceptionApiAgentsNamePlanExceptionsPost({ path: { name }, body, headers, throwOnError: true })).data);

export const useDraftChecks = (name: string) => useW3Mutation(async (headers, body: LibDraftIn) =>
  (await sdk.draftChecksApiAgentsNameChecksDraftPost({ path: { name }, body, headers, throwOnError: true })).data);

export const useAiDraft = (name: string) => useW3Mutation(async (headers, body: LibDraftIn) =>
  (await sdk.aiDraftApiAgentsNameChecksAiDraftPost({ path: { name }, body, headers, throwOnError: true })).data);

export const useDecideDraft = (name: string) => useW3Mutation(async (headers, { id, ...body }: LibDraftDecision & { id: number }) =>
  (await sdk.decideDraftApiAgentsNameChecksDraftsDraftIdPost({ path: { name, draft_id: id }, body, headers, throwOnError: true })).data);

export const usePromote = () => useW3Mutation(async (headers, body: LibPromoteIn) =>
  (await sdk.promoteApiLibraryPromotePost({ body, headers, throwOnError: true })).data);

export const useRequestPublish = () => useW3Mutation(async (headers, o: { kind: string; oid: string; version: string }) =>
  o.kind === "judge"
    ? (await sdk.publishRequestApiJudgesOidVersionPublishRequestPost({ path: { oid: o.oid, version: o.version }, headers, throwOnError: true })).data
    : (await sdk.publishRequestApiLibraryObjectsKindOidVersionPublishRequestPost({ path: o, headers, throwOnError: true })).data);

export const useSaveDraft = () => useW3Mutation(async (headers, o: { kind: string; oid: string; fields: Record<string, unknown> }) =>
  (await sdk.saveDraftApiLibraryObjectsKindOidDraftsPost({ path: { kind: o.kind, oid: o.oid }, body: { fields: o.fields }, headers, throwOnError: true })).data);

export const useRetire = () => useW3Mutation(async (headers, o: { kind: string; oid: string; version: string; reason: string }) =>
  (await sdk.retireApiLibraryObjectsKindOidVersionRetirePost({ path: { kind: o.kind, oid: o.oid, version: o.version }, body: { reason: o.reason }, headers, throwOnError: true })).data);

export const useNewJudge = () => useW3Mutation(async (headers, body: JudgeNewIn) =>
  (await sdk.newJudgeApiJudgesPost({ body, headers, throwOnError: true })).data);

export const useTestJudge = () => useW3Mutation(async (headers, o: { oid: string; version: string; max_cost_usd: number }) =>
  (await sdk.testApiJudgesOidVersionTestPost({ path: { oid: o.oid, version: o.version }, body: { max_cost_usd: o.max_cost_usd }, headers, throwOnError: true })).data);

export const useReviewDisagreement = () => useW3Mutation(async (headers, o: JudgeReviewIn & { oid: string; version: string }) =>
  (await sdk.reviewApiJudgesOidVersionDisagreementsPost({ path: { oid: o.oid, version: o.version }, body: { case: o.case, finding: o.finding, note: o.note }, headers, throwOnError: true })).data);

export const useLabel = (oid: string) => useW3Mutation(async (headers, body: JudgeLabelIn) =>
  (await sdk.labelApiJudgesOidAnnotationsPost({ path: { oid }, body, headers, throwOnError: true })).data);

export const useRevise = () => useW3Mutation(async (headers, oid: string) =>
  (await sdk.reviseApiJudgesOidRevisePost({ path: { oid }, headers, throwOnError: true })).data);

export const useSetKind = (name: string) => useW3Mutation(async (headers, o: GoldenKindIn & { sid: string }) =>
  (await sdk.setKindApiAgentsNameGoldenSidKindPost({ path: { name, sid: o.sid }, body: { kind: o.kind, reason: o.reason }, headers, throwOnError: true })).data);

export const useRedact = (name: string) => useW3Mutation(async (headers, sid: string) =>
  (await sdk.redactApiAgentsNameGoldenSidRedactPost({ path: { name, sid }, headers, throwOnError: true })).data);

export const useAdoptPack = (name: string) => useW3Mutation(async (headers, body: GoldenPackIn) =>
  (await sdk.adoptPackApiAgentsNameGoldenPacksPost({ path: { name }, body, headers, throwOnError: true })).data);

export async function revealHoldout(name: string, sid: string, purpose: string) {
  return (await sdk.revealApiAgentsNameGoldenHoldoutSidGet({ path: { name, sid }, query: { purpose }, throwOnError: true })).data;
}

export const KIND_TITLES: Record<string, string> = {
  baseline: "Enterprise baseline", capability: "Capability pack", domain: "Domain pack", judge: "Judge",
  scenarios: "Scenario pack", release_policy: "Release policy",
};

export const HOW: Record<string, string> = {
  code: "Code", llm_rubric: "LLM judge", rule: "Rule", code_plugin: "Team code", external: "Outside scorer",
  code_and_judge: "Code + judge", llm_judge: "LLM judge",
};

/** B3: a drafted rule EvalGo can't check as written becomes a draft check in plain words, and the
 *  drafted rule leaves the queue. Refreshes the Inbox, the setup steps and the plan. */
export function usePlainWordsCheck() {
  const qc = useQueryClient();
  const headers = useHeaders();
  return useMutation({
    mutationFn: async (id: number) =>
      (await sdk.plainWordsCheckApiInboxItemsItemIdPlainWordsCheckPost({ path: { item_id: id }, headers, throwOnError: true })).data,
    onSuccess: () => ["w3", "agent", "agents", "inbox", "inbox-count", "collab-inbox", "setup", "home"]
      .forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
}

/** E2: the judge behind one of an agent's checks: trusted or not, answers to label, its Library draft. */
export const checkJudgeQuery = (name: string, rule: string) => queryOptions({
  queryKey: ["w3", "check-judge", name, rule],
  queryFn: async () => (await sdk.checkJudgeApiAgentsNameChecksRuleIdJudgeGet({ path: { name, rule_id: rule }, throwOnError: true })).data,
});

export const useJudgeTestSet = (name: string) => useW3Mutation(async (headers, rule: string) =>
  (await sdk.judgeTestSetApiAgentsNameChecksRuleIdJudgeTestSetPost({ path: { name, rule_id: rule }, headers, throwOnError: true })).data);

export const checkJudgeAnswersQuery = (name: string, rule: string) => queryOptions({
  queryKey: ["w3", "check-judge-answers", name, rule],
  queryFn: async () => (await sdk.judgeAnswersApiAgentsNameChecksRuleIdJudgeAnswersGet({ path: { name, rule_id: rule }, throwOnError: true })).data,
});

/** P6: how each check did in the agent's newest real-model run (the plan's "Last run" column). */
export const checkResultsQuery = (name: string) => queryOptions({
  queryKey: ["w3", "check-results", name],
  queryFn: async () => (await sdk.checkResultsApiAgentsNameChecksResultsGet({ path: { name }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

/** B3: give a golden conversation the values its rules need (who is signed in, which booking). */
export const useSetFields = (name: string) => useW3Mutation(async (headers, o: { sid: string; values: Record<string, string> }) =>
  (await sdk.setFieldsApiAgentsNameGoldenSidFieldsPut({ path: { name, sid: o.sid }, body: { values: o.values }, headers, throwOnError: true })).data);

/** B3: a conversation a person writes, straight into the golden set. */
export const useWriteConversation = (name: string) => useW3Mutation(async (headers, body: { goal: string; turns: string[]; expected: string; values?: Record<string, string> }) =>
  (await sdk.writeConversationApiAgentsNameGoldenNewPost({ path: { name }, body, headers, throwOnError: true })).data);

/** Correct a golden conversation's messages or expected outcome (api.edit_scenario). */
export const useEditConversation = (name: string) => useW3Mutation(async (headers, o: { sid: string; turns: string[]; goal?: string; expected?: string }) =>
  (await sdk.editScenarioApiAgentsNameScenariosScenarioIdPut({ path: { name, scenario_id: o.sid }, body: { turns: o.turns, goal: o.goal, expected: o.expected },
    headers, throwOnError: true })).data);
