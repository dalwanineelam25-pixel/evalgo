// Requirement documents for discovery (UX §1 item 1, §5; tracker C4). Persona: PM and engineer.
// A document marked "Approved policy" lets claims that cite it be verified; everything else
// stays inferred. Text files only; the browser reads the file and sends its text.
import { useQuery } from "@tanstack/react-query";
import { FilePlus2, FileText, Trash2 } from "lucide-react";
import { useRef } from "react";
import { toast } from "sonner";
import { errorText } from "@/api/queries";
import { documentsQuery, useAttachDocument, useChangeDocument } from "@/api/understand";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

export function RequirementDocs({ agent }: { agent: string }) {
  const valid = /^[a-z][a-z0-9-]{1,38}[a-z0-9]$/.test(agent);
  const q = useQuery({ ...documentsQuery(agent), enabled: valid });
  const attach = useAttachDocument(agent);
  const change = useChangeDocument(agent);
  const input = useRef<HTMLInputElement>(null);
  const pick = async (files: FileList | null) => {
    for (const f of Array.from(files ?? [])) {
      if (f.size > 1_000_000) { toast.error(`${f.name}: larger than 1 MB`); continue; }
      attach.mutate({ name: f.name, text: await f.text(), approved: false }, {
        onSuccess: () => toast.success(`${f.name} attached`),
        onError: (e) => toast.error(`${f.name}: ${errorText(e)}`),
      });
    }
    if (input.current) input.current.value = "";
  };
  if (!valid) return null;
  if (q.isPending) return <LoadingRows rows={1} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const docs = q.data;
  return (
    <div className="space-y-2">
      {docs.length > 0 && (
        <ul className="divide-y rounded-md border text-sm">
          {docs.map((d) => (
            <li key={d.id} className="flex flex-wrap items-center gap-2 px-3 py-1.5">
              <FileText className="size-3.5 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate">{d.name}</span>
              {d.origin === "repository" && <Badge variant="outline">In the repo</Badge>}
              <Tooltip>
                <TooltipTrigger asChild>
                  <label className="inline-flex items-center gap-1.5 text-xs">
                    <Checkbox checked={!!d.approved} disabled={change.isPending}
                              onCheckedChange={(v) => change.mutate({ id: d.id, approved: v === true }, { onError: (e) => toast.error(errorText(e)) })} />
                    Approved policy
                  </label>
                </TooltipTrigger>
                <TooltipContent className="max-w-64">Claims that quote an approved document count as verified. The approval covers this exact text.</TooltipContent>
              </Tooltip>
              {d.origin === "attached" && (
                <Button size="sm" variant="ghost" aria-label={`Remove ${d.name}`} disabled={change.isPending}
                        onClick={() => change.mutate({ id: d.id, remove: true }, { onError: (e) => toast.error(errorText(e)) })}>
                  <Trash2 />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      <input ref={input} type="file" accept=".md,.markdown,.txt,text/markdown,text/plain" multiple hidden onChange={(e) => pick(e.target.files)} />
      <Button type="button" size="sm" variant="outline" disabled={attach.isPending} onClick={() => input.current?.click()}>
        <FilePlus2 /> Add requirements
      </Button>
    </div>
  );
}
