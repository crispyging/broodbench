"""Real API contract for the PR smoke launcher, plan preview and exports (no inference)."""
import csv
import io
import json
from test_launch_payload_api import _client


def pr_payload(**extra):
    # Exactly the keys static/app.js sends from the PR smoke dialog.
    return {'benchmark_type': 'pr_smoke', 'name': '', 'model_ids': ['m1'], 'requests_per_level': 16,
            'max_tokens': 256, 'timeout_s': 300, 'context_cap': None, 'max_calls': 275,
            'temperature': 0, 'seed': 42, 'repeats': 1, 'max_cost_usd': 0, 'allow_paid': False,
            'fixed_output_length': True, **extra}


def test_pr_smoke_form_payload_is_accepted(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.post('/api/runs', json=pr_payload())
    assert r.status_code == 200, r.text
    run = r.json()
    assert run['benchmark_type'] == 'pr_smoke' and run['status'] == 'queued'
    assert run['progress']['total'] == 275
    assert 'PR smoke' in run['name'] and 'c1,8 up to 16K' in run['name']
    assert run['identity']['context_sizes'] == [2048, 4096, 8192, 16384, 32768, 65536, 131072]
    assert run['identity']['concurrency_levels'] == [1, 4, 8]
    assert run['summary'][0]['concurrency_levels'] == []
    plan = run['config']['pr_smoke_plan']
    assert [(p['context_size'], p['concurrency']) for p in plan][:2] == [(2048, 1), (2048, 8)]


def test_pr_smoke_plan_preview_matches_the_server_matrix(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    plan = client.get('/api/pr-smoke/plan').json()
    assert len(plan['plan']) == 14 and plan['label'] == 'c1,8 up to 16K / c1,4 up to 128K'
    assert plan['levels'] == [1, 4, 8] and max(plan['contexts']) == 131072
    capped = client.get('/api/pr-smoke/plan?context_cap=32768').json()
    assert max(capped['contexts']) == 32768 and len(capped['plan']) == 14
    assert client.get('/api/pr-smoke/plan?context_cap=32').status_code == 400


def test_pr_smoke_payload_errors_are_400(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    assert client.post('/api/runs', json=pr_payload(concurrency_levels=[1])).status_code == 400
    assert client.post('/api/runs', json=pr_payload(requests_per_level=7)).status_code == 400
    assert client.post('/api/runs', json=pr_payload(max_calls=100)).status_code == 400
    assert client.post('/api/runs', json=pr_payload(suite='core')).status_code == 400
    assert client.post('/api/runs', json=pr_payload(allow_paid=True)).status_code == 400


def test_pr_smoke_csv_export_is_per_level_table_and_get_skips_quality_diagnosis(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    run = client.post('/api/runs', json=pr_payload(requests_per_level=8, max_calls=163)).json()
    import app
    row = {'concurrency': 8, 'context_size': 131072, 'regime': 'long', 'requests': 8, 'completed': 8,
           'errors': 0, 'output_tps': 10.0, 'prefill_tps': None, 'prefill_unavailable_reason': 'fixture',
           'probe': {'wall_s': 1.0}, 'raw_metrics_delta': None}
    with app.store.connect() as c:
        cfg = json.loads(c.execute('select config from runs where id=?', (run['id'],)).fetchone()['config'])
        cfg['concurrency_results'] = {'m1': [row]}
        c.execute('update runs set config=? where id=?', (json.dumps(cfg), run['id']))
        rec = {'id': 'r1', 'model_id': 'm1', 'benchmark_type': 'pr_smoke', 'phase': 'generation', 'status': 'completed', 'calls': []}
        c.execute('insert into results values(?,?,?,?,?)', ('r1', run['id'], 'm1', 'pr-gen-ctx131072-c8-r0000', json.dumps(rec)))
    got = client.get(f"/api/runs/{run['id']}").json()
    assert 'diagnosis' not in got['results'][0]
    out = client.get(f"/api/runs/{run['id']}/export?format=csv")
    assert out.status_code == 200
    assert 'run-' + run['id'] + '-pr_smoke.csv' in out.headers['content-disposition']
    rows = list(csv.DictReader(io.StringIO(out.text)))
    assert len(rows) == 1
    assert rows[0]['concurrency'] == '8' and rows[0]['context_size'] == '131072' and rows[0]['regime'] == 'long'
    assert rows[0]['model'] == 'Fixture' and rows[0]['output_tps'] == '10.0' and rows[0]['prefill_tps'] == ''
