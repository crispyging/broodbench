"""Suite 1.4 UI: parallel-cases launch field and quality signals (efficiency, CI, determinism).
Routed API fixtures only; numbers are synthetic UI data, not measurements."""
import json, shutil, threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

MODELS = [{'id': 'm1', 'provider_id': 'p', 'name': 'Alpha', 'context_limit': 262144, 'context_source': 'engine'}]
PERF = {'decode_tps': 100.0, 'prefill_tps': 2000.0, 'ttft_s': 0.5, 'calls': 10, 'measured_decode_calls': 10, 'measured_prefill_calls': 10, 'sources': {'decode': ['client_observed_estimate'], 'prefill': ['vllm_isolated_metrics']}}


def summary(extra):
    base = {'model_id': 'm1', 'name': 'Alpha', 'quant': '', 'passed': 9, 'failed': 1, 'errors': 0, 'total': 10, 'accuracy': 0.9,
            'by_track': {}, 'by_context': [], 'by_family': [{'family': 'protected-production', 'total': 4, 'passed': 3, 'failed': 1, 'errors': 0, 'accuracy': 0.75, 'ci95': [0.3, 0.95]}],
            'by_family_context': [], 'performance': PERF, 'critical_failures': 0, 'loops': 0}
    base.update(extra); return base


NEW = {'id': 'n1', 'name': 'New', 'status': 'done', 'created_at': 2, 'progress': {'done': 10, 'total': 10}, 'results': [],
       'config': {'suite': 'core', 'suite_version': '1.4', 'model_ids': ['m1'], 'repeats': 2, 'temperature': 0, 'case_concurrency': 4, 'context_sizes': [4096]},
       'summary': [summary({'ci95': [0.6, 0.98], 'tokens_per_pass': 512.5,
                            'agent_efficiency': {'cases': 4, 'tool_calls': 17, 'min_tool_calls': 11, 'excess_calls': 6, 'failed_tool_calls': 5, 'budget_exhausted': 1, 'mean_tool_calls': 4.25, 'ratio': 0.6471},
                            'determinism': {'groups': 5, 'identical': 4, 'differing': 1, 'differing_cases': ['exact-recall-000-ctx4096']}})]}
OLD = {'id': 'o1', 'name': 'Old', 'status': 'done', 'created_at': 1, 'progress': {'done': 10, 'total': 10}, 'results': [],
       'config': {'suite': 'core', 'suite_version': '1.3', 'model_ids': ['m1'], 'context_sizes': [4096]}, 'summary': [summary({})]}


def test_parallel_cases_field_and_quality_signals():
    root = Path(__file__).parents[1]
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    created = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('google-chrome'), headless=True)
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
            def api(route):
                path = route.request.url.split('/api/', 1)[1]
                if path == 'runs' and route.request.method == 'POST':
                    created.append(route.request.post_data_json)
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps({'id': 'x', 'status': 'queued'}))
                if path == 'context/plan':
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps({'mode': 'category_sweep', 'version': '2', 'ceiling': 258048, 'total_cases': 39, 'contexts': [2048], 'cases': [{'context_size': 2048}], 'by_family': [], 'notes': []}))
                if path in ('runs/n1', 'runs/o1'):
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps(NEW if path.endswith('n1') else OLD))
                data = {'health': {'status': 'ok'}, 'providers': [{'id': 'p', 'kind': 'openai'}], 'models': MODELS, 'runs': [NEW, OLD],
                        'tracks': [], 'suites': [{'id': s, 'name': s} for s in ('smoke', 'core', 'extended')], 'catalog': {'suite_version': '1.4', 'families': []}}.get(path, {})
                route.fulfill(status=200, content_type='application/json', body=json.dumps(data))
            page.route('**/api/**', api)
            url = f'http://127.0.0.1:{server.server_port}/static/index.html'
            page.goto(url); page.wait_for_timeout(300)
            page.click('#launch')
            page.locator('#launch-dialog .model-list input[value=m1]').check()
            page.locator('#advanced-settings summary').click()
            page.fill('#case-concurrency', '4')
            page.wait_for_timeout(400)
            assert created == []
            page.get_by_role('button', name='Start run', exact=True).click(); page.wait_for_timeout(300)
            assert len(created) == 1 and created[0]['case_concurrency'] == 4
            page.goto(url); page.wait_for_timeout(300); page.click('#launch')
            assert page.locator('#case-concurrency').input_value() == '4'
            page.click('#launch-close')
            # Evidence shows the separate quality signals for a 1.4 run.
            page.click('[data-detail=n1]')
            sig = page.locator('#detail-dialog .quality-signals'); sig.wait_for()
            t = sig.inner_text()
            for needle in ('17 tool calls', 'minimum 11', '65%', '5 failed', '1 runaway', '4/5', 'exact-recall-000-ctx4096', '60.0–98.0%', '4 parallel', '512.5'):
                assert needle in t, (needle, t)
            assert 'does not change pass/fail' in t
            page.click('#close-detail')
            # Older runs without these fields render without the section and without errors.
            page.click('[data-detail=o1]'); page.locator('#detail-dialog .perf-hero').first.wait_for()
            assert page.locator('#detail-dialog .quality-signals').count() == 0
            page.click('#close-detail')
            # Per-family table includes the interval.
            page.click('[data-detail=n1]'); page.locator('#detail-dialog .breakdown-fold summary').first.click()
            assert '75.0% (30.0–95.0%)' in page.locator('#detail-dialog .breakdown-fold').first.inner_text()
            assert errors == []
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
