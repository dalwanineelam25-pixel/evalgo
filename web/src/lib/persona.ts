// Who is looking (UX pick 1A): each person gets their own home through "View as".
// There's no login yet (open decision O16), so the choice is remembered in this browser;
// a link can set it with ?as=. When login lands, the signed-in role takes its place.
import { useQuery } from "@tanstack/react-query";
import { useEffect, useSyncExternalStore } from "react";
import { meQuery } from "@/api/ux";

export const PERSONAS = [
  { key: "engineer", label: "Engineer" },
  { key: "pm", label: "Product manager" },
  { key: "eval", label: "Evaluation owner" },
  { key: "release", label: "Release owner" },
  { key: "head_product", label: "Head of product" },
  { key: "head_eng", label: "Head of engineering" },
  { key: "ciso", label: "CISO" },
] as const;

export type Persona = (typeof PERSONAS)[number]["key"];

const KEY = "evalgo.persona";
const listeners = new Set<() => void>();

export function isPersona(v: unknown): v is Persona {
  return PERSONAS.some((p) => p.key === v);
}

function read(): Persona {
  try {
    const v = localStorage.getItem(KEY);
    return isPersona(v) ? v : "engineer";
  } catch {
    return "engineer";
  }
}

export function setPersona(p: Persona) {
  try { localStorage.setItem(KEY, p); } catch { /* private window: the choice lasts this page only */ }
  current = p;
  listeners.forEach((l) => l());
}

let current: Persona | null = null;

export function usePersona(): Persona {
  return useSyncExternalStore(
    (cb) => { listeners.add(cb); return () => listeners.delete(cb); },
    () => (current ??= read()),
    () => "engineer",
  );
}

export function personaLabel(p: Persona): string {
  return PERSONAS.find((x) => x.key === p)?.label ?? p;
}

/** The homes this person may open: every one locally, only their roles' homes once signed in.
 * If the remembered choice isn't one of them, switch to their first. */
export function useAllowedPersonas(): (typeof PERSONAS)[number][] {
  const me = useQuery(meQuery).data;
  const persona = usePersona();
  const held = me?.personas?.filter(isPersona);
  const allowed = held?.length ? PERSONAS.filter((p) => held.includes(p.key)) : [...PERSONAS];
  useEffect(() => {
    if (held?.length && !held.includes(persona)) setPersona(held[0]);
  }, [held?.join(), persona]);  // eslint-disable-line react-hooks/exhaustive-deps
  return allowed;
}
