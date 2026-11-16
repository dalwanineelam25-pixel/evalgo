// The Live and Improve drawers, for the workspace's drawer slot: a production conversation
// (lconv), a finding (finding) or a learning item (item, on the Improve tab).
import { SidePanel } from "@/components/side-panel";
import { agentRoute, useAgentNav } from "@/pages/agent/nav";
import { LearningItemView } from "@/pages/improve/item";
import { convName } from "./bits";
import { ConversationView } from "./conversations";
import { FindingView } from "./findings";

export function hasProductionDrawer(s: { lconv?: string; finding?: string; item?: string; tab?: string }): boolean {
  return !!(s.lconv || s.finding || (s.item && s.tab === "improve"));
}

export function ProductionDrawer({ agent }: { agent: string }) {
  const s = agentRoute.useSearch();
  const set = useAgentNav();
  if (s.lconv) {
    return (
      <SidePanel title={`Conversation ${convName(s.lconv)}`} open onClose={() => set({ lconv: undefined })}>
        <ConversationView agent={agent} id={s.lconv} />
      </SidePanel>
    );
  }
  if (s.finding) {
    return (
      <SidePanel title={`Alert ${s.finding}`} open onClose={() => set({ finding: undefined })}>
        <FindingView id={Number(s.finding)} />
      </SidePanel>
    );
  }
  if (s.item && s.tab === "improve") {
    return (
      <SidePanel title={`Proposed change ${s.item}`} open onClose={() => set({ item: undefined })}>
        <LearningItemView agent={agent} id={Number(s.item)} />
      </SidePanel>
    );
  }
  return null;
}
