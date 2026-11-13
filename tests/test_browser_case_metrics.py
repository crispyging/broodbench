"""Results list and evidence show TTFT and tok/s for every test attempt, including legacy rows
whose only timing is the nested performance object, and 'unknown' when nothing was measured."""
import json, shutil, threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

RUN = {'id': 'run1', 'name': 'Metrics fixture', 'status': 'done', 'created_at': 1, 'progress': {'done': 3, 'total': 3},
       'config': {'suite': 'core', 'suite_version': '1.4', 'model_ids': ['m1'], 'context_sizes': [4096]}, 'summary': [],
       'results': [
           {'id': 'r1', 'case_id': 'exact-recall-000-ctx4096', 'family': 'exact-recall', 'track': 'recall', 'context_size': 4096,
            'status': 'pass', 'latency_s': 1.5, 'ttft_s': 0.25, 'ttft_p50_s': 0.25, 'ttft_p95_s': 0.31, 'ttft_count': 1,
            'decode_tps': 92.5, 'prefill_tps': 1850.0, 'output_tps': 40.0, 'timing_sources': ['client_observed_estimate'],
            'calls': [{'latency_s': 1.5, 'ttft_s': 0.25, 'decode_tps': 92.5, 'prefill_tps': 1850.0, 'timing_source': 'client_observed_estimate', 'finish_reason': 'stop'}]},
           # legacy attempt: timing only inside the nested aggregate
           {'id': 'r2', 'case_id': 'multi-hop-001-ctx4096', 'family': 'multi-hop', 'track': 'reasoning', 'context_size': 4096,
            'status': 'pass', 'latency_s': 2.0,
            'calls': [{'latency_s': 1.0, 'ttft_s': 0.8, 'decode_tps': 55.0, 'timing_source': 'client_observed_estimate'},
                      {'latency_s': 1.0, 'ttft_s': 1.0, 'decode_tps': 55.0, 'timing_source': 'client_observed_estimate'}],
            'performance': {'ttft_s': 0.8, 'ttft_count': 1, 'decode_tps': 55.0, 'prefill_tps': None, 'sources': {'decode': ['client_observed_estimate'], 'prefill': []}}},
           # nothing measured
           {'id': 'r3', 'case_id': 'log-root-cause-002-ctx4096', 'family': 'log-root-cause', 'track': 'reasoning', 'context_size': 4096,
            'status': 'error', 'latency_s': 0.0, 'error': 'ReadTimeout', 'calls': [], 'performance': {'ttft_s': None, 'decode_tps': None}}]}


def test_case_rows_and_evidence_show_ttft_and_tok_s():
    root = Path(__file__).parents[1]
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('google-chrome'), headless=True)
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
            def api(route):
                path = route.request.url.split('/api/', 1)[1]
                if path == 'runs/run1':
                    return route.fulfill(status=200, content_type='application/json', body=json.dumps(RUN))
                data = {'health': {'status': 'ok'}, 'providers': [{'id': 'p', 'kind': 'openai'}],
                        'models': [{'id': 'm1', 'provider_id': 'p', 'name': 'Alpha', 'context_limit': 262144, 'context_source': 'engine'}],
                        'runs': [{k: v for k, v in RUN.items() if k != 'results'}], 'tracks': [], 'suites': [],
                        'catalog': {'suite_version': '1.4', 'families': [{'id': 'exact-recall', 'title': 'Exact recall'}]}}.get(path, {})
                route.fulfill(status=200, content_type='application/json', body=json.dumps(data))
            page.route('**/api/**', api)
            page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html')
            page.wait_for_timeout(300)
            page.click('[data-detail=run1]')
            rows = page.locator('#detail-dialog .case-row')
            rows.first.wait_for()
            by_case = {cid: page.locator('#detail-dialog .case-row', has_text=cid).first.inner_text()
                       for cid in ('exact-recall-000-ctx4096', 'multi-hop-001-ctx4096', 'log-root-cause-002-ctx4096')}
            text = [by_case['exact-recall-000-ctx4096'], by_case['multi-hop-001-ctx4096'], by_case['log-root-cause-002-ctx4096']]
            assert 'TTFT 0.250s' in text[0] and '92.50 tok/s decode' in text[0] and '40.00 tok/s end-to-end' in text[0] and '1850.0 tok/s prefill' in text[0]
            # legacy row falls back to the nested aggregate
            assert 'TTFT 0.800s' in text[1] and '55.00 tok/s decode' in text[1]
            # legacy row derives percentiles from its recorded calls instead of claiming unavailable
            # unknown is stated, never shown as zero
            assert 'TTFT unavailable' in text[2] and 'decode unavailable' in text[2]
            assert '0.00 tok/s' not in text[2]
            # evidence header repeats the per-test numbers, including prefill when measured
            page.locator('#detail-dialog .case-row', has_text='exact-recall-000-ctx4096').first.click()
            detail = page.locator('#detail-dialog .case-detail')
            detail.wait_for()
            head = detail.locator('.detail-meta').first.inner_text()
            assert 'TTFT p50 0.250s' in head and 'p95 0.310s' in head and 'decode 92.50 tok/s' in head and '1850.0 tok/s prefill' in head
            assert 'TTFT 0.250s' in detail.locator('.call-performance').first.inner_text()
            assert 'prefill 1850.0 tok/s' in detail.locator('.call-performance').first.inner_text()
            page.click('#detail-dialog .case-detail button', timeout=2000); page.wait_for_timeout(150)
            page.locator('#detail-dialog .case-row', has_text='multi-hop-001-ctx4096').first.click()
            legacy_head = page.locator('#detail-dialog .case-detail .detail-meta').first.inner_text()
            assert 'TTFT p50 0.800s' in legacy_head and 'p95 1.000s' in legacy_head
            # mobile: the extra metrics must not overflow 390 px
            page.set_viewport_size({'width': 390, 'height': 844}); page.wait_for_timeout(200)
            assert page.evaluate('document.documentElement.scrollWidth') <= 392
            assert errors == []
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
