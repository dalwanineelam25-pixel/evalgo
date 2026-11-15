// A release as a full page (deep links, search, the printable summary's "Back").
// The trial opens beside it in the side panel; J/K move between trials.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi } from "@tanstack/react-router";
import { releaseQuery } from "@/api/queries";
import { PageHeader } from "@/components/layout";
import { ReleaseView } from "@/components/release-view";
import { SidePanel } from "@/components/side-panel";
import { TrialView } from "@/components/trial-view";

const route = getRouteApi("/releases/$releaseId");

export function ReleasePage() {
  const { releaseId } = route.useParams();
  const { trial } = route.useSearch();
  const navigate = route.useNavigate();
  const release = useQuery(releaseQuery(releaseId)).data;
  const trials = release?.trials.map((t) => t.id) ?? [];
  const i = trial ? trials.indexOf(trial) : -1;
  const open = (t?: string) => navigate({ search: { trial: t } });

  return (
    <>
      <PageHeader crumbs={[
        { label: "Agents", to: "/agents" },
        ...(release ? [{ label: release.agent, to: "/agents/$name", params: { name: release.agent } }] : []),
        { label: `Release ${releaseId}` },
      ]} />
      <div className="flex min-h-0 flex-1">
        <div className="min-w-0 flex-1 p-4 md:p-6"><div className="mx-auto max-w-4xl"><ReleaseView id={releaseId} onOpenTrial={open} /></div></div>
        {trial && (
          <SidePanel
            title={`Trial ${trial}`} open onClose={() => open(undefined)}
            onPrev={i > 0 ? () => open(trials[i - 1]) : undefined}
            onNext={i >= 0 && i < trials.length - 1 ? () => open(trials[i + 1]) : undefined}
          >
            <TrialView releaseId={releaseId} trialId={trial} />
          </SidePanel>
        )}
      </div>
    </>
  );
}
