def test_context_plan_preview_is_read_only_and_does_not_start_inference(tmp_path,monkeypatch):
    import importlib
    monkeypatch.setenv('BROODBENCH_DATA',str(tmp_path))
    monkeypatch.setenv('BROODBENCH_ADMIN_TOKEN','fixture-plan')
    import app
    importlib.reload(app)
    from fastapi.testclient import TestClient
    provider=app.providers.create({'name':'Fixture','kind':'openai','base_url':'http://127.0.0.1:9/v1'})
    with app.store.connect() as c:
        c.execute('insert into models values(?,?,?,?,?,?,?,?)',('fixture',provider['id'],'Fixture','fixture','','',262144,''))
    client=TestClient(app.app,headers={'Authorization':'Bearer fixture-plan'})
    response=client.post('/api/context/plan',json={'model_ids':['fixture'],'suite':'core','max_tokens':1024,'tracks':[]})
    assert response.status_code==200,response.text
    plan=response.json()
    assert plan['total_cases']==52
    assert len(plan['contexts'])>=3
    assert plan['ceiling']<262144
    assert client.get('/api/runs').json()==[]
    assert client.post('/api/context/plan',json={'model_ids':['missing']}).status_code==400
