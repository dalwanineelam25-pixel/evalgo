// When Add agent lists the repositories on this computer (found by the new-agent acceptance test,
// 16 Nov): only before anything is typed, or once a typed path is checked and isn't a repository.
// Never while typing or checking: the list pushing Name and Connect down mid-edit made a click land
// on a repository row and silently swap the path.
export function showRepoSuggestions(typed: string, checkedPath: string, check: { pending: boolean; ok?: boolean }): boolean {
  const t = typed.trim();
  if (!t) return true;
  return t === checkedPath && !check.pending && check.ok === false;
}
