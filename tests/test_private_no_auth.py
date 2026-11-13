import importlib
from fastapi.testclient import TestClient


def test_explicit_private_no_auth_opens_dashboard_but_preserves_origin_guard(tmp_path, monkeypatch):
    monkeypatch.setenv('BROODBENCH_DATA', str(tmp_path))
    monkeypatch.setenv('BROODBENCH_ADMIN_TOKEN', 'fixture-token')
    monkeypatch.setenv('BROODBENCH_DISABLE_AUTH', '1')
    import app
    importlib.reload(app)
    try:
        client = TestClient(app.app)
        assert client.get('/', follow_redirects=False).status_code == 200
        assert client.get('/static/app.js').status_code == 200
        assert client.get('/api/providers').status_code == 200
        assert client.get('/login', follow_redirects=False).headers['location'] == '/'
        assert client.post('/api/providers', headers={'Origin': 'https://evil.test'}, json={}).status_code == 403
        assert client.post('/api/providers', headers={'Sec-Fetch-Site': 'cross-site'}, json={}).status_code == 403
    finally:
        monkeypatch.delenv('BROODBENCH_DISABLE_AUTH')
        importlib.reload(app)
