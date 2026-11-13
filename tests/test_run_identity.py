import json
import time

from storage import Storage
from providers import ProviderService
from runner import Runner


def setup(tmp_path):
    s=Storage(str(tmp_path/'db.sqlite'))
    p=ProviderService(s,secret='fixture-test-encryption-key')
    provider=p.create({'name':'fixture','kind':'openai','base_url':'http://127.0.0.1:1'})
    with s.connect() as c:
        c.execute('insert into models values(?,?,?,?,?,?,?,?)',('m',provider['id'],'Display Model','model','family','Q8',32768,''))
    return s,p,Runner(s,p)


def test_default_run_names_are_informative_and_unique(tmp_path):
    s,p,r=setup(tmp_path)
    a=r.create({'model_ids':['m'],'suite':'core','context_sizes':[128,256]})
    b=r.create({'model_ids':['m'],'suite':'core','context_sizes':[128,256]})
    assert a['name'] != b['name']
    assert all(part in a['name'] for part in ('Display Model','core','128','256'))
    assert len(a['name']) <= 120


def test_generic_names_are_defaults_and_custom_names_survive(tmp_path):
    s,p,r=setup(tmp_path)
    for name in ('', '   ', 'Run', 'BroodBench run', 'Proposed smoke test'):
        run=r.create({'model_ids':['m'],'name':name})
        assert 'Display Model' in run['name']
    custom=r.create({'model_ids':['m'],'name':'My custom campaign'})
    assert custom['name']=='My custom campaign'


def test_legacy_identity_is_derived_without_mutating_stored_data(tmp_path):
    s,p,r=setup(tmp_path)
    run=r.create({'model_ids':['m'],'suite':'core','context_sizes':[128]})
    rid=run['id']
    with s.connect() as c:
        row=c.execute('select * from runs where id=?',(rid,)).fetchone()
        cfg=json.loads(row['config']);cfg['models'][0]['name']='Display Model'
        c.execute('update runs set name=?,config=?,created_at=? where id=?',('Run',json.dumps(cfg),1700000000,rid))
    with s.connect() as c: stored=(c.execute('select name,config,created_at from runs where id=?',(rid,)).fetchone())
    summary=r.get(rid)
    identity=summary['identity']
    assert 'Display Model' in summary['display_name'] and len(summary['display_name'])<=120
    assert identity=={'models':['Display Model'],'suite':'core','context_sizes':[128],'created_at':1700000000,'short_id':rid[:8]}
    with s.connect() as c: after=c.execute('select name,config,created_at from runs where id=?',(rid,)).fetchone()
    assert tuple(stored)==tuple(after)


def test_summary_reports_actual_token_availability_and_timing_status(tmp_path):
    s,p,r=setup(tmp_path)
    run=r.create({'model_ids':['m']});rid=run['id']
    result={'model_id':'m','status':'pass','track':'recall','context_size':4096,'latency_s':1.0,'prompt_tokens':13,'completion_tokens':4,'cost_usd':None,'critical':False,'loop':False,'calls':[{'input_tokens':13,'output_tokens':4,'cached_tokens':None,'input_min':12,'input_max':13,'decode_tps':10,'decode_seconds':0.3,'decode_source':'client_observed_estimate','prefill_tps':None,'latency_s':1.0}]}
    with s.connect() as c:c.execute('insert into results values(?,?,?,?,?)',('result',rid,'m','case',json.dumps(result)))
    summary=r.get(rid)['summary'][0]
    assert summary['input_tokens']==13 and summary['output_tokens']==4 and summary['cached_tokens'] is None
    assert summary['actual_input_min']==12 and summary['actual_input_max']==13
    assert summary['performance']['decode_status']=='measured'
    assert summary['performance']['prefill_status']=='endpoint_no_prefill'
