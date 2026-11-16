// People and access (UX §4; Arch §14.2, §16 R3): accounts and roles, teams and agent owners,
// approvals that need a second person, and delegations. Persona: head of engineering; CISO for independence.
import { useQuery } from "@tanstack/react-query";
import { Plus, UserX } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import type { Account, Binding } from "@/api/gen/types.gen";
import { errorText } from "@/api/queries";
import {
  accessQuery, dashboardQuery, meQuery, useAddAccount, useAddTeam, useCan, useEndDelegation, useSetAgentOrg,
  useSetDisabled, useSetIndependence, useSetRoles,
} from "@/api/org";
import { Ago } from "@/components/decision";
import { ErrorState, LoadingRows } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { LoadError } from "./bits";

const fail = (e: unknown) => toast.error(`Not saved: ${errorText(e)}`);

export function AccessSection() {
  const q = useQuery(accessQuery);
  const me = useQuery(meQuery).data;
  if (q.isPending) return <LoadingRows />;
  if (q.isError) return <LoadError error={q.error} retry={q.refetch} denied="Needs head of engineering." />;
  const v = q.data;
  const roleLabel = Object.fromEntries(v.roles.map((r) => [r.id, r.label]));
  const teamName = Object.fromEntries(v.teams.map((t) => [t.id as string, t.name as string]));
  const scope = (s: string) => (s === "org" ? "all teams" : teamName[s.slice(5)] ?? s.slice(5));
  return (
    <div className="space-y-8">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        Sign-in <Badge variant={v.mode === "accounts" ? "default" : "outline"}>{v.mode === "accounts" ? "On" : "Off: one local operator"}</Badge>
      </p>

      <section className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 font-semibold">People
            {/* Step 2f R5: in local mode one operator holds every role, so roles aren't enforced yet */}
            {v.mode !== "accounts" && <Badge variant="outline" className="border-wait font-normal text-wait">Roles apply once sign-in is on</Badge>}
          </h2>
          <AddPerson roles={v.roles} teams={v.teams as { id: string; name: string }[]} />
        </div>
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Person</TableHead><TableHead>Roles</TableHead><TableHead className="hidden md:table-cell">Added</TableHead><TableHead /></TableRow></TableHeader>
            <TableBody>
              {v.accounts.length === 0 && <TableRow><TableCell colSpan={4} className="text-sm text-muted-foreground">No accounts yet</TableCell></TableRow>}
              {v.accounts.map((a) => (
                <TableRow key={a.name} className={a.disabled ? "opacity-60" : undefined}>
                  <TableCell><div className="font-medium">{a.display}</div><div className="font-mono text-xs text-muted-foreground">{a.name}{a.disabled && " · off"}</div></TableCell>
                  <TableCell><div className="flex flex-wrap gap-1">{a.roles.map((b, i) => <Badge key={i} variant="outline">{roleLabel[b.role] ?? b.role} · {scope(b.scope ?? "org")}</Badge>)}</div></TableCell>
                  <TableCell className="hidden md:table-cell text-sm"><Ago at={a.created_at} /></TableCell>
                  <TableCell className="text-right"><PersonActions account={a} roles={v.roles} teams={v.teams as { id: string; name: string }[]} self={me?.name === a.name} /></TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </section>

      <AgentOwners teams={v.teams as { id: string; name: string }[]} people={v.accounts} />

      <Independence choices={v.independent_choices} on={v.independent} labels={Object.fromEntries(v.actions.map((a) => [a.id, a.label]))} />

      <section className="space-y-2">
        <h2 className="font-semibold">Delegations</h2>
        <Delegations rows={v.delegations as Delegation[]} labels={Object.fromEntries(v.actions.map((a) => [a.id, a.label]))} />
      </section>
    </div>
  );
}

function RolesEditor({ value, onChange, roles, teams }: {
  value: Binding[]; onChange: (b: Binding[]) => void; roles: { id: string; label: string }[]; teams: { id: string; name: string }[];
}) {
  const [role, setRole] = useState(roles[0]?.id ?? "");
  const [scope, setScope] = useState("org");
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1">
        {value.map((b, i) => (
          <Badge key={i} variant="secondary" className="gap-1">
            {roles.find((r) => r.id === b.role)?.label} · {b.scope === "org" ? "all teams" : teams.find((t) => `team:${t.id}` === b.scope)?.name}
            <button aria-label="Remove role" onClick={() => onChange(value.filter((_, j) => j !== i))}>×</button>
          </Badge>
        ))}
        {value.length === 0 && <span className="text-sm text-muted-foreground">No roles: can sign in and see nothing</span>}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Select value={role} onValueChange={setRole}>
          <SelectTrigger className="h-8 w-48" aria-label="Role"><SelectValue /></SelectTrigger>
          <SelectContent>{roles.map((r) => <SelectItem key={r.id} value={r.id}>{r.label}</SelectItem>)}</SelectContent>
        </Select>
        <Select value={scope} onValueChange={setScope}>
          <SelectTrigger className="h-8 w-40" aria-label="For"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="org">All teams</SelectItem>
            {teams.filter((t) => t.id !== "default").map((t) => <SelectItem key={t.id} value={`team:${t.id}`}>{t.name}</SelectItem>)}
          </SelectContent>
        </Select>
        <Button size="sm" variant="outline" onClick={() => !value.some((b) => b.role === role && b.scope === scope) && onChange([...value, { role, scope }])}>
          <Plus /> Add role
        </Button>
      </div>
    </div>
  );
}

function AddPerson({ roles, teams }: { roles: { id: string; label: string }[]; teams: { id: string; name: string }[] }) {
  const add = useAddAccount();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [display, setDisplay] = useState("");
  const [password, setPassword] = useState("");
  const [bindings, setBindings] = useState<Binding[]>([]);
  if (!useCan("access.manage")) return null;
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}><Plus /> Add person</Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader><DialogTitle>Add person</DialogTitle><DialogDescription>They sign in with this name and password.</DialogDescription></DialogHeader>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-2">
              <div className="space-y-1"><Label htmlFor="acc-name">Account name</Label><Input id="acc-name" value={name} onChange={(e) => setName(e.target.value.toLowerCase())} /></div>
              <div className="space-y-1"><Label htmlFor="acc-display">Name</Label><Input id="acc-display" value={display} onChange={(e) => setDisplay(e.target.value)} /></div>
            </div>
            <div className="space-y-1"><Label htmlFor="acc-pw">First password</Label><Input id="acc-pw" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} /><p className="text-xs text-muted-foreground">12 characters or more</p></div>
            <RolesEditor value={bindings} onChange={setBindings} roles={roles} teams={teams} />
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
            <Button disabled={!name || add.isPending} onClick={() => add.mutate({ name, display: display || name, roles: bindings, password: password || undefined }, {
              onSuccess: () => { toast.success(`Added ${display || name}`); setOpen(false); setName(""); setDisplay(""); setPassword(""); setBindings([]); },
              onError: fail,
            })}>Add person</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function PersonActions({ account, roles, teams, self }: {
  account: Account; roles: { id: string; label: string }[]; teams: { id: string; name: string }[]; self: boolean;
}) {
  const setRoles = useSetRoles();
  const setDisabled = useSetDisabled();
  const [open, setOpen] = useState(false);
  const [bindings, setBindings] = useState<Binding[]>(account.roles);
  return (
    <div className="flex justify-end gap-1">
      <Button size="sm" variant="ghost" onClick={() => { setBindings(account.roles); setOpen(true); }}>Roles</Button>
      {!self && (
        <Button size="sm" variant="ghost" onClick={() => setDisabled.mutate({ user: account.name, disabled: !account.disabled }, {
          onSuccess: () => toast.success(account.disabled ? "Turned on" : "Turned off; signed out everywhere"), onError: fail,
        })}>{account.disabled ? "Turn on" : <><UserX /> Turn off</>}</Button>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader><DialogTitle>Roles for {account.display}</DialogTitle><DialogDescription>Takes effect on their next request.</DialogDescription></DialogHeader>
          <RolesEditor value={bindings} onChange={setBindings} roles={roles} teams={teams} />
          <DialogFooter>
            <Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
            <Button disabled={setRoles.isPending} onClick={() => setRoles.mutate({ user: account.name, roles: bindings }, {
              onSuccess: () => { toast.success("Roles saved"); setOpen(false); }, onError: fail,
            })}>Save roles</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function AgentOwners({ teams, people }: { teams: { id: string; name: string }[]; people: Account[] }) {
  const dash = useQuery(dashboardQuery);
  const setOrg = useSetAgentOrg();
  const addTeam = useAddTeam();
  const [teamId, setTeamId] = useState("");
  const [teamName, setTeamName] = useState("");
  const save = (name: string, patch: { team?: string; owner?: string; risk_tier?: "high" | "medium" | "low" }) =>
    setOrg.mutate({ name, ...patch }, { onSuccess: () => toast.success("Saved"), onError: fail });
  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <h2 className="font-semibold">Teams and agent owners</h2>
        <form className="flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); addTeam.mutate({ id: teamId, name: teamName || teamId }, { onSuccess: () => { setTeamId(""); setTeamName(""); toast.success("Team added"); }, onError: fail }); }}>
          <div className="space-y-1"><Label htmlFor="team-id" className="text-xs">Team ID</Label><Input id="team-id" className="h-8 w-28" value={teamId} onChange={(e) => setTeamId(e.target.value.toLowerCase())} /></div>
          <div className="space-y-1"><Label htmlFor="team-name" className="text-xs">Name</Label><Input id="team-name" className="h-8 w-36" value={teamName} onChange={(e) => setTeamName(e.target.value)} /></div>
          <Button size="sm" variant="outline" disabled={!teamId}><Plus /> Add team</Button>
        </form>
      </div>
      {dash.isPending ? <LoadingRows rows={2} /> : dash.isError ? <ErrorState error={dash.error} retry={dash.refetch} /> : (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader><TableRow><TableHead>Agent</TableHead><TableHead>Team</TableHead><TableHead>Owner</TableHead><TableHead>Risk</TableHead></TableRow></TableHeader>
            <TableBody>
              {dash.data.agents.map((a) => (
                <TableRow key={a.agent}>
                  <TableCell className="font-medium">{a.agent}</TableCell>
                  <TableCell>
                    <Select value={a.team} onValueChange={(team) => save(a.agent, { team })}>
                      <SelectTrigger className="h-8 w-36" aria-label={`Team for ${a.agent}`}><SelectValue /></SelectTrigger>
                      <SelectContent>{teams.map((t) => <SelectItem key={t.id} value={t.id}>{t.name}</SelectItem>)}</SelectContent>
                    </Select>
                  </TableCell>
                  <TableCell><OwnerSelect agent={a.agent} people={people} onSave={(owner) => save(a.agent, { owner })} /></TableCell>
                  <TableCell>
                    <div className="flex items-center gap-1.5">
                      <Select value={a.risk_source === "set" ? a.risk_tier ?? "" : ""} onValueChange={(v) => save(a.agent, { risk_tier: v as "high" })}>
                        <SelectTrigger className="h-8 w-28" aria-label={`Risk for ${a.agent}`}><SelectValue placeholder={a.risk_tier ?? "unknown"} /></SelectTrigger>
                        <SelectContent>{["high", "medium", "low"].map((r) => <SelectItem key={r} value={r}>{r}</SelectItem>)}</SelectContent>
                      </Select>
                      {a.risk_source === "inferred" && <Badge variant="outline" className="text-xs font-normal">inferred</Badge>}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}

function OwnerSelect({ agent, people, onSave }: { agent: string; people: Account[]; onSave: (o: string) => void }) {
  const [value, setValue] = useState<string>("");
  if (people.length === 0) return <span className="text-sm text-muted-foreground">Local operator</span>;
  return (
    <Select value={value} onValueChange={(o) => { setValue(o); onSave(o); }}>
      <SelectTrigger className="h-8 w-40" aria-label={`Owner of ${agent}`}><SelectValue placeholder="Set owner" /></SelectTrigger>
      <SelectContent>{people.filter((p) => !p.disabled).map((p) => <SelectItem key={p.name} value={p.name}>{p.display}</SelectItem>)}</SelectContent>
    </Select>
  );
}

function Independence({ choices, on, labels }: { choices: string[]; on: string[]; labels: Record<string, string> }) {
  const save = useSetIndependence();
  const can = useCan("policy.independence");
  const [value, setValue] = useState<string[]>(on);
  const changed = [...value].sort().join() !== [...on].sort().join();
  return (
    <section className="space-y-2">
      <h2 className="font-semibold">Needs a second person</h2>
      <ul className="grid gap-1.5 sm:grid-cols-2">
        {choices.map((a) => (
          <li key={a} className="flex items-center gap-2 text-sm">
            <Checkbox id={`ind-${a}`} checked={value.includes(a)} disabled={!can}
                      onCheckedChange={(c) => setValue(c ? [...value, a] : value.filter((x) => x !== a))} />
            <Label htmlFor={`ind-${a}`} className="font-normal">{labels[a] ?? a}</Label>
          </li>
        ))}
      </ul>
      {can && changed && <Button size="sm" onClick={() => save.mutate(value, { onSuccess: () => toast.success("Saved"), onError: fail })}>Save</Button>}
      {!can && <p className="text-xs text-muted-foreground">Set by the CISO</p>}
    </section>
  );
}

type Delegation = { id: number; from_name: string; to_name: string; action: string; scope: string; reason: string;
  starts_at: number; ends_at: number; revoked_at: number | null; active: boolean };

function Delegations({ rows, labels }: { rows: Delegation[]; labels: Record<string, string> }) {
  const end = useEndDelegation();
  if (rows.length === 0) return <p className="text-sm text-muted-foreground">None</p>;
  return (
    <div className="overflow-x-auto rounded-lg border">
      <Table>
        <TableHeader><TableRow><TableHead>Right</TableHead><TableHead>From → to</TableHead><TableHead>Until</TableHead><TableHead /></TableRow></TableHeader>
        <TableBody>
          {rows.map((d) => (
            <TableRow key={d.id} className={d.active ? undefined : "opacity-60"}>
              <TableCell className="text-sm">{labels[d.action] ?? d.action}<div className="text-xs text-muted-foreground">{d.reason}</div></TableCell>
              <TableCell className="text-sm">{d.from_name} → {d.to_name}</TableCell>
              <TableCell className="text-sm">{d.revoked_at ? "ended" : new Date(d.ends_at * 1000).toLocaleDateString()}</TableCell>
              <TableCell className="text-right">{d.active && <Button size="sm" variant="ghost" onClick={() => end.mutate(d.id, { onError: fail })}>End</Button>}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
