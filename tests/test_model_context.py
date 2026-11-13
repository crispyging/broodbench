import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_provider_models_normalizes_engine_context(monkeypatch, tmp_path):
    import asyncio
    from providers import ProviderService

    class Response:
        def raise_for_status(self): pass
        def json(self): return {"data": [
            {"id": "a", "name": "Alpha", "max_model_len": 262144, "context_length": 4096},
            {"id": "b", "context_length": 8192},
            {"id": "c", "max_model_len": True, "context_length": -2},
            {"id": "d", "max_model_len": 1048577},
        ]}
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, *args, **kwargs): return Response()
    class HTTPX:
        AsyncClient = lambda **kwargs: Client()
    monkeypatch.setitem(__import__('sys').modules, 'httpx', HTTPX)
    class Store:
        path = str(tmp_path / 'db')
        def providers(self): return [dict(id='p', kind='openrouter', base_url='https://openrouter.ai/api/v1', secret=None)]
    result = asyncio.run(ProviderService(Store(), secret='test').models('p'))['models']
    assert result == [
        {'id':'a','name':'Alpha','context_limit':262144,'context_source':'engine','context_field':'max_model_len','max_model_len':262144},
        {'id':'b','name':'b','context_limit':8192,'context_source':'engine','context_field':'context_length'},
        {'id':'c','name':'c','context_limit':None,'context_source':'unknown','context_field':None},
        {'id':'d','name':'d','context_limit':None,'context_source':'unknown','context_field':None},
    ]


def test_registry_context_edit_refresh_and_legacy(tmp_path, monkeypatch):
    monkeypatch.setenv('BROODBENCH_DATA', str(tmp_path))
    monkeypatch.setenv('BROODBENCH_DISABLE_AUTH', '1')
    import app as module
    from fastapi.testclient import TestClient
    from storage import Storage
    monkeypatch.setattr(module,'store',Storage(str(tmp_path / 'registry.sqlite3')))
    monkeypatch.setattr(module,'DISABLE_AUTH',True)
    class FakeProviders:
        async def models(self, pid):
            if pid == 'broken': raise RuntimeError()
            return {'models':[{'id':'engine-model','name':'Engine','context_limit':65536,'context_source':'engine','context_field':'max_model_len'}]}
    monkeypatch.setattr(module,'providers',FakeProviders())
    # Ensure endpoints use the isolated storage and provider stub.
    client = TestClient(module.app)
    with module.store.connect() as c:
        c.execute("insert into providers values(?,?,?,?,?)", ('p','P','openai','http://localhost:1/v1',None))
        c.execute("insert into models values(?,?,?,?,?,?,?,?)", ('legacy','p','Legacy','engine-model','','',32768,''))
    got = client.get('/api/models').json()
    assert got[0]['context_source'] == 'legacy'
    assert got[0]['reported_context_limit'] is None
    refreshed = client.post('/api/models/legacy/context/refresh', json={})
    assert refreshed.status_code == 200
    assert refreshed.json()['context_limit'] == 65536
    assert refreshed.json()['context_source'] == 'engine'
    discovered=client.post('/api/models',json={'provider_id':'p','name':'Discovered','model_id':'engine-model','context_limit':65536,'context_source':'engine'})
    assert discovered.status_code==200,discovered.text
    assert discovered.json()['reported_context_limit']==65536
    mid = client.post('/api/models', json={'provider_id':'p','name':'M','model_id':'engine-model','context_limit':4096}).json()['id']
    patched = client.patch(f'/api/models/{mid}', json={'context_limit':2048})
    assert patched.status_code == 200 and patched.json()['context_source'] == 'manual'
    assert client.post(f'/api/models/{mid}/context/refresh', json={}).json()['context_limit'] == 2048
    switched = client.patch(f'/api/models/{mid}', json={'context_source':'engine'})
    assert switched.status_code == 200 and switched.json()['context_limit'] == 65536
    assert client.patch(f'/api/models/{mid}', json={'context_limit':True}).status_code == 400
    assert client.patch(f'/api/models/{mid}', json={'unknown':1}).status_code == 400
    assert client.patch(f'/api/models/{mid}', json={'context_limit':1000,'context_source':'engine'}).status_code == 400
    assert client.patch(f'/api/models/{mid}', json={'context_source':'engine'}, headers={'origin':'https://evil.invalid'}).status_code == 403
    assert client.post('/api/models/missing/context/refresh', json={}).status_code == 404
    assert client.get('/api/models').status_code == 200
