"""Context presets tested in an isolated browser; no inference."""
import json,shutil,threading
from functools import partial
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright


def test_context_slider_presets_custom_and_multi_band_input():
    server=ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory=str(Path(__file__).parents[1])))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which('google-chrome'),headless=True)
            page=browser.new_page(viewport={'width':1440,'height':1000})
            def api(route):
                path=route.request.url.split('/api/',1)[1]
                data={'health':{'status':'ok'},'providers':[],'models':[],'runs':[],'tracks':[],'suites':[{'id':'smoke','name':'Smoke'}],'catalog':{'families':[]}}.get(path,{})
                route.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.route('**/api/**',api)
            page.goto(f'http://127.0.0.1:{server.server_port}/static/index.html')
            page.click('#launch')
            page.select_option('#context-mode','fixed')
            slider=page.get_by_role('slider',name='Context preset',exact=True)
            slider.wait_for()
            entry=page.locator('#context-bands')
            assert entry.input_value()=='4096'
            slider.fill('7');slider.dispatch_event('input')
            assert entry.input_value()=='131072'
            assert '128K' in page.locator('#context-preset-value').inner_text()
            slider.fill('13');slider.dispatch_event('input')
            assert entry.input_value()=='1048576'
            assert '1M' in page.locator('#context-preset-value').inner_text()
            entry.fill('128000')
            assert 'Custom' in page.locator('#context-preset-value').inner_text()
            entry.fill('4096,8192')
            assert 'Multiple bands' in page.locator('#context-preset-value').inner_text()
            assert entry.input_value()=='4096,8192'
            page.set_viewport_size({'width':390,'height':844})
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            browser.close()
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)
