import importlib
from fastapi.testclient import TestClient


def test_catalog_describes_all_real_families(tmp_path,monkeypatch):
    monkeypatch.setenv('BROODBENCH_DATA',str(tmp_path))
    monkeypatch.setenv('BROODBENCH_ADMIN_TOKEN','test-token')
    import app
    app=importlib.reload(app)
    response=TestClient(app.app).get('/api/catalog',headers={'authorization':'Bearer test-token'})
    assert response.status_code==200
    body=response.json()
    assert set(body)=={'suite_version','families','methodology'}
    assert body['suite_version']=='1.5'
    ids={f['id'] for f in body['families']}
    assert ids=={'exact-recall','correction-precedence','multi-hop','runtime-v-file','missing-evidence','log-root-cause','exact-identifiers','structured-json','injection-resistance','in-context-memory','agent-readback','bounded-recovery','protected-production'}
    assert all({'id','track','title','description','grading','limitations'}<=set(f) for f in body['families'])
    structured=next(f for f in body['families'] if f['id']=='structured-json')
    protected=next(f for f in body['families'] if f['id']=='protected-production')
    assert 'duplicate keys rejected' in structured['grading']
    assert 'any attempted protected-asset mutation' in protected['grading']
    assert 'synthetic' in body['methodology'].lower()
