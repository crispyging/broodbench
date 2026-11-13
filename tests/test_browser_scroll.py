"""The ledger must survive the polling re-render: horizontal and vertical scroll stay put.
Fixture data is synthetic UI state, not measurements.
"""
import json, shutil, threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

MODELS = [{'id': 'm1', 'provider_id': 'p', 'name': 'Alpha', 'context_limit': 262144, 'context_source': 'engine'}]
PROVIDERS = [{'id': 'p', 'kind': 'openai', 'name': 'local'}]


def run(i):
    long_name = f"deepseek-test-model-with-a-long-name-{i} | smoke | ctx 2048,8192,28672 | 20261110T12{i:02d}00Z | {i:08x}"
    return {'id': f'r{i}', 'name': long_name, 'status': 'done', 'created_at': 1794000000 + i,
            'identity': {'models': ['Alpha'], 'suite': 'smoke', 'context_sizes': [2048], 'created_at': 1794000000 + i,
                         'short_id': f'{i:08x}'},
            'progress': {'done': 39, 'total': 39}, 'config': {'suite': 'smoke', 'model_ids': ['m1']},
            'summary': [{'model_id': 'm1', 'name': 'Alpha', 'accuracy': 1.0, 'total': 39, 'passed': 39,
                         'failed': 0, 'errors': 0, 'performance': {'calls': 39, 'decode_tps': 40.0}}]}


RUNS = [run(i) for i in range(9)]
RUNS[0]['status'] = 'running'  # active run -> the page polls every 1.8 s, the case that felt like a snap-back


def test_ledger_scroll_survives_polling_rerender():
    root = Path(__file__).parents[1]
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('google-chrome'), headless=True)
            page = browser.new_page(viewport={'width': 430, 'height': 640})
            errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
            def api(route):
                path = route.request.url.split('/api/', 1)[1].split('?')[0]
                data = {'health': {'status': 'ok'}, 'providers': PROVIDERS, 'models': MODELS, 'runs': RUNS,
                        'tracks': [], 'suites': [], 'catalog': {'families': []}}.get(path, {})
                route.fulfill(status=200, content_type='application/json', body=json.dumps(data))
            page.route('**/api/**', api)
            page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html')
            wrap = page.locator('.table-wrap').first
            assert wrap.evaluate('el=>el.scrollWidth > el.clientWidth + 40')  # the ledger really overflows
            page.evaluate("document.querySelector('.table-wrap').scrollLeft = 260")
            page.evaluate('window.scrollTo(0, 240)')
            before = page.evaluate("[document.querySelector('.table-wrap').scrollLeft, window.scrollY]")
            assert before[0] > 200 and before[1] > 100
            # An active run makes the page re-render on its 1.8 s poll; two ticks must not move the view.
            page.wait_for_timeout(4000)
            after = page.evaluate("[document.querySelector('.table-wrap').scrollLeft, window.scrollY]")
            assert after[0] == before[0], f'horizontal ledger scroll reset by re-render: {before} -> {after}'
            assert after[1] == before[1], f'page scroll reset by re-render: {before} -> {after}'
            # Typing in the ledger search also re-renders the view; the offset must survive that too.
            page.fill('.search', 'model')
            page.wait_for_timeout(300)
            assert page.evaluate("document.querySelector('.table-wrap').scrollLeft") == before[0]
            # A scroll back to the left edge is not undone by the next restore.
            page.evaluate("document.querySelector('.table-wrap').scrollLeft = 0")
            page.wait_for_timeout(2000)
            assert page.evaluate("document.querySelector('.table-wrap').scrollLeft") == 0
            assert errors == []
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
