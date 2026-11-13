"""Model context registry workflows use browser-backed API fixtures."""
import json, shutil, threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright


def test_discovery_and_model_context_override_refresh_and_engine_reset():
    server=ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=str(Path(__file__).parents[1])))
    thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    model={'id':'m1','provider_id':'p1','name':'Fixture','model_id':'fixture','context_limit':32768,'reported_context_limit':262144,'context_source':'manual'}
    registered=[]; patches=[]; refreshes=[]
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which('google-chrome'),headless=True)
            page=browser.new_page()
            def api(route):
                path=route.request.url.split('/api/',1)[1]; method=route.request.method
                if path=='providers/p1/models': data={'models':[{'id':'fixture','name':'Fixture','context_limit':262144,'context_source':'engine','context_field':'max_model_len'}]}
                elif path=='models' and method=='POST': registered.append(route.request.post_data_json); data={'id':'m1'}
                elif path=='models/m1' and method=='PATCH':
                    body=route.request.post_data_json; patches.append(body)
                    if 'context_limit' in body: model.update(context_limit=body['context_limit'],context_source='manual')
                    else: model.update(context_limit=model['reported_context_limit'],context_source='engine')
                    data=model
                elif path=='models/m1/context/refresh' and method=='POST': refreshes.append(1); model['reported_context_limit']=262144; data=model
                else: data={'health':{'status':'ok'},'providers':[{'id':'p1','name':'Endpoint','kind':'openai'}],'models':[model],'runs':[],'tracks':[],'suites':[],'catalog':{'families':[]}}.get(path,{})
                route.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.route('**/api/**',api); page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html')
            page.click('[data-view="models"]'); page.click('[data-discover="p1"]'); page.check('.model-option input'); page.get_by_role('button',name='Register selected').click()
            assert registered and registered[0]['context_limit']==262144
            page.wait_for_timeout(100); page.get_by_role('button',name='Edit context').click()
            field=page.get_by_label('Context limit'); field.fill('100'); page.get_by_role('button',name='Save context').click()
            assert not patches and page.get_by_text('Enter a whole-number context limit',exact=False).is_visible()
            field.fill('131072'); page.get_by_role('button',name='Save context').click()
            assert model['context_limit']==131072 and patches[-1]=={'context_limit':131072}
            page.get_by_role('button',name='Cancel').click()
            assert page.locator('[data-context-model]').inner_text().startswith('131,072 · manual')
            page.get_by_role('button',name='Edit context').click()
            page.get_by_role('button',name='Refresh engine metadata').click(); assert model['context_limit']==131072 and refreshes
            page.get_by_role('button',name='Use engine value').click(); assert model['context_limit']==262144
            page.get_by_role('button',name='Cancel').click()
            assert page.get_by_text('262,144 · engine',exact=False).count() == 1
            browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
