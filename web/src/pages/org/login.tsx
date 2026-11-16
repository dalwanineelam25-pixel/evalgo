// Sign in (UX §4; open decision O16, built as local accounts). Full page over the shell.
// Persona: anyone with an account. Job: get in, or create the first admin account on a fresh install.
import { useQuery } from "@tanstack/react-query";
import { getRouteApi, Link, useNavigate } from "@tanstack/react-router";
import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { errorText } from "@/api/queries";
import { meQuery, useFirstAdmin, useLogin } from "@/api/org";
import { LoadingRows } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const route = getRouteApi("/login");

export function LoginPage() {
  const { next } = route.useSearch();
  const navigate = useNavigate();
  const me = useQuery(meQuery);
  const login = useLogin();
  const first = useFirstAdmin();
  const [name, setName] = useState("");
  const [display, setDisplay] = useState("");
  const [password, setPassword] = useState("");
  const done = () => navigate({ to: next && next.startsWith("/") && !next.startsWith("//") ? next : "/agents" });
  const creating = me.data?.needs_first_admin;
  const pending = login.isPending || first.isPending;
  const error = login.error ?? first.error;

  return (
    <main className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-background p-4">
      <div className="w-full max-w-sm space-y-6">
        <div className="flex items-center gap-2">
          <span className="flex size-9 items-center justify-center rounded-md bg-primary text-primary-foreground"><ShieldCheck className="size-5" /></span>
          <span className="text-lg font-semibold">EvalGo</span>
        </div>
        {me.isPending ? <LoadingRows rows={2} /> : me.data?.mode === "local" ? (
          <div className="space-y-3">
            <h1 className="text-xl font-semibold">Sign-in is off</h1>
            <p className="text-sm text-muted-foreground">One local operator.</p>
            <Button asChild><Link to="/agents">Open EvalGo</Link></Button>
          </div>
        ) : me.data?.signed_in ? (
          <div className="space-y-3">
            <h1 className="text-xl font-semibold">Signed in as {me.data.display}</h1>
            <Button onClick={done}>Continue</Button>
          </div>
        ) : (
          <form className="space-y-4" onSubmit={(e) => {
            e.preventDefault();
            if (creating) first.mutate({ name, display: display || name, password }, { onSuccess: done });
            else login.mutate({ name, password }, { onSuccess: done });
          }}>
            <h1 className="text-xl font-semibold">{creating ? "Create the admin account" : "Sign in"}</h1>
            {error && <Alert variant="destructive"><AlertDescription>{errorText(error)}</AlertDescription></Alert>}
            <div className="space-y-1.5">
              <Label htmlFor="name">Account name</Label>
              <Input id="name" autoComplete="username" value={name} onChange={(e) => setName(e.target.value.toLowerCase())} required autoFocus />
            </div>
            {creating && (
              <div className="space-y-1.5">
                <Label htmlFor="display">Your name</Label>
                <Input id="display" autoComplete="name" value={display} onChange={(e) => setDisplay(e.target.value)} />
              </div>
            )}
            <div className="space-y-1.5">
              <Label htmlFor="password">Password</Label>
              <Input id="password" type="password" autoComplete={creating ? "new-password" : "current-password"}
                     minLength={creating ? 12 : undefined} value={password} onChange={(e) => setPassword(e.target.value)} required />
              {creating && <p className="text-xs text-muted-foreground">12 characters or more</p>}
            </div>
            <Button type="submit" className="w-full" disabled={pending}>{creating ? "Create and sign in" : "Sign in"}</Button>
          </form>
        )}
      </div>
    </main>
  );
}
