"""Runner integration for the PR smoke load matrix (benchmark_type='pr_smoke').

Reuses the concurrency sweep's waves and server-metrics attribution:
same request shape, fixed (context, concurrency) pairs for fork-PR comparison.
"""
import asyncio
import json
import time
import uuid

import concurrency_benchmark as cb
import pr_smoke_benchmark as pr

ALLOWED = {'benchmark_type', 'name', 'model_ids', 'requests_per_level', 'max_tokens', 'timeout_s',
           'max_calls', 'temperature', 'seed', 'repeats', 'max_cost_usd', 'allow_paid',
           'fixed_output_length', 'context_cap'}
DEFAULTS = {'name': '', 'model_ids': None, 'requests_per_level': pr.DEFAULT_REQUESTS, 'max_tokens': 256,
            'timeout_s': 300, 'max_calls': 20000, 'temperature': 0.0, 'seed': 42, 'repeats': 1,
            'max_cost_usd': 0, 'allow_paid': False, 'fixed_output_length': True, 'context_cap': None}
PROMPT_BUDGET_BYTES = 128 * 1024 * 1024


def _int(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


class PrSmokeMixin:
    def _create_pr_smoke(self, d):
        unknown = set(d) - ALLOWED
        if unknown:
            raise ValueError('Unknown run fields for a PR smoke test: ' + ', '.join(sorted(unknown)))
        cfg = dict(DEFAULTS); cfg.update(d); cfg['benchmark_type'] = 'pr_smoke'
        cfg.update(pr.validate_pr_smoke(cfg))
        rows = pr.default_plan(cfg['context_cap'])
        cfg['pr_smoke_plan'] = rows
        ids = cfg['model_ids']
        if (not isinstance(ids, list) or not ids or len(ids) > 8
                or any(not isinstance(x, str) or not x for x in ids) or len(set(ids)) != len(ids)):
            raise ValueError('Invalid model_ids')
        if cfg['repeats'] != 1:
            raise ValueError('PR smoke tests use repeats=1; raise requests_per_level instead')
        if not _int(cfg['max_tokens'], 1, 32768) or not _int(cfg['timeout_s'], 1, 1800) or not _int(cfg['max_calls'], 1, 20000) \
                or not _int(cfg['seed'], -2**31, 2**31 - 1):
            raise ValueError('Invalid numeric limits')
        if not isinstance(cfg['temperature'], (int, float)) or isinstance(cfg['temperature'], bool) or not 0 <= cfg['temperature'] <= 2:
            raise ValueError('Invalid temperature')
        if cfg['allow_paid'] is not False or cfg['max_cost_usd'] not in (0, 0.0):
            raise ValueError('PR smoke tests never use paid providers (allow_paid must be false, max_cost_usd 0)')
        if not isinstance(cfg['fixed_output_length'], bool):
            raise ValueError('Invalid fixed_output_length')
        if not isinstance(cfg['name'], str) or len(cfg['name']) > 120:
            raise ValueError('Invalid run name')
        with self.s.connect() as c:
            models = [dict(x) for x in c.execute('select * from models where id in (%s)' % ','.join('?' * len(ids)), ids)]
        if len(models) != len(ids):
            raise ValueError('Unknown model')
        models.sort(key=lambda m: ids.index(m['id']))
        prov = {p['id']: p for p in self.s.providers()}
        if any(prov.get(m['provider_id'], {}).get('kind') not in ('openai', 'openwebui') for m in models):
            raise ValueError('PR smoke tests run only against private OpenAI-compatible/OpenWebUI endpoints, never OpenRouter')
        fits = pr.band_fit_errors(rows, cfg['max_tokens'], {m['name']: m['context_limit'] for m in models})
        if fits:
            raise ValueError(fits[0])
        per_model = pr.planned_calls(rows, cfg['requests_per_level'])
        if per_model * len(models) > cfg['max_calls']:
            raise ValueError(f'Planned {per_model * len(models)} requests exceed max_calls {cfg["max_calls"]}')
        if pr.planned_prompt_bytes(rows, cfg['requests_per_level']) * len(models) > PROMPT_BUDGET_BYTES:
            raise ValueError('Planned prompts exceed the 128 MiB budget; lower the context cap or requests per level')
        rid = uuid.uuid4().hex; created_at = time.time()
        label = pr.label(rows)
        if cfg['name'].strip().lower() in ('', 'run', 'broodbench run'):
            stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(created_at))
            cfg['name'] = (f"{' + '.join(m['name'] for m in models)} | PR smoke {label} | out {cfg['max_tokens']} "
                           f"| {stamp} | {rid[:8]}")[:120]
        cfg.update(models=models, providers=[{k: p[k] for k in ('id', 'name', 'kind', 'base_url')} for p in prov.values() if p['id'] in {m['provider_id'] for m in models}],
                   suite='pr_smoke', context_mode='fixed', context_sizes=pr.contexts(rows),
                   concurrency_levels=pr.levels(rows), pr_smoke_label=label,
                   pricing={}, spend_usd=0.0, spend_source='none_private_endpoint',
                   concurrency_results={}, concurrency_method={
                       'matrix': f'Fixed fork-PR matrix: {label}. Every (context, concurrency) pair runs the same waves; the matrix is identical for every build so rows line up across PRs.',
                       'probe': 'Per pair: one wave of N simultaneous max_tokens=1 requests. aggregate_prefill_tps = computed prompt tokens / probe wall seconds (includes queueing, transport and one sampled token).',
                       'generation': 'Per pair: requests_per_level requests with at most N in flight. output_tps = completion tokens / wave wall seconds. decode_tps = per-request stream speed (client estimate); server_decode_tps = vLLM per-request decode time when attributable.',
                       'prefill_tps': 'Per-request prefill rate under load from vLLM counter deltas; only when the endpoint is idle at both boundaries and request/token counts match exactly.',
                       'timeout': f"Per-request timeout = base timeout + (context - 8192)/{pr.PREFILL_ALLOWANCE_TPS} s, capped at {pr.MAX_TIMEOUT_S} s; the effective value is recorded per level.",
                       'prompts': 'Unique leading nonce per run/phase/context/level/request so prefix caching cannot share KV; cached tokens are recorded.'})
        with self.s.connect() as c:
            c.execute('insert into runs(id,name,status,created_at,config,progress_total) values(?,?,?,?,?,?)',
                      (rid, cfg['name'], 'queued', created_at, json.dumps(cfg), per_model * len(models)))
            c.execute('insert into queue(run_id,config) values(?,?)', (rid, json.dumps(cfg)))
        return self.get(rid)

    async def _run_pr_smoke(self, rid, cfg):
        status = 'done'
        rows_plan = cfg['pr_smoke_plan']
        try:
            for model in cfg['models']:
                p = next((x for x in self.s.providers() if x['id'] == model['provider_id']), None)
                if not p:
                    raise RuntimeError('Configured provider missing')
                rows = cfg['concurrency_results'].setdefault(model['id'], [])
                for plan_row in rows_plan:
                    if rid in self.cancel:
                        raise asyncio.CancelledError()
                    level, ctx, regime = plan_row['concurrency'], plan_row['context_size'], plan_row['regime']
                    timeout = pr.effective_timeout(cfg['timeout_s'], ctx)
                    wave = dict(ctx=ctx, timeout_s=timeout, case_prefix='pr', regime=regime)
                    probe = await self._concurrency_wave(rid, cfg, p, model, 'probe', level, level, rid[:8], **wave)
                    gen = await self._concurrency_wave(rid, cfg, p, model, 'gen', level, cfg['requests_per_level'], rid[:8], **wave)
                    row = cb.summarize_level(level, gen[0], gen[1], gen[2], gen[3], gen[4],
                                             probe[0], probe[1], probe[2], probe[3], probe[4])
                    row.update(context_size=ctx, regime=regime, effective_timeout_s=timeout, measured_at=time.time())
                    if 'requested_context_size' in plan_row:
                        row['requested_context_size'] = plan_row['requested_context_size']
                    rows.append(row)
                    with self.s.connect() as c:
                        c.execute('update runs set config=? where id=?', (json.dumps(cfg), rid))
        except asyncio.CancelledError:
            status = 'cancelled'
        except Exception as e:
            status = 'error'; cfg['run_error'] = f'{type(e).__name__}: {str(e)[:500]}'
        if rid in self.cancel:
            status = 'cancelled'
        with self.s.connect() as c:
            c.execute('update runs set status=?,config=? where id=?', (status, json.dumps(cfg), rid))
        self.cancel.discard(rid)
