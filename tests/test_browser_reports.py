"""Report rendering fixtures only; not production benchmark measurements."""
import json,shutil,threading,os
from functools import partial
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright


def test_joint_heatmap_real_metrics_and_scoped_click(tmp_path):
    root=Path(__file__).parents[1]
    server=ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=str(root)))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    perf=dict(decode_tps=10,prefill_tps=100,calls=3,measured_decode_calls=3,measured_prefill_calls=1,sources={'decode':['client_observed_estimate'],'prefill':['server_timings']})
    model=dict(model_id='m',name='Fixture model',passed=1,failed=1,errors=1,total=3,accuracy=1/3,performance=perf,by_track={},by_family=[dict(family='recall',passed=1,failed=1,errors=0,total=2,accuracy=.5),dict(family='json',passed=0,failed=0,errors=1,total=1,accuracy=0)],by_context=[dict(context_size=2048,accuracy=.5,total=2,performance=perf),dict(context_size=8192,accuracy=0,total=1,performance={**perf,'decode_tps':8,'prefill_tps':None})],by_family_context=[dict(family='recall',context_size=2048,passed=1,failed=0,errors=0,total=1,accuracy=1),dict(family='recall',context_size=8192,passed=0,failed=1,errors=0,total=1,accuracy=0),dict(family='json',context_size=2048,passed=0,failed=0,errors=1,total=1,accuracy=0)])
    run=dict(id='fixture-run',name='Fixture',created_at=1,status='done',config={'suite':'core','suite_version':'1.3','context_mode':'category_sweep','context_sizes':[2048,8192,32768]},progress={'done':3,'total':3},summary=[model])
    rows=[dict(id='pass',case_id='recall-short',family='recall',model_id='m',context_size=2048,status='pass',response='x',expected={'answer':'x'}),dict(id='fail',case_id='recall-long',family='recall',model_id='m',context_size=8192,status='fail',response='y',expected={'answer':'x'})]
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which('google-chrome'),headless=True)
            page=browser.new_page(viewport={'width':1440,'height':1000})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            def route_api(route):
                key=route.request.url.split('/api/',1)[1]
                data={'health':{'status':'ok'},'runs':[run],'runs/fixture-run':{**run,'results':rows},'models':[],'providers':[],'tracks':[],'suites':[],'catalog':{'families':[]}}.get(key,{})
                route.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.route('**/api/**',route_api)
            page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html#compare')
            page.wait_for_selector('.context-heatmap')
            assert page.locator('.heatmap-missing').count()==3
            assert 'Not tested' in page.locator('.heatmap-missing').first.inner_text()
            svg=page.locator('.speed-plot svg')
            assert svg.count()==2
            coords=svg.locator('circle').evaluate_all('(es)=>es.map(e=>[e.getAttribute("cx"),e.getAttribute("cy")])')
            assert coords and not any('NaN' in str(c) or 'Infinity' in str(c) for c in coords)
            assert 'tok/s' in page.locator('.speed-plot').first.inner_text()
            assert 'client_observed_estimate' in page.locator('.speed-plot').first.inner_text()
            assert '1 failed' in page.locator('.failure-focus').inner_text()
            assert '1 errors' in page.locator('.failure-focus').inner_text()
            page.screenshot(path=str(tmp_path/'reports-desktop.png'),full_page=True)
            page.locator('.context-heatmap button[data-family="recall"][data-context="8192"]').click()
            page.wait_for_selector('#detail-dialog[open]')
            assert 'recall-long' in page.locator('.case-list').inner_text()
            assert 'recall-short' not in page.locator('.case-list').inner_text()
            page.click('#close-detail')
            page.set_viewport_size({'width':390,'height':844})
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.screenshot(path=str(tmp_path/'reports-mobile.png'),full_page=True)
            assert not errors,errors
            browser.close()
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)
