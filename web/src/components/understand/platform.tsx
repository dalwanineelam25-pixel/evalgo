// A console-built agent on a managed platform (UX §5.1 "Agent platform"; Arch §16 Release 3;
// tracker U9). Persona: engineer. The person exports the agent's definition (and trace events or run
// steps, if they have them) from AWS or Azure and imports the JSON; EvalGo holds no cloud credentials.
// Not verified against a live cloud, and the screen says so.
import { CloudUpload, TriangleAlert } from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { errorText } from "@/api/queries";
import { useConnectPlatform } from "@/api/understand";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

const NAME = /^[a-z][a-z0-9-]{1,38}[a-z0-9]$/;
const EXPORTS = {
  "aws-bedrock": "GetAgent, ListAgentActionGroups, GetAgentActionGroup, ListAgentKnowledgeBases (and InvokeAgent trace events) as one JSON",
  "azure-foundry": "The assistant (GET /assistants/{id}) or agent (GET /agents/{name}) JSON, with run steps or Responses output if you have them",
} as const;

export function PlatformSource({ name, title, onConnected }: { name: string; title: string; onConnected?: (agent: string) => void }) {
  const [platform, setPlatform] = useState<"aws-bedrock" | "azure-foundry">("aws-bedrock");
  const [doc, setDoc] = useState<{ file: string; json: Record<string, unknown> } | null>(null);
  const run = useConnectPlatform();
  const input = useRef<HTMLInputElement>(null);
  const pick = async (f: File | undefined) => {
    if (!f) return;
    try {
      setDoc({ file: f.name, json: JSON.parse(await f.text()) });
    } catch {
      toast.error(`${f.name} isn't JSON`);
    }
    if (input.current) input.current.value = "";
  };
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Tabs value={platform} onValueChange={(v) => { setPlatform(v as typeof platform); setDoc(null); }}>
          <TabsList>
            <TabsTrigger value="aws-bedrock">AWS Bedrock Agents</TabsTrigger>
            <TabsTrigger value="azure-foundry">Azure AI Foundry</TabsTrigger>
          </TabsList>
        </Tabs>
        <Tooltip>
          <TooltipTrigger asChild>
            <Badge variant="outline" tabIndex={0} className="gap-1 text-wait"><TriangleAlert className="size-3" />Not verified live</Badge>
          </TooltipTrigger>
          <TooltipContent className="max-w-72">Built from the platform's documented API shapes and tested on recorded responses, never against a live cloud.</TooltipContent>
        </Tooltip>
      </div>
      <input ref={input} type="file" accept=".json,application/json" hidden onChange={(e) => pick(e.target.files?.[0])} />
      <div className="flex flex-wrap items-center gap-2">
        <Tooltip>
          <TooltipTrigger asChild>
            <Button type="button" variant="outline" onClick={() => input.current?.click()}><CloudUpload /> {doc ? doc.file : "Import exported JSON"}</Button>
          </TooltipTrigger>
          <TooltipContent className="max-w-80">{EXPORTS[platform]}</TooltipContent>
        </Tooltip>
        <Button type="button" disabled={!doc || !NAME.test(name) || !title.trim() || run.isPending}
                onClick={() => doc && run.mutate({ name, title, platform, definition: doc.json }, {
                  onSuccess: () => { toast.success(`${name} connected from ${platform === "aws-bedrock" ? "AWS" : "Azure"}`); onConnected?.(name); },
                  onError: (e) => toast.error(errorText(e)),
                })}>
          Connect agent
        </Button>
      </div>
    </div>
  );
}
