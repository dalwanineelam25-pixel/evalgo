// Live: how the agent behaves with traffic (UX §9). W5's production tab, mounted here.
import { LiveTab as Production } from "@/pages/production/live-tab";

export function LiveTab({ agent }: { agent: string }) {
  return <Production agent={agent} />;
}
