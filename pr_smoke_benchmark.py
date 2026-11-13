"""PR smoke: fixed fork-PR load matrix (same request shape, two context regimes).

Purpose: one short, comparable load benchmark for evaluating vLLM fork pull requests.
The matrix is fixed so runs from different builds line up row-for-row:

* short regime - up to 16K context, concurrency 1 and 8
* long regime  - up to 128K context, concurrency 1 and 4

Every (context, concurrency) pair runs the same two waves as the generic concurrency
sweep (see ``concurrency_benchmark``): a prefill probe of ``N`` simultaneous
``max_tokens=1`` requests, then ``requests_per_level`` generation requests with at most
``N`` in flight. Prompts carry a unique nonce per run/phase/context/level/request so
prefix caching cannot share KV across bands.

This module is pure: matrix, validation and prompt math only.
"""
SHORT_CONTEXTS = (2048, 4096, 8192, 16384)
SHORT_LEVELS = (1, 8)
LONG_CONTEXTS = (32768, 65536, 131072)
LONG_LEVELS = (1, 4)

DEFAULT_REQUESTS = 16
MAX_REQUESTS = 1024
MAX_CONTEXT = 1048576
SAFE_OVERHEAD_TOKENS = 256          # chat-template allowance, matches the concurrency check
PREFILL_ALLOWANCE_TPS = 400         # conservative; below any working local engine
MAX_TIMEOUT_S = 1800


def _int(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def default_plan(context_cap=None):
    """Ordered (context, concurrency) pairs, short regime first.

    ``context_cap`` is a ceiling: bands above it are clamped down to the cap and keep
    ``requested_context_size`` so a clamped run is never mistaken for a full-length one.
    """
    rows = []
    for regime, contexts, levels in (('short', SHORT_CONTEXTS, SHORT_LEVELS),
                                     ('long', LONG_CONTEXTS, LONG_LEVELS)):
        for ctx in contexts:
            used = min(ctx, context_cap) if context_cap else ctx
            for level in levels:
                row = {'regime': regime, 'context_size': used, 'concurrency': level}
                if used != ctx:
                    row['requested_context_size'] = ctx
                rows.append(row)
    return rows


def levels(rows=None):
    return sorted({r['concurrency'] for r in (rows if rows is not None else default_plan())})


def contexts(rows=None):
    return sorted({r['context_size'] for r in (rows if rows is not None else default_plan())})


def label(rows=None):
    rows = rows if rows is not None else default_plan()
    parts = []
    for regime in ('short', 'long'):
        band = [r for r in rows if r['regime'] == regime]
        if not band:
            continue
        ctx = max(r['context_size'] for r in band)
        lv = sorted({r['concurrency'] for r in band})
        parts.append(f"c{','.join(map(str, lv))} up to {_k(ctx)}")
    return ' / '.join(parts)


def _k(n):
    return f'{round(n / 1024)}K' if n >= 1024 else str(n)


def validate_pr_smoke(data):
    """Validate the operator-adjustable subset; the matrix itself is fixed."""
    count = data.get('requests_per_level', DEFAULT_REQUESTS)
    cap = data.get('context_cap')
    peak = max(levels())
    if not _int(count, peak, MAX_REQUESTS):
        raise ValueError(f'requests_per_level must be at least the largest concurrency level ({peak}) and at most {MAX_REQUESTS}')
    if cap is not None and not _int(cap, 64, MAX_CONTEXT):
        raise ValueError('context_cap must be an integer from 64 to 1048576, or null')
    return {'requests_per_level': count, 'context_cap': cap}


def planned_calls(rows, requests_per_level):
    """Probe calls (one wave per pair, size = concurrency) + generation calls."""
    return sum(r['concurrency'] + requests_per_level for r in rows)


def planned_prompt_bytes(rows, requests_per_level):
    """Approximate prompt payload: 4 chars/token for every planned request."""
    return sum((r['concurrency'] + requests_per_level) * r['context_size'] * 4 for r in rows)


def effective_timeout(base_timeout_s, context_size):
    """Per-context request timeout, same prefill allowance as the quality sweep.

    A 128K prefill cannot finish in a 300s budget on a shared endpoint; the fixed
    concurrency sweep keeps the operator's exact timeout, so this case is explicit.
    """
    return min(MAX_TIMEOUT_S, base_timeout_s + max(0, int(context_size) - 8192) // PREFILL_ALLOWANCE_TPS)


def band_fit_errors(rows, max_tokens, limits):
    """Return human-readable messages for bands that do not fit a model's context limit.

    ``limits`` maps model name -> registered context limit.
    """
    out = []
    for name, limit in limits.items():
        for row in rows:
            need = row['context_size'] + max_tokens + SAFE_OVERHEAD_TOKENS
            if need > limit:
                safe = max(64, limit - max_tokens - SAFE_OVERHEAD_TOKENS)
                out.append(f"{name} has a registered context limit of {limit}; the "
                           f"{_k(row['context_size'])} band needs {need} (context + output + template). "
                           f"Lower max_tokens, or set context_cap to at most {safe}.")
                break
    return out
