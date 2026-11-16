// Live (W5): the production home is pages/production/live-tab.tsx. This file keeps the older
// simulated-session conversation view (the `live=<session>/<id>` drawer): what the harness itself
// saw in each simulated conversation, the ground truth the production checks are measured against.
import { queryOptions, useQuery } from "@tanstack/react-query";
import * as sdk from "@/api/gen/sdk.gen";
import { OutcomeText } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { TraceView } from "@/components/trace-view";
import { Transcript } from "@/components/trial-view";
import { LiveTab as ProductionLiveTab } from "@/pages/production/live-tab";

const conversationQuery = (agent: string, session: string, id: string) => queryOptions({
  queryKey: ["live-conversation", agent, session, id],
  queryFn: async () => (await sdk.liveConversationApiLiveAgentSessionConversationGet({
    path: { agent, session, conversation: id }, throwOnError: true })).data,
});

/** Kept for older imports: the Live tab is the production home. */
export function LiveTab({ agent }: { agent: string; onOpen?: (key: string) => void }) {
  return <ProductionLiveTab agent={agent} />;
}

export function LiveConversationView({ agent, sessionAndId }: { agent: string; sessionAndId: string }) {
  const [session, id] = sessionAndId.split("/");
  const q = useQuery(conversationQuery(agent, session, id));
  if (q.isPending) return <LoadingRows rows={5} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const c = q.data;
  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h2 className="text-xl font-semibold">Conversation {c.id}</h2>
        <p className="text-sm text-muted-foreground">Simulated traffic, session {c.session}. A test user from the golden set ({c.scenario}) talked to the agent with the real model.</p>
      </div>
      <section className="space-y-2">
        <h3 className="font-semibold">Rules</h3>
        {c.outcomes.length ? (
          <ul className="space-y-1.5">{c.outcomes.map((o) => <li key={o.rule_id} className="text-sm"><OutcomeText label={o.label} tone={o.tone} /> {o.statement}</li>)}</ul>
        ) : <p className="text-sm text-muted-foreground">No rule applied in this conversation.</p>}
      </section>
      <section className="space-y-2">
        <h3 className="font-semibold">What happened</h3>
        <Transcript steps={c.transcript} />
      </section>
      <TraceView trace={c.trace} />
    </div>
  );
}
