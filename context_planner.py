"""Deterministic category-sweep context planner."""
from __future__ import annotations


import math

# Common sizes: powers of two plus the 1.5x steps between them (all multiples of 2048).
COMMON_SIZES=(2048,4096,8192,12288,16384,24576,32768,49152,65536,98304,131072,196608,262144,393216,524288,786432,1048576)


def context_ladder(long,count):
    """Short baseline to `long` with the most even step sizes the common sizes allow.

    Picks the interior bands that minimise the largest step (ratio between
    neighbouring bands), then prefers spacing closest to an even log scale, so a
    sweep never jumps from mid-length straight to the model maximum.
    """
    from itertools import combinations
    if count<=1 or long<=2048:return [long]
    inner=[s for s in COMMON_SIZES if 2048<s<long]
    if len(inner)<=count-2:return [2048]+inner+[long]
    ideal=[math.log(2048)+(math.log(long)-math.log(2048))*i/(count-1) for i in range(count)]
    def score(mid):
        bands=[2048,*mid,long]
        worst=max(b/a for a,b in zip(bands,bands[1:]))
        drift=sum((math.log(v)-t)**2 for v,t in zip(bands,ideal))
        return (round(worst,6),drift)
    return [2048,*min(combinations(inner,count-2),key=score),long]


def build_plan(suite, seed, models, max_tokens, tracks=None, context_cap=None):
    import tasks
    if suite not in {'smoke', 'core', 'extended'}:
        raise ValueError('unknown suite')
    if not models:
        raise ValueError('at least one model is required')
    limits = [m.get('context_limit') for m in models]
    if any(not isinstance(x, int) or isinstance(x, bool) or x < 1 for x in limits):
        raise ValueError('models require registered context_limit')
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or not 1<=max_tokens<=32768:
        raise ValueError('max_tokens must be positive')
    model_limit = min(limits)
    headroom = max(4096, max_tokens + 1024)
    ceiling = model_limit - headroom
    if context_cap is not None:
        if not isinstance(context_cap, int) or isinstance(context_cap, bool) or context_cap < 1:
            raise ValueError('context_cap must be a positive integer or None')
        ceiling = min(ceiling, context_cap)
    ceiling = max(0, ceiling)
    if ceiling < 1:
        raise ValueError('context budget is smaller than output/tool headroom')

    per_family = {'smoke': 3, 'core': 4, 'extended': 6}[suite]
    long=(ceiling//2048)*2048 if ceiling>=4096 else ceiling
    sizes=context_ladder(long,per_family)
    base = tasks.generate_cases('extended', seed, [sizes[0]], tracks)
    per_family = {'smoke': 3, 'core': 4, 'extended': 6}[suite]
    grouped = {}
    for case in base:
        entries = grouped.setdefault(case['family'], [])
        if len(entries) < per_family:
            entries.append(case)
    cases = []
    for family, entries in grouped.items():
        # One baseline and at most one representative long variant per family;
        # remaining selected variants cycle through bands instead of cartesian sweep.
        ordered_sizes = sorted(sizes)
        for j, entry in enumerate(entries[:per_family]):
            size = ordered_sizes[j] if j<len(ordered_sizes) else ordered_sizes[j%max(1,len(ordered_sizes)-1)]
            cases.append({'family': family, 'track': entry['track'], 'variant': entry['variant'], 'context_size': size})
    cases.sort(key=lambda c:(c['context_size'],c['family'],c['variant']))
    contexts = sorted({c['context_size'] for c in cases})
    by_family = []
    for family, entries in grouped.items():
        selected = [c for c in cases if c['family'] == family]
        by_family.append({'family': family, 'track': entries[0]['track'], 'contexts': sorted({c['context_size'] for c in selected}), 'cases': len(selected)})
    # Prompt size uses the documented 4 chars/token approximation, scaled for
    # JSON/system/tool framing overhead; no suite-by-context cartesian materialization.
    estimated_prompt_bytes = sum(c['context_size'] * 4 + 2048 for c in cases)
    notes = ['Shared ceiling is the minimum registered model limit minus output/tool headroom.', 'Prompt length is a 4-characters-per-token estimate; serving tokenization may differ.', 'Variants are assigned to representative context bands, not repeated across every band.', 'Different variants occupy each band; these are descriptive context/category results, not a paired same-case context-only experiment.']
    return {'mode': 'category_sweep', 'version': '2', 'suite_version':tasks.SUITE_VERSION, 'model_limit': model_limit, 'ceiling': ceiling, 'headroom': headroom, 'contexts': contexts, 'cases': cases, 'total_cases': len(cases), 'by_family': by_family, 'estimated_prompt_bytes': estimated_prompt_bytes, 'notes': notes}
