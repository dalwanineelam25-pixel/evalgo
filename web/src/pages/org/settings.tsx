// Settings: secondary, admin-only surfaces in one place (UX §3.1 "Secondary", §13).
// Each section shows only to people whose role can open it; the server checks again on every call.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi } from "@tanstack/react-router";
import { Settings as SettingsIcon } from "lucide-react";
import { settingsOverviewQuery } from "@/api/org";
import { PageHeader } from "@/components/layout";
import { EmptyState, LoadingRows } from "@/components/states";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { LoadError } from "./bits";
import { cn } from "@/lib/utils";
import { AccessSection } from "./settings-access";
import { ActivitySection } from "./settings-activity";
import { NotificationsSection } from "./settings-notify";
import { CostSection, OperationsSection } from "./settings-ops";
import { CompliancePanel, ConfigSection, ConnectionsSection, PluginsSection } from "./settings-platform";
import { PrivacySection } from "./settings-privacy";
import { YouSection } from "./settings-you";

export const SETTINGS_SECTIONS = ["people", "activity", "notifications", "privacy", "operations", "cost", "connections",
  "config", "plugins", "compliance", "you"] as const;
export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];

const LABEL: Record<SettingsSection, string> = {
  you: "You", people: "People and access", activity: "Activity log", notifications: "Notifications", privacy: "Privacy and data",
  operations: "Operations", cost: "Cost", connections: "Connections", config: "Configuration as code",
  plugins: "Plugins and registry", compliance: "Compliance evidence",
};

const route = getRouteApi("/settings");

export function SettingsPage() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const overview = useQuery(settingsOverviewQuery);
  const allowed = (overview.data?.sections ?? []) as SettingsSection[];
  const section = search.section && allowed.includes(search.section) ? search.section : allowed[0];
  const go = (s: SettingsSection) => navigate({ search: { section: s }, replace: true });

  return (
    <>
      <PageHeader crumbs={[{ label: "Settings", to: "/settings" }, ...(section ? [{ label: LABEL[section] }] : [])]} />
      <div className="p-4 md:p-6">
        {overview.isPending ? <LoadingRows /> : overview.isError ? <LoadError error={overview.error} retry={overview.refetch} denied="Not for your role." />
          : allowed.length === 0 ? (
            <EmptyState icon={<SettingsIcon />} title="No settings for your role">Settings are for admins, risk owners and auditors.</EmptyState>
          ) : (
            <div className="grid gap-6 md:grid-cols-[13rem_minmax(0,1fr)]">
              <nav aria-label="Settings sections">
                <div className="md:hidden">
                  <Select value={section} onValueChange={(v) => go(v as SettingsSection)}>
                    <SelectTrigger aria-label="Section"><SelectValue /></SelectTrigger>
                    <SelectContent>{allowed.map((s) => <SelectItem key={s} value={s}>{LABEL[s]}</SelectItem>)}</SelectContent>
                  </Select>
                </div>
                <ul className="hidden space-y-0.5 md:block">
                  {allowed.map((s) => (
                    <li key={s}>
                      <button onClick={() => go(s)} aria-current={s === section ? "page" : undefined}
                              className={cn("w-full rounded-md px-3 py-1.5 text-left text-sm hover:bg-muted", s === section && "bg-muted font-medium")}>
                        {LABEL[s]}
                      </button>
                    </li>
                  ))}
                </ul>
              </nav>
              <div className="min-w-0 space-y-4">
                <h1 className="text-xl font-semibold">{section && LABEL[section]}</h1>
                {section === "you" && <YouSection />}
                {section === "people" && <AccessSection />}
                {section === "activity" && <ActivitySection />}
                {section === "notifications" && <NotificationsSection />}
                {section === "privacy" && <PrivacySection />}
                {section === "operations" && <OperationsSection />}
                {section === "cost" && <CostSection />}
                {section === "connections" && <ConnectionsSection />}
                {section === "config" && <ConfigSection />}
                {section === "plugins" && <PluginsSection />}
                {section === "compliance" && <CompliancePanel />}
              </div>
            </div>
          )}
      </div>
    </>
  );
}
