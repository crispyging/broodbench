"""Isolated browser API fixtures; never submits a production inference request."""
import json
import shutil
import threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright


def test_proposal_contract_review_and_apply_without_auto_start():
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(Path(__file__).parents[1])))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    requests = []
    settings = dict(suite='core', repeats=1, temperature=0, context_sizes=[2048], max_tokens=4096, timeout_s=300, max_calls=1000, max_cost_usd=0, seed=42, tracks=['recall'], allow_paid=False)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('google-chrome'), headless=True)
            page = browser.new_page(viewport={'width':1440,'height':1000})
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            def api(route):
                path = route.request.url.split('/api/', 1)[1]
                if route.request.method == 'POST':
                    if path == 'context/plan':
                        # Read-only deterministic plan preview; never inference.
                        route.fulfill(status=200,content_type='application/json',body=json.dumps({'mode':'category_sweep','total_cases':52,'contexts':[2048],'by_family':[],'notes':[]}))
                        return
                    requests.append((path, route.request.post_data_json))
                    if path == 'settings/propose':
                        data = dict(ok=True, settings=settings, rationale='Fixture proposal for plumbing only.', checks=[dict(name='schema',passed=True,detail='fixture')], latency_s=0.2, response='<script>window.fixtureExecuted=true</script>')
                    else:
                        data = {}
                else:
                    data = {'health':{'status':'ok'}, 'providers':[dict(id='p',kind='openai')], 'models':[dict(id='m',provider_id='p',name='Fixture model')], 'runs':[], 'suites':[dict(id='smoke',name='Smoke'),dict(id='core',name='Core')], 'tracks':[dict(id='recall',name='Exact recall')], 'catalog':{'families':[]}}.get(path,{})
                route.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.route('**/api/**', api)
            page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html')
            page.click('#launch')
            page.check('#launch-dialog .model-list input')
            page.locator('#launch-dialog textarea').fill('Quick baseline')
            page.get_by_role('button',name='AI proposes settings',exact=True).click()
            page.get_by_role('button',name='Apply proposal',exact=True).wait_for()
            assert requests == [('settings/propose', {'model_id':'m','goal':'Quick baseline'})]
            assert page.evaluate('window.fixtureExecuted === undefined')
            page.get_by_role('button',name='Apply proposal',exact=True).click()
            assert len(requests) == 1, 'Applying a proposal must not launch inference'
            assert page.locator('#launch-dialog select').first.input_value() == 'core'
            assert page.locator('#context-mode').input_value() == 'fixed'
            assert page.locator('#context-bands').input_value() == '2048'
            numbers = page.locator('#launch-dialog .form-grid input[type=number]:not(#context-cap):not(#case-concurrency)').evaluate_all('(els)=>els.map(e=>Number(e.value))')
            assert numbers == [1,0,4096,300,1000,0,42]
            page.get_by_role('button',name='Start run',exact=True).click()
            page.wait_for_timeout(200)
            assert requests[1][0] == 'runs'
            for key, value in settings.items():
                assert requests[1][1][key] == value
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
