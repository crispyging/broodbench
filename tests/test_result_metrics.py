"""Per-test-timing plumbing: every recorded attempt carries TTFT and tok/s at the top level
so results lists, evidence and CSV do not depend on nested performance objects."""
import csv
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from test_runner import setup, wait_done
from runner import Runner


class Engine:
    """Streams a fixed number of tokens with a first-token delay; reports usage like vLLM."""
    def __init__(self, delay=0.05, tokens=5, ttft=0.2):
        self.delay = delay; self.tokens = tokens; self.ttft = ttft

    def handler(self):
        engine = self
        class H(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *a): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.send_header('Connection', 'close'); self.end_headers()
                time.sleep(engine.ttft)
                for i in range(engine.tokens):
                    chunk = {'choices': [{'delta': {'content': 'v'}, 'finish_reason': None if i < engine.tokens - 1 else 'stop'}]}
                    self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode()); self.wfile.flush()
                    time.sleep(engine.delay)
                usage = {'choices': [], 'usage': {'prompt_tokens': 20, 'completion_tokens': engine.tokens}}
                self.wfile.write(('data: ' + json.dumps(usage) + '\n\ndata: [DONE]\n\n').encode()); self.wfile.flush()
        return H


@pytest.fixture
def engine():
    e = Engine(); server = ThreadingHTTPServer(('127.0.0.1', 0), e.handler())
    t = threading.Thread(target=server.serve_forever, daemon=True); t.start()
    yield e, f'http://127.0.0.1:{server.server_port}'
    server.shutdown(); server.server_close(); t.join(timeout=2)


def answer(i):
    return dict(id=f'a{i}', family='exact-recall', variant=i, track='recall', context_size=128, suite_version='1.4',
                messages=[{'role': 'user', 'content': 'Return value exactly.'}], expected={'answer': 'v'}, kind='answer', max_steps=1)


def test_every_result_has_top_level_ttft_and_throughputs(engine, tmp_path, monkeypatch):
    _, url = engine
    import runner
    monkeypatch.setattr(runner, 'generate_cases', lambda *a, **k: [answer(i) for i in range(3)])
    s, p = setup(tmp_path, url); r = Runner(s, p)
    run = wait_done(r, r.create({'model_ids': ['m'], 'context_sizes': [128], 'max_calls': 20})['id'])
    assert len(run['results']) == 3
    for x in run['results']:
        # 5 chunks over ~4 intervals of 50 ms; TTFT = the fixed 200 ms first-token delay
        assert x['ttft_s'] == pytest.approx(0.2, abs=0.08)
        assert x['ttft_p50_s'] == pytest.approx(x['ttft_s'])
        assert x['ttft_count'] == 1
        assert x['decode_tps'] == pytest.approx(4 / (4 * 0.05), rel=0.25)   # (tokens-1)/decode span
        assert x['output_tps'] == pytest.approx(5 / x['latency_s'])
        assert x['prefill_tps'] is None          # no server timings from this endpoint
        assert x['timing_sources'] == ['client_observed_estimate']
        # the nested aggregate still exists for older clients
        assert x['performance']['ttft_s'] == x['ttft_s']


def test_results_csv_has_ttft_and_throughput_columns(engine, tmp_path, monkeypatch):
    _, url = engine
    import runner
    monkeypatch.setattr(runner, 'generate_cases', lambda *a, **k: [answer(0)])
    s0, p0 = setup(tmp_path / 'src', url); r0 = Runner(s0, p0)
    real = wait_done(r0, r0.create({'model_ids': ['m'], 'context_sizes': [128], 'max_calls': 20})['id'])['results'][0]
    assert real['ttft_s'] is not None and real['decode_tps'] is not None
    monkeypatch.setenv('BROODBENCH_DATA', str(tmp_path / 'api'))
    monkeypatch.setenv('BROODBENCH_ADMIN_TOKEN', 'fixture-metrics')
    import importlib, app
    app = importlib.reload(app)
    monkeypatch.setattr(app.runner, '_work', lambda: None)
    provider = app.providers.create({'name': 'F', 'kind': 'openai', 'base_url': url})
    with app.store.connect() as c:
        c.execute('insert into models values(?,?,?,?,?,?,?,?)', ('m', provider['id'], 'F', 'f', '', '', 32768, ''))
        c.execute("insert into runs(id,name,status,created_at,config,progress_total) values(?,?,?,?,?,?)",
                  ('run1', 'x', 'done', time.time(), json.dumps({'models': [{'id': 'm', 'name': 'F', 'quant': ''}], 'model_ids': ['m'], 'suite_version': '1.4', 'context_sizes': [128], 'suite': 'smoke'}), 1))
        c.execute('insert into results values(?,?,?,?,?)', (real['id'], 'run1', 'm', real['case_id'], json.dumps(real)))
    from fastapi.testclient import TestClient
    client = TestClient(app.app, headers={'Authorization': 'Bearer fixture-metrics'})
    text = client.get('/api/runs/run1/export?format=csv').text
    row = next(csv.DictReader(io.StringIO(text)))
    assert float(row['ttft_s']) == pytest.approx(real['ttft_s'])
    assert float(row['decode_tps']) == pytest.approx(real['decode_tps'])
    assert float(row['output_tps']) == pytest.approx(real['output_tps'])
    assert row['prefill_tps'] == ''          # unknown stays empty in CSV, not zero
    assert row['timing_sources'] == "['client_observed_estimate']"
