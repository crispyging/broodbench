"""Concurrency sweep plumbing. Fixtures verify harness behaviour, not model performance."""
import asyncio
import pytest
import concurrency_benchmark as cb
from metrics_capture import parse_snapshot


def test_concurrency_levels_are_bounded_and_requests_cover_each_level():
    cfg = cb.validate_concurrency({'concurrency_levels': [1, 2, 4], 'requests_per_level': 4})
    assert cfg['concurrency_levels'] == [1, 2, 4]
    assert cfg['requests_per_level'] == 4


@pytest.mark.parametrize('payload', [
    {'concurrency_levels': [65], 'requests_per_level': 65},
    {'concurrency_levels': [4], 'requests_per_level': 3},
    {'concurrency_levels': [2, 2], 'requests_per_level': 4},
    {'concurrency_levels': [True], 'requests_per_level': 4},
    {'concurrency_levels': [], 'requests_per_level': 4},
])
def test_rejects_unsafe_concurrency_and_insufficient_requests(payload):
    with pytest.raises(ValueError):
        cb.validate_concurrency(payload)


def test_levels_are_sorted_ascending():
    assert cb.validate_concurrency({'concurrency_levels': [8, 1, 4], 'requests_per_level': 8})['concurrency_levels'] == [1, 4, 8]


def test_planned_calls_include_prefill_probe_wave():
    # each level: one probe wave of `level` requests plus requests_per_level generation requests
    assert cb.planned_calls([1, 2, 4], 8) == (1 + 8) + (2 + 8) + (4 + 8)


def test_prompts_have_unique_leading_text_so_prefix_cache_cannot_share():
    a = cb.build_messages(2048, seed=42, run_tag='abc', phase='gen', level=4, index=0)
    b = cb.build_messages(2048, seed=42, run_tag='abc', phase='gen', level=4, index=1)
    p = cb.build_messages(2048, seed=42, run_tag='abc', phase='probe', level=4, index=0)
    texts = [m[0]['content'] for m in (a, b, p)]
    assert len({t[:64] for t in texts}) == 3
    assert all(len(m) == 1 and m[0]['role'] == 'user' for m in (a, b, p))
    assert 2048 * 4 * 0.9 <= len(texts[0]) <= 2048 * 4 * 1.1
    assert cb.build_messages(2048, seed=42, run_tag='abc', phase='gen', level=4, index=0) == a


def test_run_wave_respects_limit_and_records_actual_overlap():
    async def scenario():
        async def call(i):
            await asyncio.sleep(0.05)
            return {'i': i}
        return await cb.run_wave(call, total=10, concurrency=4)
    out = asyncio.run(scenario())
    assert out['max_in_flight'] == 4
    assert sorted(r['value']['i'] for r in out['results']) == list(range(10))
    assert out['wall_s'] >= 0.05 * 3 * 0.9  # ceil(10/4)=3 waves of 50 ms


def test_run_wave_captures_exceptions_per_request_without_aborting_batch():
    async def scenario():
        async def call(i):
            await asyncio.sleep(0.01)
            if i == 2:
                raise ValueError('boom')
            return {'i': i}
        return await cb.run_wave(call, total=4, concurrency=2)
    out = asyncio.run(scenario())
    errors = [r for r in out['results'] if r['error']]
    assert len(errors) == 1 and errors[0]['error'] == 'ValueError' and errors[0]['index'] == 2
    assert len(out['results']) == 4


def _metrics(requests=0, prompt=0, generated=0, prefill_s=0.0, decode_s=0.0, computed=0, running=0, start=1):
    vals = {'request_success_total': requests, 'num_requests_running': running, 'num_requests_waiting': 0,
            'request_prompt_tokens_sum': prompt, 'request_generation_tokens_sum': generated,
            'request_prefill_time_seconds_sum': prefill_s, 'request_decode_time_seconds_sum': decode_s,
            'request_prefill_kv_computed_tokens_sum': computed}
    for n in ('request_prompt_tokens', 'request_generation_tokens', 'request_prefill_time_seconds',
              'request_decode_time_seconds', 'request_prefill_kv_computed_tokens'):
        vals[n + '_count'] = requests
    text = 'process_start_time_seconds %s\n' % start + '\n'.join(
        'vllm:%s{engine="0",model_name="m"} %s' % (k, v) for k, v in vals.items())
    return parse_snapshot(text, 'm')


def test_batch_measurement_reports_per_request_server_phase_rates():
    before = _metrics()
    after = _metrics(requests=4, prompt=4000, generated=404, prefill_s=2.0, decode_s=10.0, computed=3600)
    m, reason = cb.batch_measurement(before, after, count=4, prompt_tokens=4000, completion_tokens=404)
    assert reason is None
    assert m['prefill_tps'] == 1800          # computed tokens / summed per-request prefill seconds
    assert m['decode_tps'] == 40             # (404-4 first tokens) / summed per-request decode seconds
    assert m['computed_prompt_tokens'] == 3600 and m['cached_tokens'] == 400
    assert m['source'] == 'vllm_batch_metrics'


@pytest.mark.parametrize('after,why', [
    (dict(requests=5, prompt=4000, generated=404, prefill_s=2, decode_s=10, computed=3600), 'count'),
    (dict(requests=4, prompt=4100, generated=404, prefill_s=2, decode_s=10, computed=3600), 'usage'),
    (dict(requests=4, prompt=4000, generated=404, prefill_s=2, decode_s=10, computed=3600, running=1), 'idle'),
    (dict(requests=4, prompt=4000, generated=404, prefill_s=2, decode_s=10, computed=3600, start=2), 'restart'),
])
def test_batch_measurement_refuses_contaminated_intervals(after, why):
    m, reason = cb.batch_measurement(_metrics(), _metrics(**after), count=4, prompt_tokens=4000, completion_tokens=404)
    assert m is None and why in reason


def test_batch_measurement_unavailable_without_metrics():
    m, reason = cb.batch_measurement(None, None, count=1, prompt_tokens=1, completion_tokens=1)
    assert m is None and 'unavailable' in reason


def _req(status='completed', prompt=1000, out=100, ttft=0.2, latency=1.0, decode_tps=50.0, decode_s=1.98, cached=0):
    ok = status == 'completed'
    return {'status': status, 'latency_s': latency, 'prompt_tokens': prompt if ok else None,
            'completion_tokens': out if ok else None,
            'calls': [] if not ok else [{'prompt_tokens': prompt, 'completion_tokens': out, 'cached_tokens': cached,
                                         'ttft_s': ttft, 'decode_tps': decode_tps, 'decode_seconds': decode_s,
                                         'decode_source': 'client_observed_estimate'}]}


def test_summarize_level_separates_aggregate_throughput_from_per_request_speed():
    gen = [_req(ttft=t) for t in (0.1, 0.2, 0.3, 0.4)] + [_req(status='error')]
    row = cb.summarize_level(concurrency=4, gen_results=gen, gen_wall_s=2.0, gen_max_in_flight=4,
                             gen_metrics=None, gen_reason='metrics unavailable',
                             probe_results=[_req(out=1) for _ in range(4)], probe_wall_s=1.0, probe_max_in_flight=4,
                             probe_metrics=None, probe_reason='metrics unavailable')
    assert row['requests'] == 5 and row['completed'] == 4 and row['errors'] == 1
    assert row['output_tokens'] == 400 and row['output_tps'] == 200      # aggregate: tokens / batch wall
    assert row['input_tps'] == 2000                                      # prompt tokens / wall, labelled not prefill
    assert row['decode_tps'] == pytest.approx(396 / (4 * 1.98))          # per-request stream speed (client estimate)
    assert row['decode_source'] == 'client_observed_estimate'
    assert row['ttft_p50_s'] == 0.2 and row['ttft_p95_s'] == 0.4
    assert row['prefill_tps'] is None and row['prefill_unavailable_reason'] == 'metrics unavailable'
    assert row['aggregate_prefill_tps'] == 4000
    assert row['aggregate_prefill_source'] == 'client_wall_usage'
    assert row['observed_max_in_flight'] == 4


def test_summarize_level_prefers_server_metrics_when_trustworthy():
    gen = [_req() for _ in range(2)]
    gm = {'prefill_tps': 1500.0, 'decode_tps': 45.0, 'computed_prompt_tokens': 1800, 'cached_tokens': 200, 'source': 'vllm_batch_metrics', 'raw_metrics_delta': {}}
    pm = {'prefill_tps': 1900.0, 'decode_tps': None, 'computed_prompt_tokens': 1900, 'cached_tokens': 100, 'source': 'vllm_batch_metrics', 'raw_metrics_delta': {}}
    row = cb.summarize_level(2, gen, 1.0, 2, gm, None, [_req(out=1) for _ in range(2)], 0.5, 2, pm, None)
    assert row['prefill_tps'] == 1500.0 and row['prefill_source'] == 'vllm_batch_metrics'
    assert row['server_decode_tps'] == 45.0
    assert row['aggregate_prefill_tps'] == 3800    # 1900 computed tokens / 0.5 s probe wall
    assert row['aggregate_prefill_source'] == 'vllm_batch_metrics'
    assert row['cached_tokens'] == 200


def test_unknown_cache_makes_client_prefill_estimate_explicitly_cache_unknown():
    probe = [_req(out=1, cached=None) for _ in range(2)]
    row = cb.summarize_level(2, [_req()], 1.0, 1, None, 'x', probe, 1.0, 2, None, 'x')
    assert row['aggregate_prefill_source'] == 'client_wall_prompt_tokens_cache_unknown'
