"""Real API contract for the concurrency launch payload and exports (no inference)."""
import csv
import io
import json
from test_launch_payload_api import _client


def concurrency_payload(**extra):
    # Exactly the keys static/app.js sends from the Concurrency test dialog.
    return {'benchmark_type': 'concurrency', 'name': '', 'model_ids': ['m1'], 'concurrency_levels': [1, 2, 4, 8],
            'requests_per_level': 16, 'context_sizes': [2048], 'max_tokens': 256, 'timeout_s': 300,
            'max_calls': 400, 'temperature': 0, 'seed': 42, 'repeats': 1, 'max_cost_usd': 0,
            'allow_paid': False, 'fixed_output_length': True, **extra}


def test_concurrency_form_payload_is_accepted(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.post('/api/runs', json=concurrency_payload())
    assert r.status_code == 200, r.text
    run = r.json()
    assert run['benchmark_type'] == 'concurrency' and run['status'] == 'queued'
    assert run['progress']['total'] == (1 + 2 + 4 + 8) + 4 * 16
    assert 'concurrency 1,2,4,8' in run['name'] and run['identity']['concurrency_levels'] == [1, 2, 4, 8]
    assert run['summary'][0]['concurrency_levels'] == []


def test_concurrency_payload_errors_are_400(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    assert client.post('/api/runs', json=concurrency_payload(concurrency_levels=[128])).status_code == 400
    assert client.post('/api/runs', json=concurrency_payload(suite='core')).status_code == 400


def test_concurrency_csv_export_is_per_level_table_and_get_skips_quality_diagnosis(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    run = client.post('/api/runs', json=concurrency_payload(concurrency_levels=[1], requests_per_level=1)).json()
    import app
    row = {'concurrency': 1, 'requests': 1, 'completed': 1, 'errors': 0, 'output_tps': 10.0, 'prefill_tps': None,
           'prefill_unavailable_reason': 'fixture', 'probe': {'wall_s': 1.0}, 'raw_metrics_delta': None}
    with app.store.connect() as c:
        cfg = json.loads(c.execute('select config from runs where id=?', (run['id'],)).fetchone()['config'])
        cfg['concurrency_results'] = {'m1': [row]}
        c.execute('update runs set config=? where id=?', (json.dumps(cfg), run['id']))
        rec = {'id': 'r1', 'model_id': 'm1', 'benchmark_type': 'concurrency', 'phase': 'generation', 'status': 'completed', 'calls': []}
        c.execute('insert into results values(?,?,?,?,?)', ('r1', run['id'], 'm1', 'conc-gen-c1-r0000', json.dumps(rec)))
    got = client.get(f"/api/runs/{run['id']}").json()
    assert 'diagnosis' not in got['results'][0]
    out = client.get(f"/api/runs/{run['id']}/export?format=csv")
    assert out.status_code == 200
    rows = list(csv.DictReader(io.StringIO(out.text)))
    assert len(rows) == 1 and rows[0]['concurrency'] == '1' and rows[0]['model'] == 'Fixture'
    assert rows[0]['output_tps'] == '10.0' and rows[0]['probe_wall_s'] == '1.0'
    assert rows[0]['prefill_tps'] == ''
