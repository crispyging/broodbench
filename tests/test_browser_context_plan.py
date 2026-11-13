"""Category-context planning UX contract; routed fixtures only, no inference."""
import json, shutil, threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright


def test_category_context_plan_and_fixed_advanced_mode():
    root=Path(__file__).parents[1]
    server=ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=str(root)))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which('google-chrome'),headless=True)
            page=browser.new_page(viewport={'width':1440,'height':1000})
            seen=[];created=[]
            def api(route):
                path=route.request.url.split('/api/',1)[1]
                if path=='runs' and route.request.method=='POST':
                    created.append(route.request.post_data_json)
                    route.fulfill(status=200,content_type='application/json',body=json.dumps({'id':'new','status':'queued'}));return
                if path=='context/plan':
                    body=route.request.post_data_json;seen.append(body)
                    plan={'mode':'category_sweep','version':'plan-v1','model_limit':131072,'ceiling':131072,'headroom':2048,'contexts':[4096,8192,16384], 'total_cases':39,'by_family':[{'family':'recall','track':'recall','contexts':[4096,8192,16384],'cases':13},{'family':'state','track':'state','contexts':[4096,8192,16384],'cases':13},{'family':'reasoning','track':'reasoning','contexts':[4096,8192,16384],'cases':13}], 'estimated_prompt_bytes':12000000,'notes':'Bounded fixture plan.'}
                    route.fulfill(status=200,content_type='application/json',body=json.dumps(plan));return
                data={'health':{'status':'ok'},'providers':[],'models':[{'id':'m1','name':'Fixture model','family':'test','quant':'Q4','context_limit':131072,'context_source':'engine'}],'runs':[],'tracks':[{'id':'recall','name':'Recall'},{'id':'state','name':'State'},{'id':'reasoning','name':'Reasoning'}],'suites':[{'id':'smoke','name':'Smoke'}],'catalog':{'families':[]}}[path]
                route.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.on('pageerror',lambda error: print('PAGEERROR',error))
            page.route('**/api/**',api)
            page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html')
            page.wait_for_timeout(500)
            page.click('#launch');page.wait_for_selector('.model-option input[type=checkbox]');page.locator('.model-option input[type=checkbox]').first.check()
            page.wait_for_selector('#context-plan table')
            assert page.locator('#context-mode').input_value()=='category_sweep'
            assert page.locator('#fixed-context-controls').is_hidden()
            assert page.get_by_label('Context bands').count()==1
            assert page.locator('#context-plan tbody tr').count()==3
            assert '39 planned cases' in page.locator('#context-plan').inner_text()
            assert seen and seen[-1]['context_cap'] is None
            assert not page.locator('#launch-dialog button[type=submit]').is_disabled()
            page.locator('#context-cap').fill('131072')
            page.wait_for_timeout(350)
            assert seen[-1]['context_cap']==131072
            assert '13' in page.locator('#context-plan').inner_text() or '39 planned cases' in page.locator('#context-plan').inner_text()
            page.locator('#context-mode').select_option('fixed')
            assert page.locator('#fixed-context-controls').is_visible()
            assert page.locator('#context-bands').input_value()=='4096'
            # Fixed path retains existing slider/text input; preview itself never calls run creation.
            assert page.locator('#context-preset').is_visible()
            assert created==[], 'Previewing or switching modes must not create runs'
            page.locator('#context-mode').select_option('category_sweep')
            page.wait_for_timeout(400)
            page.get_by_role('button',name='Start run',exact=True).click()
            page.wait_for_timeout(300)
            assert len(created)==1, page.locator('#launch-dialog').inner_text() if page.locator('#launch-dialog').count() else 'dialog closed'
            body=created[0]
            assert body['context_mode']=='category_sweep' and body['context_cap']==131072
            assert 'context_sizes' not in body
            assert (body['max_tokens'],body['timeout_s'],body['max_calls'],body['seed'],body['repeats'])==(1024,120,100,42,1)
            browser.close()
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)
