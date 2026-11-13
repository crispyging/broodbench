import importlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastapi.testclient import TestClient


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv('BROODBENCH_DATA',str(tmp_path))
    monkeypatch.setenv('BROODBENCH_ADMIN_TOKEN','test-token')
    import app
    return importlib.reload(app)


def _model(app,kind='openai',url='http://127.0.0.1:8000/v1'):
    provider=app.providers.create({'kind':kind,'name':'Local','base_url':url})
    with app.store.connect() as c: c.execute('insert into models values(?,?,?,?,?,?,?,?)',('m',provider['id'],'M','model-x','','',8192,''))


def test_proposal_uses_real_local_http_server(tmp_path,monkeypatch):
    proposal={'suite':'smoke','context_sizes':[2048],'max_tokens':512,'timeout_s':60,'max_calls':100,'repeats':1,'temperature':0,'tracks':['recall'],'seed':42,'rationale':'Safe smoke check.'}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.server.body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            data=json.dumps({'choices':[{'message':{'content':json.dumps(proposal)}}]}).encode()
            self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
        def log_message(self,*args): pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    try:
        app=_app(tmp_path,monkeypatch); _model(app,url=f'http://127.0.0.1:{server.server_port}/v1')
        response=TestClient(app.app).post('/api/settings/propose',headers={'authorization':'Bearer test-token'},json={'model_id':'m','goal':'Quick safe smoke test'})
        assert response.status_code==200
        body=response.json(); assert body['ok'] is True
        assert body['settings']['model_ids']==['m'] and body['settings']['allow_paid'] is False
        assert body['settings']['max_cost_usd']==0 and body['settings']['repeats']==1
        assert body['checks'] and all(x['passed'] for x in body['checks'])
        assert server.body['max_tokens']==1024
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_paid_proposal_rejected_before_network(tmp_path,monkeypatch):
    app=_app(tmp_path,monkeypatch); _model(app,'openrouter','https://openrouter.ai/api/v1')
    response=TestClient(app.app).post('/api/settings/propose',headers={'authorization':'Bearer test-token'},json={'model_id':'m','goal':'test'})
    assert response.status_code==200 and response.json()['ok'] is False
    assert response.json()['settings'] is None and 'paid' in response.json()['error'].lower()


def test_public_openai_compatible_provider_rejected_without_network(tmp_path,monkeypatch):
    app=_app(tmp_path,monkeypatch); _model(app,url='https://api.example.com/v1')
    response=TestClient(app.app).post('/api/settings/propose',headers={'authorization':'Bearer test-token'},json={'model_id':'m','goal':'test'})
    assert response.json()['ok'] is False and 'private/local' in response.json()['error']


def test_parse_rejects_duplicate_keys_prose_and_context_budget():
    import pytest
    from advisor import _parse
    base={'suite':'smoke','context_sizes':[2048],'max_tokens':512,'timeout_s':60,'max_calls':100,'repeats':1,'temperature':0,'tracks':['recall'],'seed':42,'rationale':'safe'}
    with pytest.raises(ValueError): _parse('prose '+json.dumps(base),8192)
    with pytest.raises(ValueError): _parse(json.dumps(base)[:-1]+',"suite":"core"}',8192)
    with pytest.raises(ValueError): _parse(json.dumps(dict(base,context_sizes=[2048,2048])),8192)
    with pytest.raises(ValueError): _parse(json.dumps(dict(base,context_sizes=[8000])),8192)
    with pytest.raises(ValueError): _parse(json.dumps(dict(base,context_sizes=[4096],max_tokens=4096)),8192)
    assert _parse(json.dumps(dict(base,max_tokens=4096)),8192)['max_tokens']==4096

def test_private_url_supports_tailnet_and_rejects_public():
    from advisor import _private_url
    assert _private_url('http://100.64.0.7:8000/v1')
    assert _private_url('http://192.168.1.2:8000/v1')
    assert not _private_url('https://8.8.8.8/v1')

