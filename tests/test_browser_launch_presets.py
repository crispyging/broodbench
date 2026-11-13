"""Launch presets, remembered settings and Run again; routed fixtures only, no inference."""
import json,shutil,threading
from functools import partial
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

MODELS=[{'id':'m1','provider_id':'p','name':'Alpha','context_limit':262144,'context_source':'engine'},{'id':'m2','provider_id':'p','name':'Beta','context_limit':262144,'context_source':'engine'}]
OLD_RUN={'id':'old1','name':'Old','status':'done','created_at':1,'progress':{'done':78,'total':78},'summary':[],'config':{'model_ids':['m2'],'suite':'extended','context_mode':'category_sweep','context_cap':131072,'max_tokens':2048,'timeout_s':240,'max_calls':900,'max_cost_usd':0,'seed':7,'repeats':2,'temperature':0.2,'tracks':['recall'],'allow_paid':True}}


def plan(body):
    return {'mode':'category_sweep','version':'2','ceiling':body.get('context_cap') or 258048,'total_cases':39,'contexts':[2048],'cases':[{'context_size':2048}],'by_family':[],'notes':[]}


def test_presets_remember_last_settings_and_run_again():
    root=Path(__file__).parents[1]
    server=ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=str(root)))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    created=[]
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which('google-chrome'),headless=True)
            page=browser.new_page(viewport={'width':390,'height':844})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            plans=[]
            def api(route):
                path=route.request.url.split('/api/',1)[1]
                if path=='context/plan':
                    plans.append(route.request.post_data_json)
                    return route.fulfill(status=200,content_type='application/json',body=json.dumps(plan(route.request.post_data_json)))
                if path=='runs' and route.request.method=='POST':
                    created.append(route.request.post_data_json);return route.fulfill(status=200,content_type='application/json',body=json.dumps({'id':'new','status':'queued'}))
                data={'health':{'status':'ok'},'providers':[{'id':'p','kind':'openai'}],'models':MODELS,'runs':[OLD_RUN],'tracks':[{'id':'recall','name':'Recall'}],'suites':[{'id':s,'name':s.title()} for s in ('smoke','core','extended')],'catalog':{'families':[]}}.get(path,{})
                route.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.route('**/api/**',api)
            url=f'http://127.0.0.1:{server.server_port}/static/index.html'
            page.goto(url);page.click('#launch')
            # Rarely-changed fields start collapsed so the phone form is short.
            assert not page.locator('#advanced-settings').evaluate('e=>e.open')
            page.locator('#launch-dialog .model-list input[value=m1]').check()
            page.click('[data-preset=standard]')
            assert page.locator('#launch-dialog select').first.input_value()=='core'
            assert page.locator('#context-mode').input_value()=='category_sweep'
            assert page.locator('#context-cap').input_value()==''
            page.wait_for_timeout(400)
            page.get_by_role('button',name='Start run',exact=True).click()
            page.wait_for_timeout(300)
            assert len(created)==1
            first=created[0]
            assert (first['suite'],first['max_tokens'],first['timeout_s'],first['max_calls'])==('core',4096,300,1000)
            assert first['model_ids']==['m1'] and 'context_cap' not in first
            # Reopening restores the last settings and model selection.
            page.goto(url);page.click('#launch')
            assert page.locator('#launch-dialog select').first.input_value()=='core'
            assert page.locator('#launch-dialog .model-list input[value=m1]').is_checked()
            assert page.locator('[data-preset=standard]').get_attribute('aria-pressed')=='true'
            page.click('#launch-close')
            # Run again copies that run's exact settings but never its paid consent, and does not start.
            page.click('[data-rerun=old1]')
            assert page.locator('#launch-dialog .model-list input[value=m2]').is_checked()
            assert not page.locator('#launch-dialog .model-list input[value=m1]').is_checked()
            assert page.locator('#launch-dialog select').first.input_value()=='extended'
            assert page.locator('#context-cap').input_value()=='131072'
            assert page.locator('#launch-dialog input[type=checkbox][value=recall]').is_checked()
            assert len(created)==1, 'Run again must only prefill the form'
            assert not page.locator('#paid-consent').is_checked()
            page.wait_for_timeout(400)
            page.get_by_role('button',name='Start run',exact=True).click()
            page.wait_for_timeout(300)
            again=created[1]
            assert plans[-1]['seed']==7, 'Plan preview must use the seed field, not another number input'
            assert (again['suite'],again['context_cap'],again['max_tokens'],again['timeout_s'],again['max_calls'],again['seed'],again['repeats'],again['temperature'],again['tracks'])==('extended',131072,2048,240,900,7,2,0.2,['recall'])
            assert again['allow_paid'] is False and again['name']==''
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            assert not errors,errors
            browser.close()
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)
