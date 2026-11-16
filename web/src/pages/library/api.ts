// The Library's own calls for writing a standard (Step 2f, risk and org): add a check in plain
// words, and who approves. The backend decides what EvalGo can check and who may approve;
// these only fetch and send.
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as sdk from "@/api/gen/sdk.gen";
import type { LibStandardCheckIn } from "@/api/gen/types.gen";
import { sessionQuery } from "@/api/queries";

export const approversQuery = queryOptions({
  queryKey: ["w3", "approvers"],
  queryFn: async () => (await sdk.approversApiLibraryApproversGet({ throwOnError: true })).data,
  staleTime: 60_000,
});

export function useAddStandardCheck() {
  const qc = useQueryClient();
  const token = useQuery(sessionQuery).data?.token ?? "";
  return useMutation({
    mutationFn: async (o: { kind: string; oid: string; version: string } & LibStandardCheckIn) => {
      const { kind, oid, version, ...body } = o;
      return (await sdk.addStandardCheckApiLibraryObjectsKindOidVersionChecksPost({
        path: { kind, oid, version }, body, headers: { "X-EvalGo-Token": token }, throwOnError: true })).data;
    },
    onSuccess: () => ["w3", "library"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
}

/** What a standard applies to, in the person's words. */
export function appliesTo(a: Record<string, unknown>): string {
  if (a.all) return "Every agent";
  const parts = [];
  if (a.capability) parts.push(`Agents that can ${String(a.capability).replace(/_/g, " ")}`);
  if (a.domain) parts.push(String(a.domain).replace(/-/g, " "));
  if (Array.isArray(a.agents) && a.agents.length) parts.push(a.agents.join(", "));
  return parts.join(" · ") || "No agent yet";
}

/** A short, unique id from the name ("No secrets in replies" → "no-secrets-in-replies"). */
export function slug(name: string, taken: string[]): string {
  const base = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "standard";
  let id = base.length >= 2 ? base : `${base}-standard`;
  for (let n = 2; taken.includes(id); n++) id = `${base}-${n}`;
  return id;
}

/** Save fields into this exact version: a draft is edited in place; a published version
 * starts the next draft (the backend never changes a published version). */
export function useSaveStandard() {
  const qc = useQueryClient();
  const token = useQuery(sessionQuery).data?.token ?? "";
  return useMutation({
    mutationFn: async (o: { kind: string; oid: string; version?: string; fields: Record<string, unknown> }) =>
      (await sdk.saveDraftApiLibraryObjectsKindOidDraftsPost({
        path: { kind: o.kind, oid: o.oid }, body: { fields: o.fields, version: o.version ?? null },
        headers: { "X-EvalGo-Token": token }, throwOnError: true })).data as { version: string },
    onSuccess: () => ["w3", "library", "agents-summary", "home"].forEach((k) => qc.invalidateQueries({ queryKey: [k] })),
  });
}
