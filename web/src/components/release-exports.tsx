// Release evidence to take away (E2; UX §8.5): the manifest, every outcome, the evidence pack and
// the printable summary. Plain links: the browser downloads what the backend made.
import { Download, FileJson, FileSpreadsheet, Printer } from "lucide-react";
import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function ReleaseExports({ releaseId }: { releaseId: string }) {
  const id = encodeURIComponent(releaseId);
  const links: [string, string, typeof Download][] = [
    [`/releases/${id}/evidence.zip`, "Evidence pack", Download],
    [`/api/releases/${id}/manifest.json`, "Manifest", FileJson],
    [`/api/releases/${id}/outcomes.csv`, "Outcomes CSV", FileSpreadsheet],
    [`/releases/${id}/summary`, "Summary", Printer],
  ];
  return (
    <div className="flex flex-wrap gap-2" role="group" aria-label="Export">
      {links.map(([href, label, Icon]) => (
        <a key={href} href={href} className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
           {...(href.endsWith("/summary") ? { target: "_blank", rel: "noreferrer" } : { download: "" })}>
          <Icon aria-hidden /> {label}
        </a>
      ))}
    </div>
  );
}
