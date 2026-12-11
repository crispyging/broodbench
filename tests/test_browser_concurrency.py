"""Concurrency test launch + report in a real browser against routed API fixtures (no inference).
Fixture numbers are synthetic UI data, not measurements."""
import json, math, os, shutil, tempfile, threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

MODELS = [{'id': 'm1', 'provider_id': 'p', 'name': 'Alpha', 'context_limit': 262144, 'context_source': 'engine'},
          {'id': 'm2', 'provider_id': 'or', 'name': 'PaidBeta', 'context_limit': 262144, 'context_source': 'engine'}]
PROVIDERS = [{'id': 'p', 'kind': 'openai', 'name': 'local'}, {'id': 'or', 'kind': 'openrouter', 'name': 'OR'}]


def level(c, out, dec, pre, agg, reason=None):
    return {'concurrency': c, 'requests': 8, 'completed': 8, 'errors': 0, 'wall_s': 4.0, 'observed_max_in_flight': c,
            'output_tokens': 1024, 'prompt_tokens': 32000, 'cached_tokens': 0, 'output_tps': out, 'input_tps': 8000.0,
            'decode_tps': dec, 'decode_source': 'client_observed_estimate', 'server_decode_tps': dec and dec * 0.98,
            'prefill_tps': pre, 'prefill_source': 'vllm_batch_metrics' if pre else None,
            'prefill_unavailable_reason': reason, 'ttft_p50_s': 0.3 * c, 'ttft_p95_s': 0.5 * c,
            'latency_p50_s': 2.0, 'latency_p95_s': 3.0, 'aggregate_prefill_tps': agg,
            'aggregate_prefill_source': 'vllm_batch_metrics', 'aggregate_prefill_unavailable_reason': None,
            'probe': {'requests': c, 'completed': c, 'wall_s': 1.0, 'observed_max_in_flight': c}}


CONC_RUN = {'id': 'c1', 'name': 'Alpha | concurrency 1,2,4 | ctx 4096 | out 128 | 20261105T120000Z | c1', 'status': 'done',
            'benchmark_type': 'concurrency', 'created_at': 1793900000,
            'identity': {'models': ['Alpha'], 'suite': 'concurrency', 'benchmark_type': 'concurrency', 'concurrency_levels': [1, 2, 4],
                         'requests_per_level': 8, 'max_tokens': 128, 'context_sizes': [4096], 'created_at': 1793900000, 'short_id': 'c1'},
            'progress': {'done': 31, 'total': 31},
            'config': {'benchmark_type': 'concurrency', 'name': 'x', 'model_ids': ['m1'], 'concurrency_levels': [1, 2, 4],
                       'requests_per_level': 8, 'context_sizes': [4096], 'max_tokens': 128, 'timeout_s': 200, 'seed': 42,
                       'temperature': 0, 'fixed_output_length': True,
                       'concurrency_method': {'probe': 'probe-def', 'generation': 'gen-def', 'prefill_tps': 'pre-def', 'input_tps': 'in-def', 'prompts': 'p-def'}},
            'summary': [{'model_id': 'm1', 'name': 'Alpha', 'quant': '', 'benchmark_type': 'concurrency', 'total': 31, 'completed': 31, 'errors': 0,
                         'peak_output_tps': 410.0, 'peak_output_concurrency': 4, 'performance': {},
                         'concurrency_levels': [level(1, 110.0, 110.0, 2100.0, 2050.0), level(2, 205.0, 102.0, 1900.0, 3500.0),
                                                level(4, 410.0, 98.0, None, 5200.0, 'endpoint not idle at a batch boundary (other traffic)')]}],
            'results': []}


def test_concurrency_launch_report_rerun_and_layout():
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
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps({'id': 'new', 'status': 'queued'}))
                if path == 'runs/c1':
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps(CONC_RUN))
                data = {'health': {'status': 'ok'}, 'providers': PROVIDERS, 'models': MODELS, 'runs': [CONC_RUN],
                        'tracks': [], 'suites': [], 'catalog': {'families': []}}.get(path, {})
                route.fulfill(status=200, content_type='application/json', body=json.dumps(data))
            page.route('**/api/**', api)
            url = f'http://127.0.0.1:{server.server_port}/static/index.html'
            page.goto(url)
            # Ledger labels the load test distinctly.
            assert 'concurrency 1/2/4' in page.locator('[data-run-label]').first.inner_text()
            # Launch: explicit Start only, exact wire payload.
            page.click('#launch-concurrency')
            dlg = page.locator('#concurrency-dialog')
            assert dlg.is_visible()
            assert dlg.locator('input[value=m2]').is_disabled()  # paid providers are not offered
            dlg.locator('input[value=m1]').check()
            dlg.locator('#conc-levels').fill('1,2,4')
            dlg.locator('#conc-requests').fill('8')
            dlg.locator('#conc-context').fill('4096')
            dlg.locator('#conc-max-tokens').fill('128')
            dlg.locator('#conc-timeout').fill('200')
            page.wait_for_timeout(150)
            assert '31 requests' in dlg.locator('#conc-preview').inner_text()
            assert created == []
            dlg.get_by_role('button', name='Start concurrency test', exact=True).click()
            page.wait_for_timeout(300)
            assert created == [{'benchmark_type': 'concurrency', 'name': '', 'model_ids': ['m1'], 'concurrency_levels': [1, 2, 4],
                                'requests_per_level': 8, 'context_sizes': [4096], 'max_tokens': 128, 'timeout_s': 200,
                                'max_calls': 31, 'temperature': 0, 'seed': 42, 'repeats': 1, 'max_cost_usd': 0,
                                'allow_paid': False, 'fixed_output_length': True}]
            # Length presets: fresh dialog defaults, dropdown pick fills the exact
            # value, short waves are flagged, and the dropdown tracks manual input.
            page.evaluate("localStorage.removeItem('broodbench.concurrency.v1')")
            page.click('#launch-concurrency')
            dlg = page.locator('#concurrency-dialog')
            assert dlg.locator('#conc-context').input_value() == '8192'
            assert dlg.locator('#conc-max-tokens').input_value() == '4096'
            assert dlg.locator('#conc-requests').input_value() == '32'
            assert dlg.locator('#conc-context-preset').input_value() == '8192'
            assert dlg.locator('#conc-max-tokens-preset').input_value() == '4096'
            dlg.locator('#conc-max-tokens-preset').select_option('16384')
            assert dlg.locator('#conc-max-tokens').input_value() == '16384'
            dlg.locator('#conc-context-preset').select_option('32768')
            assert dlg.locator('#conc-context').input_value() == '32768'
            dlg.locator('#conc-requests').fill('8')
            dlg.locator('#conc-context').fill('2048')
            dlg.locator('#conc-max-tokens').fill('256')
            page.wait_for_timeout(100)
            assert 'ramp-up dominates' in dlg.locator('#conc-preview').inner_text()
            assert dlg.locator('#conc-context-preset').input_value() == '2048'
            assert dlg.locator('#conc-max-tokens-preset').input_value() == 'custom'
            dlg.locator('#conc-max-tokens').fill('16384')
            assert 'ramp-up dominates' not in dlg.locator('#conc-preview').inner_text()
            assert dlg.locator('#conc-max-tokens-preset').input_value() == '16384'
            dlg.locator('#conc-close').click()
            # Invalid levels are rejected client-side, nothing posted.
            page.evaluate("localStorage.removeItem('broodbench.concurrency.v1')")
            page.click('#launch-concurrency')
            dlg = page.locator('#concurrency-dialog')
            dlg.locator('#conc-levels').fill('1,128')
            dlg.get_by_role('button', name='Start concurrency test', exact=True).click()
            page.wait_for_timeout(150)
            assert len(created) == 1 and dlg.locator('.error-box').is_visible()
            dlg.locator('#conc-close').click()
            # Evidence opens the concurrency report, not quality scores.
            page.click('[data-detail=c1]')
            rep = page.locator('#detail-dialog .concurrency-report')
            rep.wait_for()
            text = rep.inner_text()
            assert 'PASS / FAIL' not in text and 'VERIFIED OUTCOMES' not in text
            assert 'peak output' in text.lower() and '410.0' in text
            assert 'endpoint not idle' in text
            table = rep.locator('table.concurrency-table')
            heads = table.locator('thead th'); cells = table.locator('tbody tr').first.locator('td')
            assert heads.count() == cells.count() >= 9
            for i in range(heads.count()):
                hx = heads.nth(i).bounding_box()['x']; cx = cells.nth(i).bounding_box()['x']
                assert abs(hx - cx) < 2
            assert table.locator('tbody tr').count() == 3
            assert 'unavailable' in table.locator('tbody tr').nth(2).inner_text().lower()
            svgs = rep.locator('svg.conc-chart')
            assert svgs.count() == 3
            pts = rep.locator('svg.conc-chart circle').evaluate_all('cs=>cs.map(c=>[+c.getAttribute("cx"),+c.getAttribute("cy")])')
            assert pts and all(math.isfinite(x) and math.isfinite(y) for x, y in pts)
            # 3 generation-agg + 3 decode, 3 agg prefill + 2 per-request prefill (one unavailable), 3 + 3 ttft
            assert len(pts) == 17
            page.click('#close-detail')
            # Run again pre-fills the concurrency dialog and does not start.
            page.click('[data-rerun=c1]')
            dlg = page.locator('#concurrency-dialog')
            assert dlg.locator('#conc-levels').input_value() == '1,2,4'
            assert dlg.locator('#conc-max-tokens').input_value() == '128'
            assert len(created) == 1
            dlg.locator('#conc-close').click()
            # Compare renders the report too.
            page.click('[data-view=compare]'); page.select_option('.page-head select', 'c1')
            page.locator('#main .concurrency-report').wait_for()
            # Mobile layout: no page-level horizontal overflow.
            page.set_viewport_size({'width': 390, 'height': 844})
            page.wait_for_timeout(200)
            assert page.evaluate('document.documentElement.scrollWidth') <= 392
            page.screenshot(path=os.path.join(tempfile.gettempdir(), 'broodbench-concurrency-390.png'), full_page=True)
            page.set_viewport_size({'width': 1280, 'height': 900})
            page.screenshot(path=os.path.join(tempfile.gettempdir(), 'broodbench-concurrency-desktop.png'), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
