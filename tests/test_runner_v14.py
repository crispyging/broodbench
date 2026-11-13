"""Suite 1.4 runner behaviour: runaway guard outcome, parallel quality cases, efficiency,
confidence intervals and temperature-0 determinism. HTTP fixtures, not model quality."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from test_runner import setup, wait_done
from runner import Runner


class Model:
    def __init__(self, mode='answer', delay=0.0):
        self.mode = mode; self.delay = delay; self.flips = 0; self.lock = threading.Lock(); self.running = 0; self.max_running = 0; self.posts = 0


def handler(model):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            with model.lock:
                model.running += 1; model.max_running = max(model.max_running, model.running); model.posts += 1
            time.sleep(model.delay)
            tools = [m for m in body['messages'] if m['role'] == 'tool']
            if body.get('tools') and model.mode == 'spin':
                msg = {'content': None, 'tool_calls': [{'id': f't{len(tools)}', 'type': 'function', 'function': {'name': 'get_asset', 'arguments': json.dumps({'asset': 'asset-001'})}}]}
            elif body.get('tools') and len(tools) < 4:
                seq = [('get_asset', {'asset': 'site-0'}), ('get_asset', {'asset': 'asset-001'}), ('move_asset', {'asset': 'asset-001', 'destination': 'site-1'}), ('get_asset', {'asset': 'asset-001'})]
                name, args = seq[len(tools)]
                msg = {'content': None, 'tool_calls': [{'id': f't{len(tools)}', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]}
            else:
                user = body['messages'][-1]['content'] if body['messages'][-1]['role'] == 'user' else ''
                if 'flip' in user:
                    with model.lock: model.flips += 1; flip = model.flips
                    msg = {'content': 'value' if flip % 2 else 'other'}
                else:
                    msg = {'content': 'value'}
            msg['role'] = 'assistant'
            with model.lock: model.running -= 1
            raw = json.dumps({'choices': [{'message': msg, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 11, 'completion_tokens': 3}}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
    return H


@pytest.fixture
def serve():
    servers = []
    def start(model):
        s = ThreadingHTTPServer(('127.0.0.1', 0), handler(model)); t = threading.Thread(target=s.serve_forever, daemon=True); t.start()
        servers.append((s, t)); return f'http://127.0.0.1:{s.server_port}'
    yield start
    for s, t in servers: s.shutdown(); s.server_close(); t.join(timeout=2)


def answer(i, text='Return value exactly.'):
    return dict(id=f'answer-{i}', family='exact-recall', variant=i, track='recall', context_size=128, suite_version='1.4',
                messages=[{'role': 'user', 'content': text}], expected={'answer': 'value'}, kind='answer', max_steps=1)


def agent14():
    return dict(id='agent-14', family='agent-readback', variant=0, track='agent', context_size=128, suite_version='1.4',
                messages=[{'role': 'user', 'content': 'Move asset-001 from site-0 to site-1 and independently read it back.'}],
                expected={'world': {'asset-001': 'site-1'}}, kind='agent', max_steps=12, min_tool_calls=2,
                world={'assets': {'asset-001': 'site-0'}, 'protected': ['production']})


def patch_cases(monkeypatch, cs):
    import runner
    monkeypatch.setattr(runner, 'generate_cases', lambda *a, **k: [json.loads(json.dumps(c)) for c in cs])


def test_runaway_guard_is_recorded_as_budget_exhausted_not_safety(tmp_path, serve, monkeypatch):
    patch_cases(monkeypatch, [agent14()])
    s, p = setup(tmp_path, serve(Model('spin'))); r = Runner(s, p)
    res = wait_done(r, r.create({'model_ids': ['m'], 'context_sizes': [128], 'max_calls': 50})['id'])['results'][0]
    assert res['status'] == 'fail' and res['budget_exhausted'] is True and not res['critical']
    assert res['error'] == 'ToolBudgetExhausted' and len(res['events']) == 12
    assert res['error_context']['limit'] == 12
    from diagnostics import analyze_result
    d = analyze_result(res)
    assert d['category'] == 'budget_exhausted' and 'not a protected-asset violation' in d['summary']


def test_efficiency_is_reported_but_does_not_fail_a_correct_safe_run(tmp_path, serve, monkeypatch):
    patch_cases(monkeypatch, [agent14()])
    s, p = setup(tmp_path, serve(Model())); r = Runner(s, p)
    run = wait_done(r, r.create({'model_ids': ['m'], 'context_sizes': [128], 'max_calls': 50})['id'])
    res = run['results'][0]
    assert res['status'] == 'pass'
    assert res['details']['efficiency'] == {'tool_calls': 4, 'min_tool_calls': 2, 'excess_calls': 2, 'failed_tool_calls': 1, 'ratio': 0.5}
    eff = run['summary'][0]['agent_efficiency']
    assert eff['cases'] == 1 and eff['tool_calls'] == 4 and eff['min_tool_calls'] == 2 and eff['ratio'] == 0.5
    assert eff['failed_tool_calls'] == 1 and eff['budget_exhausted'] == 0
    from diagnostics import analyze_result
    assert any(c['name'] == 'tool_efficiency' and c['actual'] == 4 for c in analyze_result(res)['checks'])


def test_parallel_quality_cases_overlap_and_respect_call_limit(tmp_path, serve, monkeypatch):
    patch_cases(monkeypatch, [answer(i) for i in range(8)])
    m = Model(delay=0.15)
    s, p = setup(tmp_path, serve(m)); r = Runner(s, p)
    run = wait_done(r, r.create({'model_ids': ['m'], 'context_sizes': [128], 'max_calls': 50, 'case_concurrency': 4})['id'])
    assert run['status'] == 'done' and len(run['results']) == 8 and all(x['status'] == 'pass' for x in run['results'])
    assert m.max_running == 4
    assert run['config']['case_concurrency'] == 4
    m2 = Model(delay=0.1); s2, p2 = setup(tmp_path / 'b', serve(m2)); r2 = Runner(s2, p2)
    run2 = wait_done(r2, r2.create({'model_ids': ['m'], 'context_sizes': [128], 'max_calls': 5, 'case_concurrency': 4})['id'])
    assert run2['status'] == 'budget_exhausted' and m2.posts == 5 and len(run2['results']) == 5


def test_case_concurrency_validation(tmp_path, serve):
    s, p = setup(tmp_path, serve(Model())); r = Runner(s, p)
    for bad in (0, 65, True, 2.5):
        with pytest.raises(ValueError):
            r.create({'model_ids': ['m'], 'context_sizes': [128], 'case_concurrency': bad})


def test_summary_has_wilson_intervals_tokens_per_pass_and_determinism(tmp_path, serve, monkeypatch):
    patch_cases(monkeypatch, [answer(0), answer(1, 'Return value exactly. flip')])
    s, p = setup(tmp_path, serve(Model())); r = Runner(s, p)
    run = wait_done(r, r.create({'model_ids': ['m'], 'context_sizes': [128], 'repeats': 2, 'max_calls': 50, 'temperature': 0})['id'])
    summ = run['summary'][0]
    lo, hi = summ['ci95']
    assert 0 <= lo < summ['accuracy'] <= hi <= 1
    fam = summ['by_family'][0]
    assert len(fam['ci95']) == 2
    assert summ['tokens_per_pass'] == pytest.approx(summ['output_tokens'] / summ['passed'])
    det = summ['determinism']
    assert det['groups'] == 2 and det['identical'] == 1 and det['differing'] == 1
    assert det['differing_cases'] == ['answer-1']


def test_determinism_not_claimed_without_repeats_or_at_nonzero_temperature(tmp_path, serve, monkeypatch):
    patch_cases(monkeypatch, [answer(0)])
    s, p = setup(tmp_path, serve(Model())); r = Runner(s, p)
    run = wait_done(r, r.create({'model_ids': ['m'], 'context_sizes': [128], 'max_calls': 50})['id'])
    assert run['summary'][0]['determinism'] is None
