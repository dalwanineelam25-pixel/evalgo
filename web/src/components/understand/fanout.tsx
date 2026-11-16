// Optional OTel fan-out (Arch §5.5; UX §13.1 "optional trace export destinations, off by default";
// tracker I10). Persona: engineer. EvalGo doesn't forward anything itself: it writes the
// OpenTelemetry Collector config that sends the same traces to EvalGo and to the team's tool.
import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useState } from "react";
import { fanoutQuery } from "@/api/understand";
import { CopyButton, ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";

type Dest = "langfuse" | "langsmith" | "datadog" | "otlp";

export function FanoutConfig() {
  const [dest, setDest] = useState<Dest>("langfuse");
  const [endpoint, setEndpoint] = useState("");
  const q = useQuery({ ...fanoutQuery(dest, dest === "otlp" ? endpoint : undefined), enabled: dest !== "otlp" || endpoint.length > 8 });
  const download = (text: string) => {
    const url = URL.createObjectURL(new Blob([text], { type: "text/yaml" }));
    Object.assign(document.createElement("a"), { href: url, download: "otel-collector.yaml" }).click();
    URL.revokeObjectURL(url);
  };
  return (
    <div className="space-y-3">
      <Tabs value={dest} onValueChange={(v) => setDest(v as Dest)}>
        <TabsList>
          <TabsTrigger value="langfuse">Langfuse</TabsTrigger>
          <TabsTrigger value="langsmith">LangSmith</TabsTrigger>
          <TabsTrigger value="datadog">Datadog</TabsTrigger>
          <TabsTrigger value="otlp">Other OTLP</TabsTrigger>
        </TabsList>
      </Tabs>
      {dest === "otlp" && (
        <div className="space-y-1">
          <Label htmlFor="fanout-endpoint">OTLP/HTTP address</Label>
          <Input id="fanout-endpoint" value={endpoint} placeholder="https://otel.example.com" onChange={(e) => setEndpoint(e.target.value)} className="font-mono" />
        </div>
      )}
      {q.isPending && q.fetchStatus !== "idle" ? <LoadingRows rows={2} /> : q.isError ? <ErrorState error={q.error} /> : q.data && (
        <>
          <pre className="max-h-72 overflow-auto rounded-md bg-muted p-3 font-mono text-[11px] leading-relaxed">{q.data.config}</pre>
          <div className="flex gap-2">
            <Button size="sm" variant="outline" onClick={() => download(q.data.config)}><Download /> otel-collector.yaml</Button>
            <CopyButton text={q.data.config} label="Copy config" className="h-8" />
          </div>
        </>
      )}
    </div>
  );
}
