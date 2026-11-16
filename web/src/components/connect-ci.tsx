// Connect CI on GitHub, and prove it blocks (UX §8.3; decisions 008, 008a).
// Persona: platform lead, release owner. Job: "make sure no version of this agent can ship
// without a GO, and show me the proof." Ends with proof, not with a saved setting. Every
// step's state and the status come from what EvalGo's gate service found on GitHub.
import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, Circle, ExternalLink, Info } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { CiView } from "@/api/gen/types.gen";
import { ciQuery, errorText, useConnectGithub, useDisconnectCi } from "@/api/queries";
import { Ago, CiStatus } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PipelineSnippets } from "@/components/gate-sections";
import { cn } from "@/lib/utils";

export function ConnectCi({ agent }: { agent: string }) {
  const q = useQuery(ciQuery(agent));
  if (q.isPending) return <LoadingRows rows={4} />;
  if (q.isError) return <ErrorState error={q.error} retry={q.refetch} />;
  const ci = q.data;
  const gh = ci.connection ? `https://github.com/${ci.connection.repo}` : null;
  return (
    <div className="space-y-6">
      <section className="space-y-2" aria-label="Gate status">
        <CiStatus ci={ci.gate} />
        <p className="text-xs text-muted-foreground">
          Merge gate{ci.checked_at ? <> · checked on GitHub <Ago at={ci.checked_at} /></> : null}
        </p>
        {ci.proof && gh && (
          <p className="text-sm">Proof: <a className="underline underline-offset-4" href={`${gh}/pull/${ci.proof.pr}`} target="_blank" rel="noreferrer">
            pull request #{ci.proof.pr}</a> was blocked without EvalGo's GO (<Ago at={ci.proof.at} />).</p>
        )}
        {ci.problems.length > 0 && (
          <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">{ci.problems.map((p) => <li key={p}>{p}</li>)}</ul>
        )}
      </section>

      <section className="space-y-3" aria-labelledby="connect-title">
        <h3 id="connect-title" className="text-sm font-semibold"
            title={`EvalGo posts its own check, “${ci.check_name}”, on every pull request: a pass only with a signed GO for exactly that code and the rules approved now. It can't change your code or settings, and nothing in a pull request can fake its check.`}>
          GitHub merge check
        </h3>
        <ol className="divide-y rounded-lg border">
          {ci.steps.map((s) => (
            <li key={s.n} className="flex gap-3 px-4 py-3">
              {s.status === "done" ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-go" aria-hidden /> : <Circle className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />}
              <div className="min-w-0 flex-1 space-y-2">
                <p className="text-sm font-medium">{s.n}. {s.title} <span className="font-normal text-muted-foreground">· {s.status === "done" ? "Done" : "To do"}</span></p>
                <p className="text-sm text-muted-foreground">{s.detail}</p>
                {s.n === 2 && <Connection ci={ci} agent={agent} />}
              </div>
            </li>
          ))}
        </ol>
      </section>

      {ci.posts.length > 0 && gh && (
        <section className="space-y-2" aria-labelledby="posts-title">
          <h3 id="posts-title" className="text-sm font-semibold">EvalGo's recent checks</h3>
          <ul className="divide-y rounded-lg border">
            {ci.posts.map((p) => (
              <li key={`${p.pr}-${p.head_sha}-${p.at}`} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 px-4 py-2 text-sm">
                <span className={cn("font-medium", p.conclusion === "success" ? "text-go" : "text-nogo")}>{p.conclusion === "success" ? "Passed" : "Blocked"}</span>
                <a className="inline-flex items-center gap-1 underline underline-offset-4" href={`${gh}/pull/${p.pr}`} target="_blank" rel="noreferrer">
                  #{p.pr}<ExternalLink className="size-3" aria-hidden /></a>
                <span className="min-w-0 flex-1 basis-64 text-muted-foreground">{p.reason}</span>
                <span className="text-xs text-muted-foreground"><Ago at={p.at} /></span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function Connection({ ci, agent }: { ci: CiView; agent: string }) {
  const connect = useConnectGithub(agent);
  const disconnect = useDisconnectCi(agent);
  const [editing, setEditing] = useState(false);
  const [asking, setAsking] = useState(false);
  const [repo, setRepo] = useState(ci.connection?.repo ?? "");
  const [branch, setBranch] = useState(ci.connection?.branch ?? "main");
  const [appId, setAppId] = useState(ci.connection ? String(ci.connection.app_id) : "");

  if (ci.connection && !editing) {
    return (
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span>Repository <b className="font-mono text-xs">{ci.connection.repo}</b> · branch <b className="font-mono text-xs">{ci.connection.branch}</b> · App <b className="font-mono text-xs">{ci.connection.app_id}</b></span>
        <Button size="sm" variant="outline" onClick={() => setEditing(true)}>Change</Button>
        <Button size="sm" variant="ghost" onClick={() => setAsking(true)}>Remove connection</Button>
        <Dialog open={asking} onOpenChange={setAsking}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Stop checking {ci.connection.repo}?</DialogTitle>
              <DialogDescription>
                EvalGo stops posting its check. If the branch rule still requires it, pull requests can't merge until you
                connect again or change the rule. The App stays installed on GitHub until you remove it there.
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="ghost" onClick={() => setAsking(false)}>Keep it</Button>
              <Button variant="destructive" disabled={disconnect.isPending}
                      onClick={() => disconnect.mutate(undefined, {
                        onSuccess: () => { setAsking(false); toast.success("EvalGo stopped checking this repository."); },
                        onError: (e) => toast.error(`Not removed: ${errorText(e)}`),
                      })}>Stop checking</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </div>
    );
  }

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    connect.mutate({ repo: repo.trim(), branch: branch.trim(), app_id: Number(appId) }, {
      onSuccess: () => { setEditing(false); toast.success("Saved. EvalGo looks at GitHub within a minute."); },
      onError: (err) => toast.error(`Not saved: ${errorText(err)}`),
    });
  };
  return (
    <form onSubmit={submit} className="grid gap-3 @lg:grid-cols-3">
      <div className="space-y-1.5">
        <Label htmlFor="ci-repo">Repository</Label>
        <Input id="ci-repo" placeholder="owner/name" value={repo} onChange={(e) => setRepo(e.target.value)} required autoComplete="off" />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="ci-branch">Protected branch</Label>
        <Input id="ci-branch" value={branch} onChange={(e) => setBranch(e.target.value)} required autoComplete="off" />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="ci-app">App ID</Label>
        <Input id="ci-app" inputMode="numeric" pattern="[0-9]+" value={appId} onChange={(e) => setAppId(e.target.value)} required autoComplete="off" />
      </div>
      <div className="flex flex-wrap gap-2 @lg:col-span-3">
        <Button type="submit" size="sm" disabled={connect.isPending}>Connect this repository</Button>
        {editing && <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>}
        <span className="inline-flex items-center gap-1 self-center text-xs text-muted-foreground"
              title="Only the repository, branch and App ID are saved. The App's key stays in deploy/secrets and is read only by EvalGo's gate service.">
          <Info className="size-3.5" aria-hidden /> What's saved
        </span>
      </div>
    </form>
  );
}

/** Go/no-go in any repository: the pre-push hook, GitLab, Jenkins and a one-line check (one implementation). */
export function PipelineCode({ agent }: { agent: string }) {
  return <PipelineSnippets agent={agent} />;
}
