// Server data for W6 screens: sign-in, the Inbox work queue, the team overview and settings.
// The backend decides every permission and status; these hooks fetch, cache and send the token.
import { queryOptions, useMutation, useQuery, useQueryClient, type QueryKey } from "@tanstack/react-query";
import * as sdk from "./gen/sdk.gen";
import type { Binding, ChannelIn, DelegationIn, DecisionIn, DeleteIn, PrivacyIn } from "./gen/types.gen";
import { sessionQuery } from "./queries";

const LIVE = 30_000;

function useToken() {
  return useQuery(sessionQuery).data?.token ?? "";
}

/** A change through the typed client, with the page token, refreshing the given queries after. */
function useChange<T, R>(fn: (headers: Record<string, string>, body: T) => Promise<R>, refresh: QueryKey[]) {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: (body: T) => fn({ "X-EvalGo-Token": token }, body),
    onSuccess: () => refresh.forEach((queryKey) => qc.invalidateQueries({ queryKey })),
  });
}

// --- who is acting ---------------------------------------------------------------------------

export const meQuery = queryOptions({
  queryKey: ["me"],
  queryFn: async () => (await sdk.meApiAuthMeGet({ throwOnError: true })).data,
  staleTime: 60_000,
});

/** True if the signed-in person holds this action anywhere (the server still checks each request). */
export function useCan(action: string): boolean {
  return useQuery(meQuery).data?.can.includes(action) ?? false;
}

export function useLogin() {
  return useChange((headers, body: { name: string; password: string }) =>
    sdk.loginApiAuthLoginPost({ body, headers, throwOnError: true }).then((r) => r.data), [["me"]]);
}

export function useFirstAdmin() {
  return useChange((headers, body: { name: string; display: string; password: string }) =>
    sdk.firstAdminApiAuthFirstAdminPost({ body, headers, throwOnError: true }).then((r) => r.data), [["me"]]);
}

export function useLogout() {
  const qc = useQueryClient();
  const token = useToken();
  return useMutation({
    mutationFn: () => sdk.logoutApiAuthLogoutPost({ headers: { "X-EvalGo-Token": token }, throwOnError: true }),
    onSuccess: () => qc.clear(),
  });
}

// --- the Inbox as a shared work queue ------------------------------------------------------------

export const collabInboxQuery = queryOptions({
  queryKey: ["collab-inbox"],
  queryFn: async () => (await sdk.itemsApiInboxItemsGet({ throwOnError: true })).data,
  refetchInterval: LIVE,
});

export const threadQuery = (id: number) => queryOptions({
  queryKey: ["collab-thread", id],
  queryFn: async () => (await sdk.threadApiInboxItemsItemIdThreadGet({ path: { item_id: id }, throwOnError: true })).data,
});

const INBOX_KEYS: QueryKey[] = [["collab-inbox"], ["inbox-count"], ["inbox"], ["library"], ["collab-thread"]];

export function useInboxDecision() {
  return useChange((headers, { id, ...body }: DecisionIn & { id: number }) =>
    sdk.decideApiInboxItemsItemIdDecisionPost({ path: { item_id: id }, body, headers, throwOnError: true }).then((r) => r.data),
  INBOX_KEYS);
}

export function useComment() {
  return useChange((headers, { id, body }: { id: number; body: string }) =>
    sdk.addCommentApiInboxItemsItemIdCommentsPost({ path: { item_id: id }, body: { body }, headers, throwOnError: true })
      .then((r) => r.data), INBOX_KEYS);
}

export function useAssign() {
  return useChange((headers, { id, owner, note }: { id: number; owner: string; note?: string }) =>
    sdk.setOwnerApiInboxItemsItemIdOwnerPut({ path: { item_id: id }, body: { owner, note: note ?? "" }, headers, throwOnError: true })
      .then((r) => r.data), INBOX_KEYS);
}

export function useDue() {
  return useChange((headers, { id, due_at }: { id: number; due_at: number | null }) =>
    sdk.setDueApiInboxItemsItemIdDuePut({ path: { item_id: id }, body: { due_at }, headers, throwOnError: true })
      .then((r) => r.data), INBOX_KEYS);
}

export function useDelegateItem() {
  return useChange((headers, { id, to, reason }: { id: number; to: string; reason: string }) =>
    sdk.delegateApiInboxItemsItemIdDelegatePost({ path: { item_id: id }, body: { to, reason }, headers, throwOnError: true })
      .then((r) => r.data), INBOX_KEYS);
}

// --- the org ------------------------------------------------------------------------------------

export type Decision = { code: string | null; label: string; sentence: string; tone: string; answer: string };
export type Gate = { connected: boolean; enforced: boolean; status: string; plain: string; note: string; tone: string };
export type Totals = {
  agents: number; gate_enforced: number; cleared: number; blocked: number; no_real_result: number; full_tracing: number;
  stale: number; critical_failing: number; reviews_open: number; reviews_overdue: number; signed: number; offline_usd: number;
  standards_behind: number;
};
export type OrgAgent = {
  agent: string; title: string; team: string; team_name: string; risk_tier: string | null; risk_source: string;
  capabilities: string[]; decision: Decision; gate: Gate; conformance: string | null; unobserved: string[];
  evaluated_at: number | null; fresh: boolean; evidence: string; expires_at: number | null; critical_failing: string[];
  reviews_open: number; reviews_overdue: number; offline_usd: number; rules_must: number; open_rules: number;
  standards_behind: string[] | null;
};
export type OrgGroup = Totals & { key: string; label: string; members: string[] };
export type Dashboard = {
  agents: OrgAgent[]; groups: { team: OrgGroup[]; risk_tier: OrgGroup[]; capability: OrgGroup[] }; totals: Totals;
  generated_at: number;
};

export const dashboardQuery = queryOptions({
  queryKey: ["org-dashboard"],
  queryFn: async () => (await sdk.dashboardApiOrgDashboardGet({ throwOnError: true })).data as unknown as Dashboard,
  refetchInterval: LIVE,
});

export const teamsQuery = queryOptions({
  queryKey: ["org-teams"],
  queryFn: async () => (await sdk.listTeamsApiOrgTeamsGet({ throwOnError: true })).data as { id: string; name: string }[],
});

export function useSetAgentOrg() {
  return useChange((headers, { name, ...body }: { name: string; team?: string; owner?: string; risk_tier?: "high" | "medium" | "low" }) =>
    sdk.setAgentOrgApiOrgAgentsNamePut({ path: { name }, body, headers, throwOnError: true }).then((r) => r.data),
  [["org-dashboard"], ["access"]]);
}

export function useAddTeam() {
  return useChange((headers, body: { id: string; name: string }) =>
    sdk.addTeamApiOrgTeamsPost({ body, headers, throwOnError: true }).then((r) => r.data), [["org-teams"], ["access"]]);
}

// --- settings: which sections this person can open ----------------------------------------------

export const settingsOverviewQuery = queryOptions({
  queryKey: ["settings-overview"],
  queryFn: async () => (await sdk.overviewApiSettingsOverviewGet({ throwOnError: true })).data as { sections: string[]; mode: string },
  staleTime: 60_000,
});

// people, roles, independence, delegation
export const accessQuery = queryOptions({
  queryKey: ["access"],
  queryFn: async () => (await sdk.accessApiAuthAccessGet({ throwOnError: true })).data,
});

export function useAddAccount() {
  return useChange((headers, body: { name: string; display: string; roles: Binding[]; password?: string }) =>
    sdk.addAccountApiAuthAccountsPost({ body, headers, throwOnError: true }).then((r) => r.data), [["access"]]);
}

export function useSetRoles() {
  return useChange((headers, { user, roles }: { user: string; roles: Binding[] }) =>
    sdk.setRolesApiAuthAccountsUserRolesPut({ path: { user }, body: { roles }, headers, throwOnError: true }).then((r) => r.data),
  [["access"], ["me"]]);
}

export function useSetDisabled() {
  return useChange((headers, { user, disabled }: { user: string; disabled: boolean }) =>
    sdk.setDisabledApiAuthAccountsUserDisabledPut({ path: { user }, body: { disabled }, headers, throwOnError: true })
      .then((r) => r.data), [["access"]]);
}

export function useSetIndependence() {
  return useChange((headers, actions: string[]) =>
    sdk.setIndependenceApiAuthIndependencePut({ body: { actions }, headers, throwOnError: true }).then((r) => r.data), [["access"]]);
}

export function useDelegate() {
  return useChange((headers, body: DelegationIn) =>
    sdk.addDelegationApiAuthDelegationsPost({ body, headers, throwOnError: true }).then((r) => r.data), [["access"], ["me"]]);
}

export function useEndDelegation() {
  return useChange((headers, id: number) =>
    sdk.endDelegationApiAuthDelegationsDelegationIdDelete({ path: { delegation_id: id }, headers, throwOnError: true })
      .then((r) => r.data), [["access"], ["me"]]);
}

// activity log
export type ActivityEvent = {
  seq: number; at: number; actor: string; actor_kind: string; action: string; label: string; outcome: string;
  status: number | null; agent: string | null; object_kind: string | null; object_id: string | null;
  method: string | null; path: string | null; detail: Record<string, unknown>; hash: string;
};
export type ActivityPage = { events: ActivityEvent[]; chain: { intact: boolean; events: number; broken_at: number | null; head: string };
  next_before: number | null };

export const activityQuery = (f: { actor?: string; agent?: string; action?: string }) => queryOptions({
  queryKey: ["activity", f],
  queryFn: async () => (await sdk.eventsApiAuditEventsGet({ query: { limit: 200, ...f }, throwOnError: true })).data as unknown as ActivityPage,
  refetchInterval: LIVE,
});

// notifications and webhooks
export type Channel = { id: number; kind: string; name: string; target: string; events: string[]; min_severity: string;
  enabled: boolean; created_by: string; created_at: number; signed: boolean };
export type Delivery = { id: number; type: string; title: string; kind: string; to: string; status: string; attempts: number;
  error: string | null; sent_at: number | null; created_at: number };
export type NotificationsView = { channels: Channel[]; deliveries: Delivery[]; counts: Record<string, number>;
  received: { id: number; channel: string; body: unknown; signature_ok: boolean; received_at: number }[];
  events: Record<string, string>; severities: string[]; sink_url: string };

export const notificationsQuery = queryOptions({
  queryKey: ["notifications"],
  queryFn: async () => (await sdk.notificationsApiSettingsNotificationsGet({ throwOnError: true })).data as unknown as NotificationsView,
  refetchInterval: 10_000,
});

export function useAddChannel() {
  return useChange((headers, body: ChannelIn) =>
    sdk.addChannelApiSettingsNotificationsPost({ body, headers, throwOnError: true }).then((r) => r.data as { secret?: string | null }),
  [["notifications"]]);
}

export function useRemoveChannel() {
  return useChange((headers, id: number) =>
    sdk.removeChannelApiSettingsNotificationsChannelIdDelete({ path: { channel_id: id }, headers, throwOnError: true })
      .then((r) => r.data), [["notifications"]]);
}

export function useTestChannel() {
  return useChange((headers, id: number) =>
    sdk.testChannelApiSettingsNotificationsChannelIdTestPost({ path: { channel_id: id }, headers, throwOnError: true })
      .then((r) => r.data as { status: string; error: string | null }), [["notifications"]]);
}

// privacy and the data lifecycle
export type PrivacyView = { redact: string[]; retention: Record<string, number | null>; version: number; updated_by: string | null;
  updated_at: number | null; detectors: Record<string, string>; always_on: string[]; classes: Record<string, string>;
  would_remove: Record<string, { days: number | null; count: number }>; kept_always: string[]; leaves_this_machine: string;
  product_telemetry: string };

export const privacyQuery = queryOptions({
  queryKey: ["privacy"],
  queryFn: async () => (await sdk.privacyViewApiSettingsPrivacyGet({ throwOnError: true })).data as unknown as PrivacyView,
});

export function useSavePrivacy() {
  return useChange((headers, body: PrivacyIn) =>
    sdk.savePrivacyApiSettingsPrivacyPut({ body, headers, throwOnError: true }).then((r) => r.data), [["privacy"]]);
}

export function usePreviewDelete() {
  return useChange((headers, body: DeleteIn) =>
    sdk.previewApiSettingsPrivacyPreviewPost({ body, headers, throwOnError: true })
      .then((r) => r.data as Record<string, { count: number }>), []);
}

export function useDelete() {
  return useChange((headers, body: DeleteIn) =>
    sdk.deleteApiSettingsPrivacyDeletePost({ body, headers, throwOnError: true }).then((r) => r.data as { removed: Record<string, number> }),
  [["privacy"], ["activity"]]);
}

// operations, cost, connections, config, plugins, registry, compliance
export const opsQuery = queryOptions({
  queryKey: ["ops"],
  queryFn: async () => (await sdk.overviewApiOpsGet({ throwOnError: true })).data as Record<string, any>,  // eslint-disable-line @typescript-eslint/no-explicit-any
  refetchInterval: 10_000,
});

export const costQuery = queryOptions({
  queryKey: ["cost"],
  queryFn: async () => (await sdk.costApiOpsCostGet({ throwOnError: true })).data as Record<string, any>,  // eslint-disable-line @typescript-eslint/no-explicit-any
});

export const connectionsQuery = queryOptions({
  queryKey: ["connections"],
  queryFn: async () => (await sdk.connectionsApiSettingsConnectionsGet({ throwOnError: true })).data as Record<string, Record<string, any>[]>,  // eslint-disable-line @typescript-eslint/no-explicit-any
});

export const configQuery = queryOptions({
  queryKey: ["org-config"],
  queryFn: async () => (await sdk.exportConfigApiSettingsConfigGet({ throwOnError: true, parseAs: "text" })).data as unknown as string,
});

export const configVersionsQuery = queryOptions({
  queryKey: ["org-config-versions"],
  queryFn: async () => (await sdk.configVersionsApiSettingsConfigVersionsGet({ throwOnError: true })).data as
    { version: number; sha256: string; applied_by: string; applied_at: number }[],
});

export type ConfigChange = { section: string; key: string; before: unknown; after: unknown };

export function usePlanConfig() {
  return useChange((headers, yaml: string) =>
    sdk.planConfigApiSettingsConfigPlanPost({ body: { yaml }, headers, throwOnError: true }).then((r) => r.data as { changes: ConfigChange[] }), []);
}

export function useApplyConfig() {
  return useChange((headers, yaml: string) =>
    sdk.applyConfigApiSettingsConfigApplyPost({ body: { yaml }, headers, throwOnError: true }).then((r) => r.data as { version: number }),
  [["org-config"], ["org-config-versions"], ["access"], ["notifications"], ["privacy"]]);
}

export type PluginRow = { id: string; version: string; kind: string | null; kind_label: string; origin: string; digest: string;
  approved: boolean; loaded: boolean; checks: { passed: boolean; results: { check: string; passed: boolean; detail: string }[];
  ran_at: number; checks_version: string } | null };

export const pluginsQuery = queryOptions({
  queryKey: ["plugins"],
  queryFn: async () => (await sdk.pluginListApiSettingsPluginsGet({ throwOnError: true })).data as
    { plugins: PluginRow[]; kinds: Record<string, string>; checks_version: string; group: string },
});

export function useRunPluginChecks() {
  return useChange((headers, id: string) =>
    sdk.pluginChecksApiSettingsPluginsPluginIdChecksPost({ path: { plugin_id: id }, headers, throwOnError: true }).then((r) => r.data),
  [["plugins"]]);
}

export const registryQuery = queryOptions({
  queryKey: ["registry"],
  queryFn: async () => (await sdk.registryApiRegistryPlaybooksGet({ throwOnError: true })).data as
    { id: string; kind: string; version: string; title: string; publisher: string; published_at: number; sha256: string;
      description: string; intact: boolean }[],
});

export function useInstallPlaybook() {
  return useChange((headers, { id, version }: { id: string; version: string }) =>
    sdk.installApiRegistryPlaybooksPlaybookIdVersionInstallPost({ path: { playbook_id: id, version }, headers, throwOnError: true })
      .then((r) => r.data), [["registry"], ["library"]]);
}

export type ComplianceReport = { template: string; title: string; source: string; agent: string; generated_at: number;
  notice: string; counts: Record<string, number>;
  items: { ref: string; heading: string; status: string; evidence: { id: string; label: string; status: string; found: string;
    link: string | null }[] }[] };

export const complianceTemplatesQuery = queryOptions({
  queryKey: ["compliance-templates"],
  queryFn: async () => (await sdk.complianceTemplatesApiComplianceTemplatesGet({ throwOnError: true })).data as
    { templates: { id: string; title: string; source: string; headings: number }[]; notice: string },
});

export const complianceQuery = (template: string, agent: string) => queryOptions({
  queryKey: ["compliance", template, agent],
  queryFn: async () => (await sdk.complianceReportApiComplianceTemplatesTemplateIdAgentsNameGet({
    path: { template_id: template, name: agent }, throwOnError: true })).data as unknown as ComplianceReport,
});

// --- you: your own notifications and read-only API tokens ------------------------------------------

export const myPrefQuery = queryOptions({
  queryKey: ["my-notifications"],
  queryFn: async () => (await sdk.myPrefApiMeNotificationsGet({ throwOnError: true })).data as { kind: string; target: string },
});

export function useSetMyPref() {
  return useChange((headers, body: { kind: "email" | "slack" | "none"; target: string }) =>
    sdk.setMyPrefApiMeNotificationsPut({ body, headers, throwOnError: true }).then((r) => r.data), [["my-notifications"]]);
}

export const myTokensQuery = queryOptions({
  queryKey: ["my-tokens"],
  queryFn: async () => (await sdk.myTokensApiAuthMeTokensGet({ throwOnError: true })).data as
    { id: string; label: string; created_at: number; last_used: number | null; revoked_at: number | null }[],
});

export function useNewToken() {
  return useChange((headers, label: string) =>
    sdk.newTokenApiAuthMeTokensPost({ body: { label }, headers, throwOnError: true }).then((r) => r.data), [["my-tokens"]]);
}

export function useRevokeToken() {
  return useChange((headers, id: string) =>
    sdk.revokeTokenApiAuthMeTokensTokenIdDelete({ path: { token_id: id }, headers, throwOnError: true }).then((r) => r.data),
  [["my-tokens"]]);
}
