"""Reasoning-mode output floor in the launch form; routed fixtures only, no inference."""
import json,shutil,threading
from functools import partial
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

MODELS=[{'id':'m1','provider_id':'p','name':'Alpha','context_limit':32768,'context_source':'engine'}]
ADJ_RUN={'id':'adj1','name':'Adjusted','status':'done','created_at':1,'progress':{'done':1,'total':1},'summary':[{'model_id':'m1','name':'Alpha','passed':1,'failed':0,'errors':0,'total':1,'accuracy':1.0,'by_track':{},'performance':{'decode_tps':10,'prefill_tps':100,'calls':1,'measured_decode_calls':1,'measured_prefill_calls':1,'sources':{'decode':['client_observed_estimate'],'prefill':['server_timings']}},'by_family':[{'family':'multi-hop','passed':1,'failed':0,'errors':0,'total':1,'accuracy':1.0}],'by_context':[{'context_size':2048,'passed':1,'failed':0,'errors':0,'total':1,'accuracy':1.0}]}],
         'config':{'model_ids':['m1'],'models':[{'id':'m1','name':'Alpha'}],'suite':'smoke','suite_version':'1.5','context_mode':'category_sweep','context_sizes':[2048],'max_tokens':8192,'timeout_s':300,'thinking_mode':'xhigh',
                   'limit_adjustments':[{'field':'max_tokens','requested':1024,'effective':8192,'reason':'thinking_mode xhigh'},{'field':'timeout_s','requested':120,'effective':300,'reason':'thinking_mode xhigh'}]},'results':[]}


def plan(body):
    return {'mode':'category_sweep','version':'2','ceiling':32768-max(4096,body.get('max_tokens',1024)+1024),'total_cases':39,'contexts':[2048],'cases':[{'context_size':2048}],'by_family':[],'notes':[]}


def test_reasoning_mode_raises_output_and_timeout_visibly():
    root=Path(__file__).parents[1]
    server=ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=str(root)))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    created=[];plans=[]
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which('google-chrome'),headless=True)
            page=browser.new_page(viewport={'width':1280,'height':900})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            def api(route):
                path=route.request.url.split('/api/',1)[1]
                if path=='context/plan':
                    plans.append(route.request.post_data_json)
                    return route.fulfill(status=200,content_type='application/json',body=json.dumps(plan(route.request.post_data_json)))
                if path=='runs' and route.request.method=='POST':
                    created.append(route.request.post_data_json);return route.fulfill(status=200,content_type='application/json',body=json.dumps({'id':'new','status':'queued'}))
                data={'health':{'status':'ok'},'providers':[{'id':'p','kind':'openai'}],'models':MODELS,'runs':[ADJ_RUN],'runs/adj1':ADJ_RUN,'tracks':[],'suites':[{'id':s,'name':s.title()} for s in ('smoke','core','extended')],'catalog':{'suite_version':'1.5','families':[]}}.get(path.split('?')[0],{})
                route.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.route('**/api/**',api)
            url=f'http://127.0.0.1:{server.server_port}/static/index.html'
            page.goto(url);page.evaluate("localStorage.removeItem('broodbench.launch.v1')");page.reload();page.click('#launch')
            page.locator('#launch-dialog .model-list input[value=m1]').check()
            page.click('[data-preset=quick]')
            assert page.locator('#thinking-floor-note').inner_text()==''
            page.locator('#thinking-mode').select_option('xhigh')
            note=page.locator('#thinking-floor-note').inner_text()
            assert '8192' in note and '300s' in note and 'raised' in note
            # Re-applying the Quick preset (1024/120) under xhigh keeps the floor.
            page.click('[data-preset=quick]')
            page.wait_for_timeout(500)
            assert plans[-1]['max_tokens']==8192, 'plan preview must reserve the raised output cap'
            page.get_by_role('button',name='Start run',exact=True).click()
            page.wait_for_timeout(300)
            assert len(created)==1 and (created[0]['thinking_mode'],created[0]['max_tokens'],created[0]['timeout_s'])==('xhigh',8192,300)
            # Larger explicit values are never lowered; default mode never raises.
            page.click('#launch');page.locator('#thinking-mode').select_option('default')
            page.click('[data-preset=quick]')
            assert page.locator('#thinking-floor-note').inner_text()==''
            page.click('#launch-close')
            # The benchmark report states the recorded adjustment.
            page.goto(url+'#compare');page.reload();page.wait_for_selector('.limit-adjustments')
            foot=page.locator('.limit-adjustments').first.inner_text()
            assert 'max_tokens 1024 → 8192' in foot and 'timeout_s 120 → 300' in foot
            assert not errors,errors
            browser.close()
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)
