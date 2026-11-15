import { Link } from "@tanstack/react-router";
import { TriangleAlert } from "lucide-react";
import { PageHeader } from "@/components/layout";
import { EmptyState } from "@/components/states";
import { Button } from "@/components/ui/button";

export function NotFound() {
  return (
    <>
      <PageHeader crumbs={[{ label: "Not found" }]} />
      <div className="p-6">
        <EmptyState icon={<TriangleAlert />} title="We couldn't find that page">
          <p>The link may be old, or the item was removed.</p>
          <Button className="mt-3" asChild><Link to="/agents">Back to Agents</Link></Button>
        </EmptyState>
      </div>
    </>
  );
}
