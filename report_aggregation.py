"""Observed-only report buckets; untested cells are deliberately absent."""
import json
import telemetry


def report_buckets(items):
    joints=[]
    for family,size in sorted({(x.get('family'),x.get('context_size')) for x in items if x.get('family') is not None and x.get('context_size') is not None}):
        rows=[x for x in items if x.get('family')==family and x.get('context_size')==size]
        passed=sum(x['status']=='pass' for x in rows);failed=sum(x['status']=='fail' for x in rows);errors=sum(x['status'] in ('error','cancelled') for x in rows)
        joints.append(dict(family=family,context_size=size,passed=passed,failed=failed,errors=errors,total=len(rows),accuracy=passed/len(rows),performance=telemetry.aggregate(c for x in rows for c in x.get('calls',[]))))
    families=sorted({x.get('family') for x in items if x.get('family')})
    macro=[]
    for family in families:
        rows=[x for x in items if x.get('family')==family]
        macro.append(sum(x['status']=='pass' for x in rows)/len(rows))
    return dict(by_family_context=joints,unique_families=len(families),unique_variants=len({(x.get('family'),x.get('variant',x.get('case_id'))) for x in items}),family_macro_accuracy=sum(macro)/len(macro) if macro else None,sample_note='Seeded synthetic template variants; repeats and context bands are not independent task families.')


def wilson(passed, total, z=1.959963984540054):
    """95% Wilson score interval for a pass rate; None when nothing was attempted."""
    if not total: return None
    p = passed / total; d = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / d
    half = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / d
    return [max(0.0, centre - half), min(1.0, centre + half)]


def agent_efficiency(items):
    """Tool-call efficiency across agent attempts that recorded it (suite 1.4+). Not part of pass/fail."""
    rows = [x for x in items if isinstance((x.get('details') or {}).get('efficiency'), dict)]
    if not rows: return None
    used = sum(x['details']['efficiency']['tool_calls'] for x in rows)
    minimum = sum(x['details']['efficiency']['min_tool_calls'] for x in rows)
    return dict(cases=len(rows), tool_calls=used, min_tool_calls=minimum,
                excess_calls=sum(x['details']['efficiency']['excess_calls'] for x in rows),
                failed_tool_calls=sum(x['details']['efficiency']['failed_tool_calls'] for x in rows),
                budget_exhausted=sum(bool(x.get('budget_exhausted')) for x in rows),
                mean_tool_calls=used / len(rows), ratio=round(min(1.0, minimum / used), 4) if used else None,
                note='ratio = minimum required calls / calls used; 1.0 is the leanest possible trace.')


def determinism(items, cfg):
    """At temperature 0 with repeats, do repeated attempts of a case produce identical output and tool traces?"""
    if (cfg.get('repeats') or 1) < 2 or cfg.get('temperature') not in (0, 0.0): return None
    groups = {}
    for x in items:
        if x.get('status') in ('error', 'cancelled'): continue
        sig = json.dumps([x.get('response'), [(e.get('operation'), e.get('args')) for e in x.get('events') or []]], sort_keys=True)
        groups.setdefault(x.get('case_id'), []).append(sig)
    groups = {k: v for k, v in groups.items() if len(v) >= 2}
    differing = sorted(k for k, v in groups.items() if len(set(v)) > 1)
    return dict(groups=len(groups), identical=len(groups) - len(differing), differing=len(differing), differing_cases=differing[:50],
                note='Compares final response text and tool-call sequence across repeats; errored attempts are excluded.')
