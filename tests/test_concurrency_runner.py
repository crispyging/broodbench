"""Real local HTTP fixture for the concurrency sweep: verifies in-flight overlap, waves,
metrics attribution and persistence. Fixture numbers are synthetic, not model performance."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from test_runner import setup
from runner import Runner


class Engine:
    """Minimal vLLM-like streaming server with consistent /metrics counters."""
    def __init__(self, delay=0.08, tokens_per_chunk=4):
        self.lock = threading.Lock(); self.delay = delay; self.tpc = tokens_per_chunk
        self.running = 0; self.max_running = 0; self.posts = []; self.foreign = False
        self.c = dict(success=0, prompt=0, gen=0, pre_s=0.0, dec_s=0.0, computed=0)

    def metrics(self):
        with self.lock:
            c = dict(self.c); running = self.running
        vals = {'request_success_total': c['success'], 'num_requests_running': running, 'num_requests_waiting': 0,
                'request_prompt_tokens_sum': c['prompt'], 'request_generation_tokens_sum': c['gen'],
                'request_prefill_time_seconds_sum': c['pre_s'], 'request_decode_time_seconds_sum': c['dec_s'],
                'request_prefill_kv_computed_tokens_sum': c['computed']}
        for n in ('request_prompt_tokens', 'request_generation_tokens', 'request_prefill_time_seconds',
                  'request_decode_time_seconds', 'request_prefill_kv_computed_tokens'):
            vals[n + '_count'] = c['success']
        return 'process_start_time_seconds 7\n' + '\n'.join(
            'vllm:%s{engine="0",model_name="fixture"} %r' % (k, v) for k, v in vals.items())


def make_handler(engine):
    class H(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *a): pass
        def do_GET(self):
            body = engine.metrics().encode()
            self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            prompt = len(payload['messages'][0]['content']) // 4; out = payload['max_tokens']
            with engine.lock:
                engine.posts.append(payload); engine.running += 1; engine.max_running = max(engine.max_running, engine.running)
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.send_header('Connection', 'close'); self.end_headers()
            time.sleep(engine.delay)  # "prefill"
            remaining = out
            while remaining > 0:
                n = min(engine.tpc, remaining); remaining -= n
                chunk = {'choices': [{'delta': {'content': 'x' * n}, 'finish_reason': None if remaining else 'length'}]}
                self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode()); self.wfile.flush()
                if remaining: time.sleep(0.01)
            usage = {'choices': [], 'usage': {'prompt_tokens': prompt, 'completion_tokens': out, 'prompt_tokens_details': {'cached_tokens': 0}}}
            with engine.lock:
                engine.running -= 1
                c = engine.c; c['success'] += 1; c['prompt'] += prompt; c['gen'] += out; c['computed'] += prompt
                c['pre_s'] += 0.05; c['dec_s'] += 0.02 * max(out - 1, 0)
            self.wfile.write(('data: ' + json.dumps(usage) + '\n\ndata: [DONE]\n\n').encode()); self.wfile.flush()
    return H


@pytest.fixture
def engine():
    e = Engine(); server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(e))
    t = threading.Thread(target=server.serve_forever, daemon=True); t.start()
    e.url = f'http://127.0.0.1:{server.server_port}'
    yield e
    server.shutdown(); server.server_close(); t.join(timeout=2)


def wait(r, rid, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        x = r.get(rid)
        if x['status'] not in ('queued', 'running'): return x
        time.sleep(0.05)
    raise AssertionError('run did not finish')


CFG = dict(benchmark_type='concurrency', model_ids=['m'], concurrency_levels=[1, 2, 4], requests_per_level=4,
           context_sizes=[512], max_tokens=12, timeout_s=30, max_calls=100)


def test_sweep_runs_probe_and_generation_waves_at_each_level_with_real_overlap(tmp_path, engine):
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    run = r.create(dict(CFG))
    assert run['progress']['total'] == (1 + 4) + (2 + 4) + (4 + 4)
    done = wait(r, run['id'])
    assert done['status'] == 'done'
    assert engine.max_running == 4
    rows = done['summary'][0]['concurrency_levels']
    assert [x['concurrency'] for x in rows] == [1, 2, 4]
    assert [x['observed_max_in_flight'] for x in rows] == [1, 2, 4]
    assert [x['probe']['observed_max_in_flight'] for x in rows] == [1, 2, 4]
    for row in rows:
        assert row['requests'] == 4 and row['completed'] == 4 and row['errors'] == 0
        assert row['output_tokens'] == 48 and row['output_tps'] > 0
        # fixture counters: computed prefill tokens / 0.05 s per request; (12-1) tokens / 0.22 s decode per request
        prompt_each = row['prompt_tokens'] // 4
        assert row['prefill_tps'] == pytest.approx(prompt_each / 0.05)
        assert row['prefill_source'] == 'vllm_batch_metrics'
        assert row['server_decode_tps'] == pytest.approx(11 / 0.22)
        assert row['aggregate_prefill_source'] == 'vllm_batch_metrics' and row['aggregate_prefill_tps'] > 0
        assert row['cached_tokens'] == 0
        assert row['decode_source'] == 'client_observed_estimate' and row['decode_tps'] > 0
        assert row['ttft_p50_s'] is not None and row['ttft_p95_s'] >= row['ttft_p50_s']
    # wave shapes: probe asks for one token, generation forces fixed output length
    probes = [p for p in engine.posts if p['max_tokens'] == 1]
    gens = [p for p in engine.posts if p['max_tokens'] == 12]
    assert len(probes) == 7 and len(gens) == 12
    assert all(p.get('ignore_eos') is True for p in gens) and all(p['stream'] for p in engine.posts)
    heads = [p['messages'][0]['content'][:80] for p in engine.posts]
    assert len(set(heads)) == len(heads)
    # per-request evidence persisted without full prompts
    res = done['results']
    assert len(res) == 19 and {x['phase'] for x in res} == {'probe', 'generation'}
    assert all(x['status'] == 'completed' and x['benchmark_type'] == 'concurrency' for x in res)
    assert all('prompt' not in x and x['prompt_chars'] > 0 and len(x['calls']) == 1 for x in res)
    assert done['identity']['benchmark_type'] == 'concurrency'


def test_foreign_traffic_makes_server_phase_rates_unavailable(tmp_path, engine):
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    real = r._call  # patch this instance only; other test runners' threads must not share it
    async def noisy(*a, **k):
        out = await real(*a, **k)
        with engine.lock: engine.c['success'] += 1  # another client finished a request mid-batch
        return out
    r._call = noisy
    done = wait(r, r.create(dict(CFG, concurrency_levels=[2], requests_per_level=2))['id'])
    row = done['summary'][0]['concurrency_levels'][0]
    assert row['prefill_tps'] is None and 'count mismatch' in row['prefill_unavailable_reason']
    assert row['output_tps'] > 0  # client wall throughput is still recorded


def test_request_errors_are_recorded_and_level_continues(tmp_path, engine):
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    real = r._call
    count = {'n': 0}
    async def flaky(*a, **k):
        count['n'] += 1
        if count['n'] == 4: raise ValueError('fixture failure')
        return await real(*a, **k)
    r._call = flaky
    done = wait(r, r.create(dict(CFG, concurrency_levels=[2], requests_per_level=4))['id'])
    row = done['summary'][0]['concurrency_levels'][0]
    assert done['status'] == 'done' and row['errors'] == 1 and row['completed'] == 3
    assert row['prefill_tps'] is None  # server count != completed requests -> refused
    err = [x for x in done['results'] if x['status'] == 'error']
    assert len(err) == 1 and err[0]['error'] == 'ValueError' and err[0]['error_detail'] == 'fixture failure'


def test_stop_cancels_sweep_and_keeps_partial_evidence(tmp_path, engine):
    engine.delay = 0.3
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    rid = r.create(dict(CFG, concurrency_levels=[1, 2], requests_per_level=6))['id']
    end = time.time() + 10
    while time.time() < end and not r.get(rid)['results']: time.sleep(0.05)
    assert r.stop(rid)
    done = wait(r, rid)
    assert done['status'] == 'cancelled'
    assert any(x['status'] == 'completed' for x in done['results'])
    assert len(done['results']) < (1 + 6) + (2 + 6)


@pytest.mark.parametrize('change,msg', [
    ({'context_sizes': [512, 1024]}, 'one context'),
    ({'repeats': 2}, 'repeats'),
    ({'max_calls': 5}, 'max_calls'),
    ({'context_sizes': [40000]}, 'limit'),
    ({'suite': 'core'}, 'Unknown'),
    ({'allow_paid': True}, 'paid'),
])
def test_concurrency_validation(tmp_path, engine, change, msg):
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    with pytest.raises(ValueError) as e:
        r.create(dict(CFG, **change))
    assert msg.lower() in str(e.value).lower()
    assert engine.posts == []


def test_openrouter_is_refused_for_load_tests(tmp_path):
    from storage import Storage
    from providers import ProviderService
    s = Storage(str(tmp_path / 'db.sqlite')); p = ProviderService(s, secret='fixture-test-encryption-key')
    prov = p.create({'name': 'OR', 'kind': 'openrouter', 'base_url': 'https://openrouter.ai/api/v1', 'api_key': 'fixture'})
    with s.connect() as c: c.execute('insert into models values(?,?,?,?,?,?,?,?)', ('m', prov['id'], 'F', 'f', '', '', 32768, ''))
    with pytest.raises(ValueError) as e:
        Runner(s, p).create(dict(CFG))
    assert 'private' in str(e.value).lower()


def test_quality_runs_are_unchanged_by_concurrency_fields(tmp_path, engine):
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    with pytest.raises(ValueError):
        r.create({'model_ids': ['m'], 'concurrency_levels': [1]})  # only valid with benchmark_type
