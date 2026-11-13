import json, shutil, threading
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from functools import partial
from playwright.sync_api import sync_playwright


def test_case_family_drilldown_filters_and_safe_trace():
    root=Path(__file__).parents[1]
    handler=partial(SimpleHTTPRequestHandler,directory=str(root))
    server=ThreadingHTTPServer(('127.0.0.1',0),handler); threading.Thread(target=server.serve_forever,daemon=True).start()
    family='exact-recall'
    results=[
      dict(id='same-a',case_id='lookup',family=family,track=family,status='fail',model_id='m1',model_name='Fixture model',context_size=4096,expected={'value':'blue'},actual={'value':'red'},diagnosis={'category':'exact_match_failure','title':'Stored value differs','summary':'The returned value did not match.','checks':[{'name':'Exact value','status':'fail','expected':'blue','actual':'red','detail':'Value mismatch'}],'event_trace':[{'step':1,'operation':'read','args':{'key':'x'},'result':{'value':'red','html':'<img src=x onerror=alert(1)>'},'status':'fail','issue':'Unexpected value'}],'first_failure_step':1,'limitations':[]},events=[],calls=[{'latency_s':.2,'timing_source':'client'}]),
      dict(id='same-b',case_id='lookup',family=family,track=family,status='pass',model_id='m1',model_name='Fixture model',context_size=8192,expected='blue',actual='blue'),
      dict(id='other',case_id='other-case',family='other',track='other',status='error',model_id='m2',model_name='Other model',context_size=4096,expected='ok',actual=None,error='DB pool exhausted')]
    run=dict(id='r1',name='Fixture',status='done',created_at=1,config={'context_sizes':[4096,8192]},progress={'done':3,'total':3},summary=[dict(model_id='m1',name='Fixture model',passed=1,failed=1,errors=0,total=2,accuracy=.5,by_family=[dict(family=family,passed=1,failed=1,errors=0,total=2,accuracy=.5)]),dict(model_id='m2',name='Other model',passed=0,failed=0,errors=1,total=1,accuracy=0,by_family=[dict(family='other',passed=0,failed=0,errors=1,total=1,accuracy=0)])],results=results)
    with sync_playwright() as pw:
      browser=pw.chromium.launch(executable_path=shutil.which('google-chrome'),headless=True)
      page=browser.new_page(viewport={'width':390,'height':844}); errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
      def api(route):
        path=route.request.url.split('/api/',1)[1]
        data={'health':{'status':'ok','version':'test'},'providers':[],'models':[],'runs':[run],'suites':[],'tracks':[],'catalog':{'families':[{'id':family,'title':'Exact recall'},{'id':'other','title':'Other'}]}}.get(path)
        if path=='runs/r1': data=run
        route.fulfill(status=200,content_type='application/json',body=json.dumps(data or []))
      page.route('**/api/**',api)
      try:
        page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html#compare'); page.wait_for_selector('[data-view="compare"]')
        page.wait_for_timeout(150)
        # Select run, then activate its family via keyboard.
        page.select_option('main select','r1')
        button=page.locator('.family-links .case-family-button[data-family=exact-recall]')
        button.focus(); page.keyboard.press('Enter')
        page.get_by_role('heading',name='Exact recall results').wait_for()
        assert page.locator('[data-case-row]').count()==2, (page.locator('#detail-body').inner_text(), errors)
        page.get_by_role('button',name='Failures',exact=True).click()
        page.locator('[data-case-row]').first.wait_for(state='visible')
        page.wait_for_function("document.querySelectorAll('[data-case-row]').length===1")
        assert page.locator('[data-case-row]').count()==1
        row=page.locator('[data-case-row]').first
        assert 'Fixture model' in row.inner_text() and '4096' in row.inner_text()
        row.get_by_role('button',name='Open result').click()
        page.get_by_text('The returned value did not match.').wait_for()
        assert page.get_by_text('Expected',exact=True).count()==1
        assert page.get_by_text('Stored value differs').count()>=1
        assert page.get_by_text('FIRST PROBLEMATIC EVENT').count()==1
        assert page.locator('img').count()==0
        page.get_by_role('button',name='Back to cases').click()
        assert page.get_by_role('heading',name='Exact recall results').is_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert not errors, errors
      finally: browser.close();server.shutdown()
