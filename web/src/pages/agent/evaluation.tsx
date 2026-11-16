// Evaluation: what this agent is checked on (W3). Persona: maintainers and the evaluation
// owner. Job: see the assembled plan and which checks block, are trusted and are enforced;
// see the coverage gaps; see the golden set by kind. In that order (W1's frame).
// Drawers: a check (?check=<id> or draft:<n>) and a conversation (?scenario=<id>).
import { CheckDetail, PlanSection } from "@/components/checks/plan";
import { CoverageSection } from "@/components/checks/coverage";
import { GoldenSection, ScenarioDetail } from "@/components/checks/golden";
import { SidePanel } from "@/components/side-panel";
import { agentRoute, useAgentNav } from "./nav";

export function EvaluationTab({ agent }: { agent: string }) {
  const s = agentRoute.useSearch();
  const set = useAgentNav();
  const openCheck = (check: string) => set({ check, scenario: undefined });
  return (
    <div className="space-y-8">
      <PlanSection agent={agent} onOpen={openCheck} onRun={() => set({ run: true, rerun: undefined })} />
      <CoverageSection agent={agent} onOpenCheck={openCheck} />
      <GoldenSection agent={agent} filter={s.gkind} onFilter={(gkind) => set({ gkind }, true)}
                     onOpen={(scenario) => set({ scenario, check: undefined })} />
    </div>
  );
}

/** The Evaluation tab's drawers, for the workspace's drawer slot. */
export function EvaluationDrawer({ agent }: { agent: string }) {
  const s = agentRoute.useSearch();
  const set = useAgentNav();
  if (s.check) {
    return (
      <SidePanel title="Check" open onClose={() => set({ check: undefined })}>
        <CheckDetail agent={agent} id={s.check} onClose={() => set({ check: undefined })} />
      </SidePanel>
    );
  }
  if (s.scenario) {
    return (
      <SidePanel title={`Conversation ${s.scenario}`} open onClose={() => set({ scenario: undefined })}>
        <ScenarioDetail agent={agent} id={s.scenario} />
      </SidePanel>
    );
  }
  return null;
}
