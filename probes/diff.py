"""Compare two state snapshots ({table: {key: row}}) into a state diff."""


def diff(before: dict, after: dict) -> dict:
    out = {}
    for table in sorted(set(before) | set(after)):
        b, a = before.get(table, {}), after.get(table, {})
        added = [a[k] for k in sorted(set(a) - set(b))]
        removed = [b[k] for k in sorted(set(b) - set(a))]
        changed = [{"key": k, "field": f, "before": b[k].get(f), "after": a[k].get(f)}
                   for k in sorted(set(a) & set(b)) for f in sorted(set(a[k]) | set(b[k]))
                   if a[k].get(f) != b[k].get(f)]
        if added or removed or changed:
            out[table] = {"added": added, "removed": removed, "changed": changed}
    return out
