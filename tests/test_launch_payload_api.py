"""Real API contract for the launch form's run payload (no mocked /api/runs)."""
import importlib
from fastapi.testclient import TestClient


def _client(tmp_path,monkeypatch):
    monkeypatch.setenv('BROODBENCH_DATA',str(tmp_path))
    monkeypatch.setenv('BROODBENCH_ADMIN_TOKEN','fixture-launch')
    # Neutralize the worker BEFORE app reload constructs Runner: patching the instance afterwards
    # leaves an already-started thread executing the queued runs in the background, which loads
    # the CPU and skews later timing-sensitive tests.
    import runner
    monkeypatch.setattr(runner.Runner,'_work',lambda self:None)
    import app
    app=importlib.reload(app)
    monkeypatch.setattr(app.runner,'_work',lambda:None)
    provider=app.providers.create({'name':'Fixture','kind':'openai','base_url':'http://127.0.0.1:9/v1'})
    with app.store.connect() as c:
        c.execute('insert into models values(?,?,?,?,?,?,?,?)',('m1',provider['id'],'Fixture','fixture','','',262144,''))
    return TestClient(app.app,headers={'Authorization':'Bearer fixture-launch'})


def form_payload(**extra):
    # Exactly the keys static/app.js sends for a category-sweep Start run.
    return {'name':'','model_ids':['m1'],'suite':'core','seed':42,'repeats':1,'context_mode':'category_sweep','temperature':0,'max_tokens':4096,'timeout_s':300,'max_calls':1000,'max_cost_usd':1,'case_concurrency':1,'thinking_mode':'default','tracks':[],'context_plan_version':'2','allow_paid':False,**extra}


def test_category_sweep_form_payload_is_accepted(tmp_path,monkeypatch):
    client=_client(tmp_path,monkeypatch)
    response=client.post('/api/runs',json=form_payload())
    assert response.status_code==200,response.text
    run=response.json()
    assert run['config']['context_mode']=='category_sweep'
    assert run['progress']['total']==52


def test_fixed_context_form_payload_is_accepted(tmp_path,monkeypatch):
    client=_client(tmp_path,monkeypatch)
    body=form_payload(context_mode='fixed',context_sizes=[4096],suite='smoke');body.pop('context_plan_version')
    response=client.post('/api/runs',json=body)
    assert response.status_code==200,response.text
    assert response.json()['config']['context_sizes']==[4096]


def test_stale_previewed_plan_version_is_rejected_clearly(tmp_path,monkeypatch):
    client=_client(tmp_path,monkeypatch)
    response=client.post('/api/runs',json=form_payload(context_plan_version='1'))
    assert response.status_code==400
    assert 'plan' in response.json()['detail'].lower() and 'refresh' in response.json()['detail'].lower()
    assert client.get('/api/runs').json()==[]


def test_thinking_mode_options_and_payloads(tmp_path,monkeypatch):
    from runner import THINKING_MODES, thinking_payload
    client=_client(tmp_path,monkeypatch)
    assert thinking_payload('default')=={}
    assert thinking_payload('off')=={'chat_template_kwargs':{'enable_thinking':False}}
    assert thinking_payload('on')=={'chat_template_kwargs':{'enable_thinking':True}}
    assert thinking_payload('low')=={'reasoning_effort':'low','chat_template_kwargs':{'enable_thinking':True,'reasoning_effort':'low'}}
    assert thinking_payload('medium')=={'reasoning_effort':'medium','chat_template_kwargs':{'enable_thinking':True}}
    assert thinking_payload('high')=={'reasoning_effort':'high','chat_template_kwargs':{'enable_thinking':True,'reasoning_effort':'high'}}
    assert thinking_payload('xhigh')=={'chat_template_kwargs':{'enable_thinking':True,'reasoning_effort':'xhigh'}}
    for mode in THINKING_MODES:
        r=client.post('/api/runs',json=form_payload(thinking_mode=mode))
        assert r.status_code==200,r.text
        run=r.json()
        assert run['config']['thinking_mode']==mode
        if mode!='default':
            assert f'think {mode}' in run['name']
    bad=client.post('/api/runs',json=form_payload(thinking_mode='bogus'))
    assert bad.status_code==400


def test_reasoning_run_raises_and_records_output_floor(tmp_path,monkeypatch):
    client=_client(tmp_path,monkeypatch)
    body=form_payload(suite='smoke',max_tokens=1024,timeout_s=120,max_calls=200,context_cap=32768,thinking_mode='xhigh')
    response=client.post('/api/runs',json=body)
    assert response.status_code==200,response.text
    cfg=response.json()['config']
    assert cfg['max_tokens']==8192 and cfg['timeout_s']==300
    assert [(a['field'],a['requested'],a['effective']) for a in cfg['limit_adjustments']]==[('max_tokens',1024,8192),('timeout_s',120,300)]
    assert cfg['context_plan']['headroom']==8192+1024


def test_default_thinking_run_is_not_adjusted(tmp_path,monkeypatch):
    client=_client(tmp_path,monkeypatch)
    response=client.post('/api/runs',json=form_payload(suite='smoke',max_tokens=1024,timeout_s=120))
    assert response.status_code==200,response.text
    cfg=response.json()['config']
    assert cfg['max_tokens']==1024 and cfg['timeout_s']==120 and cfg['limit_adjustments']==[]
