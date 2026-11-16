// Server data for every screen, through the client generated from FastAPI's schema.
// The backend decides everything; these hooks only fetch and cache (decision 006).
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { client } from "./gen/client.gen";
import * as sdk from "./gen/sdk.gen";
import type { ConnectIn, FeedbackIn, GithubConnectionIn, InboxDecision, JobIn } from "./gen/types.gen";

client.setConfig({ baseUrl: "" });
// Keep the HTTP status on errors, so a screen can show "denied" as its own state (UX §15).
client.interceptors.error.use((error, response) =>
  error && typeof error === "object" ? { ...error, status: response?.status } : error);

/** Lists refresh on their own, so a decision that lands while you watch shows up. */
const LIVE = 30_000;

export type Lens = "everyone" | "developer" | "domain" | "release" | "platform" | "auditor";
export type AgentsSearch = { view: "all" | "attention"; q: string; sort: "name" | "decision" | "evaluated"; lens: Lens };
export type ReleaseKind = "all" | "real" | "practice" | "selftest";

export const sessionQuery = queryOptions({
  queryKey: ["session"],
  queryFn: async () => (await sdk.sessionApiSessionGet({ throwOnError: true })).data,
  staleTime: Infinity,
});

export const agentsQuery = (search: AgentsSearch) => queryOptions({
  queryKey: ["agents", search],
  queryFn: async () => (await sdk.agentsApiAgentsGet({ query: search, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const agentQuery = (name: string) => queryOptions({
  queryKey: ["agent", name],
  queryFn: async () => (await sdk.agentApiAgentsNameGet({ path: { name }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const agentReleasesQuery = (name: string, kind: ReleaseKind) => queryOptions({
  queryKey: ["agent-releases", name, kind],
  queryFn: async () =>
    (await sdk.agentReleasesApiAgentsNameReleasesGet({ path: { name }, query: { kind }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const releaseQuery = (id: string) => queryOptions({
  queryKey: ["release", id],
  queryFn: async () => (await sdk.releaseApiReleasesReleaseIdGet({ path: { release_id: id }, throwOnError: true })).data,
});

export const trialQuery = (releaseId: string, trialId: string) => queryOptions({
  queryKey: ["trial", releaseId, trialId],
  queryFn: async () =>
    (await sdk.trialApiReleasesReleaseIdTrialsTrialIdGet({
      path: { release_id: releaseId, trial_id: trialId }, throwOnError: true,
    })).data,
});

export const inboxQuery = queryOptions({
  queryKey: ["inbox"],
  queryFn: async () => (await sdk.inboxApiInboxGet({ throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const inboxCountQuery = queryOptions({
  queryKey: ["inbox-count"],
  queryFn: async () => (await sdk.inboxCountApiInboxCountGet({ throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const libraryQuery = queryOptions({
  queryKey: ["library"],
  queryFn: async () => (await sdk.libraryApiLibraryGet({ throwOnError: true })).data,
});

export const searchQuery = (q: string) => queryOptions({
  queryKey: ["search", q],
  queryFn: async () => (await sdk.searchApiSearchGet({ query: { q }, throwOnError: true })).data,
  staleTime: 10_000,
});

function useToken() {
  return useQuery(sessionQuery).data?.token ?? "";
}

/** Approve or reject an Inbox item. It can't be undone in the app, so screens ask first. */
export function useDecide() {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: async ({ id, decision }: { id: number; decision: InboxDecision["decision"] }) =>
      (await sdk.decideApiInboxItemIdPost({
        path: { item_id: id }, body: { decision }, headers: { "X-EvalGo-Token": token }, throwOnError: true,
      })).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["inbox"] });
      qc.invalidateQueries({ queryKey: ["inbox-count"] });
      qc.invalidateQueries({ queryKey: ["library"] });
      ["home", "setup", "agent"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));   // counts and setup steps move
    },
  });
}

/** A person's view on a finding; recorded next to the result, never changes the decision. */
export function useFeedback(releaseId: string) {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: async (body: FeedbackIn) =>
      (await sdk.feedbackApiReleasesReleaseIdFeedbackPost({
        path: { release_id: releaseId }, body, headers: { "X-EvalGo-Token": token }, throwOnError: true,
      })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["release", releaseId] }),
  });
}

/** The HTTP status an API error came with, if any. */
export function errorStatus(error: unknown): number | undefined {
  return error && typeof error === "object" && "status" in error && typeof error.status === "number" ? error.status : undefined;
}

/** FastAPI errors carry a plain-language `detail`; anything else falls back to its text. */
export function errorText(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error && typeof error.detail === "string") return error.detail;
  if (error instanceof Error) return error.message;
  return "Something went wrong talking to EvalGo.";
}

// --- runs started from the app (decision 007) ----------------------------------------

export const preflightQuery = (name: string) => queryOptions({
  queryKey: ["preflight", name],
  queryFn: async () => (await sdk.preflightApiAgentsNamePreflightGet({ path: { name }, throwOnError: true })).data,
});

/** Polls fast while a job is moving, slowly otherwise. */
export const jobsQuery = (agent?: string) => queryOptions({
  queryKey: ["jobs", agent ?? "all"],
  queryFn: async () => (await sdk.listJobsApiJobsGet({ query: { agent, limit: 10 }, throwOnError: true })).data,
  refetchInterval: (q) => (q.state.data?.some((j) => j.active) ? 2_000 : 15_000),
});

export function useStartJob() {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: async (body: JobIn) =>
      (await sdk.startApiJobsPost({ body, headers: { "X-EvalGo-Token": token }, throwOnError: true })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["jobs"] }),
  });
}

export function useCancelJob() {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: async (id: string) =>
      (await sdk.cancelApiJobsJobIdCancelPost({ path: { job_id: id }, headers: { "X-EvalGo-Token": token }, throwOnError: true })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["jobs"] }),
  });
}

// --- connecting CI on GitHub (decisions 008, 008a) --------------------------------------

export const ciQuery = (name: string) => queryOptions({
  queryKey: ["ci", name],
  queryFn: async () => (await sdk.ciViewApiAgentsNameCiGet({ path: { name }, throwOnError: true })).data,
  refetchInterval: LIVE,
});

function useCiMutation<T>(fn: (token: string, body: T) => Promise<unknown>) {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: (body: T) => fn(token, body),
    onSuccess: () => ["ci", "agent", "agents"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
}

export function useConnectGithub(name: string) {
  return useCiMutation<GithubConnectionIn>(async (token, body) =>
    (await sdk.connectGithubApiAgentsNameCiGithubPut({ path: { name }, body, headers: { "X-EvalGo-Token": token }, throwOnError: true })).data);
}

export function useDisconnectCi(name: string) {
  return useCiMutation<void>(async (token) =>
    (await sdk.disconnectApiAgentsNameCiDelete({ path: { name }, headers: { "X-EvalGo-Token": token }, throwOnError: true })).data);
}

// --- connecting an agent (UX §5.1; O24) ---------------------------------------------------

export const sourcesQuery = queryOptions({
  queryKey: ["connect-sources"],
  queryFn: async () => (await sdk.sourcesApiConnectSourcesGet({ throwOnError: true })).data,
});

export function useConnectAgent() {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: async (body: ConnectIn) =>
      (await sdk.connectApiConnectPost({ body, headers: { "X-EvalGo-Token": token }, throwOnError: true })).data,
    onSuccess: () => ["jobs", "agents", "connect-sources"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
}

export const snippetsQuery = (name: string) => queryOptions({
  queryKey: ["gate-snippets", name],
  queryFn: async () => (await sdk.snippetsApiAgentsNameGateSnippetsGet({ path: { name }, throwOnError: true })).data,
  staleTime: Infinity,
});

export const pathCheckQuery = (path: string) => queryOptions({
  queryKey: ["connect-path", path],
  queryFn: async () => (await sdk.checkPathApiConnectPathGet({ query: { path }, throwOnError: true })).data,
  staleTime: 5_000,
});

export function useEditScenario(agent: string) {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: async ({ id, turns }: { id: string; turns: string[] }) =>
      (await sdk.editScenarioApiAgentsNameScenariosScenarioIdPut({
        path: { name: agent, scenario_id: id }, body: { turns }, headers: { "X-EvalGo-Token": token }, throwOnError: true,
      })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agent", agent] }),
  });
}
