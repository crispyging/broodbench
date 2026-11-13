"""PR smoke launch + multi-context report in a real browser against routed API fixtures.
Fixture numbers are synthetic UI data, not measurements.
"""
import json, math, os, shutil, tempfile, threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

MODELS = [{'id': 'm1', 'provider_id': 'p', 'name': 'Alpha', 'context_limit': 262144, 'context_source': 'engine'},
          {'id': 'm2', 'provider_id': 'or', 'name': 'PaidBeta', 'context_limit': 262144, 'context_source': 'engine'}]
PROVIDERS = [{'id': 'p', 'kind': 'openai', 'name': 'local'}, {'id': 'or', 'kind': 'openrouter', 'name': 'OR'}]

SHORT = (2048, 4096, 8192, 16384)
LONG = (32768, 65536, 131072)
PLAN = [{'regime': 'short', 'context_size': c, 'concurrency': n} for c in SHORT for n in (1, 8)] + \
       [{'regime': 'long', 'context_size': c, 'concurrency': n} for c in LONG for n in (1, 4)]


def level(ctx, c, out, dec, pre, agg, reason=None):
    return {'concurrency': c, 'context_size': ctx, 'regime': 'short' if ctx <= 16384 else 'long',
            'requests': 8, 'completed': 8, 'errors': 0, 'wall_s': 4.0, 'observed_max_in_flight': c,
            'output_tokens': 2048, 'prompt_tokens': ctx * 8, 'cached_tokens': 0, 'output_tps': out,
            'input_tps': 8000.0, 'decode_tps': dec, 'decode_source': 'client_observed_estimate',
            'server_decode_tps': dec and dec * 0.98, 'prefill_tps': pre,
            'prefill_source': 'vllm_batch_metrics' if pre else None, 'prefill_unavailable_reason': reason,
            'ttft_p50_s': 0.3 * c, 'ttft_p95_s': 0.5 * c, 'latency_p50_s': 2.0, 'latency_p95_s': 3.0,
            'aggregate_prefill_tps': agg, 'aggregate_prefill_source': 'vllm_batch_metrics',
            'aggregate_prefill_unavailable_reason': None,
            'probe': {'requests': c, 'completed': c, 'wall_s': 1.0, 'observed_max_in_flight': c}}


PR_RUN = {'id': 'p1', 'name': 'Alpha | PR smoke c1,8 up to 16K / c1,4 up to 128K | out 128 | 20261110T120000Z | p1',
          'status': 'done', 'benchmark_type': 'pr_smoke', 'created_at': 1794000000,
          'identity': {'models': ['Alpha'], 'suite': 'pr_smoke', 'benchmark_type': 'pr_smoke',
                       'concurrency_levels': [1, 4, 8], 'requests_per_level': 8, 'max_tokens': 128,
                       'context_sizes': list(SHORT) + list(LONG), 'created_at': 1794000000, 'short_id': 'p1'},
          'progress': {'done': 46, 'total': 46},
          'config': {'benchmark_type': 'pr_smoke', 'name': 'x', 'model_ids': ['m1'], 'requests_per_level': 8,
                     'max_tokens': 128, 'timeout_s': 200, 'context_cap': None, 'seed': 42, 'temperature': 0,
                     'fixed_output_length': True, 'pr_smoke_label': 'c1,8 up to 16K / c1,4 up to 128K',
                     'concurrency_method': {'matrix': 'matrix-def', 'probe': 'probe-def', 'generation': 'gen-def',
                                            'prefill_tps': 'pre-def', 'timeout': 'timeout-def', 'prompts': 'p-def'}},
          'summary': [{'model_id': 'm1', 'name': 'Alpha', 'quant': '', 'benchmark_type': 'pr_smoke', 'total': 46,
                       'completed': 46, 'errors': 0, 'peak_output_tps': 410.0, 'peak_output_concurrency': 8,
                       'performance': {}, 'context_sizes': [2048, 131072],
                       'concurrency_levels': [level(2048, 1, 110.0, 110.0, 2100.0, 2050.0),
                                              level(2048, 8, 410.0, 62.0, None, 5200.0, 'endpoint not idle at a batch boundary (other traffic)'),
                                              level(131072, 1, 9.5, 9.5, 320.0, 315.0),
                                              level(131072, 4, 34.0, 8.4, None, 700.0)]}],
          'results': []}


def test_pr_smoke_launch_report_rerun_and_layout():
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
                raw = route.request.url.split('/api/', 1)[1]
                path, _, query = raw.partition('?')
                if path == 'runs' and route.request.method == 'POST':
                    created.append(route.request.post_data_json)
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps({'id': 'new', 'status': 'queued'}))
                if path == 'runs/p1':
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps(PR_RUN))
                if path == 'pr-smoke/plan':
                    cap = None
                    for part in query.split('&'):
                        if part.startswith('context_cap='):
                            cap = int(part.split('=', 1)[1])
                    rows = [{**r, 'context_size': min(r['context_size'], cap)} if cap else dict(r) for r in PLAN]
                    body = {'plan': rows, 'label': 'c1,8 up to 16K / c1,4 up to 128K', 'levels': [1, 4, 8],
                            'contexts': sorted({r['context_size'] for r in rows}), 'max_level': 8,
                            'default_requests_per_level': 16}
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps(body))
                data = {'health': {'status': 'ok'}, 'providers': PROVIDERS, 'models': MODELS, 'runs': [PR_RUN],
                        'tracks': [], 'suites': [], 'catalog': {'families': []}}.get(path, {})
                route.fulfill(status=200, content_type='application/json', body=json.dumps(data))
            page.route('**/api/**', api)
            page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html')
            assert 'PR smoke c1,8 up to 16K' in page.locator('[data-run-label]').first.inner_text()
            # Launch dialog: fixed matrix preview, explicit Start only, exact wire payload.
            page.click('#launch-pr-smoke')
            dlg = page.locator('#pr-smoke-dialog')
            assert dlg.is_visible()
            assert dlg.locator('input[value=m2]').is_disabled()
            page.wait_for_timeout(200)
            preview = dlg.locator('#pr-plan').inner_text()
            assert '14 (context, concurrency) pairs' in preview and '275 requests per model' in preview
            assert '2K' in preview and '128K' in preview
            dlg.locator('input[value=m1]').check()
            dlg.locator('#pr-timeout').fill('200')
            dlg.locator('#pr-max-tokens').fill('128')
            page.wait_for_timeout(150)
            assert created == []
            dlg.get_by_role('button', name='Start PR smoke test', exact=True).click()
            page.wait_for_timeout(300)
            assert created == [{'benchmark_type': 'pr_smoke', 'name': '', 'model_ids': ['m1'], 'requests_per_level': 16,
                                'max_tokens': 128, 'timeout_s': 200, 'context_cap': None, 'max_calls': 275,
                                'temperature': 0, 'seed': 42, 'repeats': 1, 'max_cost_usd': 0, 'allow_paid': False,
                                'fixed_output_length': True}]
            # Too few requests per level is rejected client-side; nothing is posted.
            page.click('#launch-pr-smoke')
            dlg = page.locator('#pr-smoke-dialog')
            dlg.locator('#pr-requests').fill('7')
            dlg.get_by_role('button', name='Start PR smoke test', exact=True).click()
            page.wait_for_timeout(200)
            assert len(created) == 1 and dlg.locator('.error-box').first.is_visible()
            dlg.locator('#pr-close').click()
            # Evidence renders the multi-context load report, not quality scores.
            page.click('[data-detail=p1]')
            rep = page.locator('#detail-dialog .concurrency-report')
            rep.wait_for()
            text = rep.inner_text()
            assert 'PASS / FAIL' not in text and 'VERIFIED OUTCOMES' not in text
            assert 'peak output' in text.lower() and '410.0' in text
            table = rep.locator('table.concurrency-table')
            heads = table.locator('thead th'); cells = table.locator('tbody tr').first.locator('td')
            assert heads.count() == cells.count() == 10
            assert heads.nth(0).inner_text().strip().upper() == 'CONTEXT'
            for i in range(heads.count()):
                hx = heads.nth(i).bounding_box()['x']; cx = cells.nth(i).bounding_box()['x']
                assert abs(hx - cx) < 2
            assert table.locator('tbody tr').count() == 4
            body = table.inner_text()
            assert '2K' in body and '128K' in body
            svgs = rep.locator('svg.conc-chart')
            assert svgs.count() == 3
            pts = rep.locator('svg.conc-chart circle').evaluate_all('cs=>cs.map(c=>[+c.getAttribute("cx"),+c.getAttribute("cy")])')
            assert pts and all(math.isfinite(x) and math.isfinite(y) for x, y in pts)
            labels = rep.locator('svg.conc-chart text').evaluate_all('ts=>ts.map(t=>t.textContent)')
            assert '2K' in labels and '128K' in labels
            page.click('#close-detail')
            # Run again pre-fills the PR smoke dialog and does not start.
            page.click('[data-rerun=p1]')
            dlg = page.locator('#pr-smoke-dialog')
            assert dlg.locator('#pr-requests').input_value() == '8'
            assert dlg.locator('#pr-max-tokens').input_value() == '128'
            assert len(created) == 1
            dlg.locator('#pr-close').click()
            # Compare renders the report too.
            page.click('[data-view=compare]'); page.select_option('.page-head select', 'p1')
            page.locator('#main .concurrency-report').wait_for()
            # Mobile layout: no page-level horizontal overflow.
            page.set_viewport_size({'width': 390, 'height': 844})
            page.wait_for_timeout(200)
            assert page.evaluate('document.documentElement.scrollWidth') <= 392
            page.screenshot(path=os.path.join(tempfile.gettempdir(), 'broodbench-pr-smoke-390.png'), full_page=True)
            page.set_viewport_size({'width': 1280, 'height': 900})
            page.screenshot(path=os.path.join(tempfile.gettempdir(), 'broodbench-pr-smoke-desktop.png'), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
