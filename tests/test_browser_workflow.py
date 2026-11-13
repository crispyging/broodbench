"""Run-oriented workflow regression tests with isolated API fixtures."""
import json
import shutil
import threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright


def test_duplicate_run_names_latest_measurement_and_legacy_explanation():
    root = Path(__file__).parents[1]
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    runs = [
        dict(id='old-1', name='BroodBench run', status='done', created_at=1700000000, config={'suite':'core','context_sizes':[4096],'models':['Alpha']}, summary=[dict(model_id='m1',name='Alpha',performance=dict(calls=0,decode_tps=None,prefill_tps=None,ttft_s=None))]),
        dict(id='new-2', name='BroodBench run', status='done', created_at=1800000000, identity={'models':['Alpha'],'suite':'core','context_sizes':[4096],'created_at':1800000000,'short_id':'new2'}, config={'suite':'core','context_sizes':[4096]}, summary=[dict(model_id='m1',name='Alpha',performance=dict(calls=23,decode_tps=118.2,prefill_tps=None,ttft_s=.31,sources={'decode':['client_observed_estimate'],'prefill':[]}))]),
    ]
    runs[1]['summary'][0]['by_family']=[dict(family='fixture-family',passed=1,failed=0,errors=0,total=1,accuracy=1)]
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('google-chrome'), headless=True)
            page = browser.new_page(viewport={'width':1440,'height':1000})
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            def api(route):
                path=route.request.url.split('/api/',1)[1]
                data={'health':{'status':'ok'},'providers':[],'models':[],'runs':runs,'runs/old-1':{**runs[0],'results':[]},'suites':[],'tracks':[],'catalog':{'families':[]}}.get(path,{})
                route.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.route('**/api/**',api)
            page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html')
            page.wait_for_selector('#launch')
            labels=page.locator('[data-run-label]').all_text_contents()
            assert len(labels)>=2 and len(set(labels))==len(labels), labels
            page.click('[data-view="compare"]')
            selected=page.locator('[data-selected-run]')
            assert selected.count()==1 and selected.get_attribute('data-selected-run')=='new-2'
            text=page.locator('main').inner_text()
            assert '118.20 tok/s' in text
            assert 'Not reported by endpoint' in text
            assert page.locator('.perf-hero').bounding_box()['y'] < 360
            assert page.locator('.perf-hero').bounding_box()['height'] < 400
            assert not page.locator('.breakdown-fold button[data-family=fixture-family]').is_visible()
            page.locator('.breakdown-fold summary').click()
            assert page.locator('.breakdown-fold button[data-family=fixture-family]').is_visible()
            page.get_by_role('button',name='Clear',exact=True).click()
            assert page.locator('[data-selected-run]').count()==0
            page.select_option('main select','new-2')
            page.click('[data-view="overview"]')
            page.click('[data-detail="old-1"]')
            page.wait_for_selector('#detail-dialog[open]')
            legacy=page.locator('#detail-body').inner_text()
            assert 'Legacy run' in legacy and 'timing was not recorded' in legacy, legacy
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
