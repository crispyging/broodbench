import json
from runner import Runner
from test_runner import setup,cases,wait_done


def test_rejected_tool_attempt_records_exact_stage_without_executing_it(tmp_path,monkeypatch):
    import runner
    case=cases()[1]
    monkeypatch.setattr(runner,'generate_cases',lambda *args:[case])
    s,p=setup(tmp_path,'http://127.0.0.1:9')
    async def completion(self,*args,**kwargs):
        tools=[{'id':str(i),'type':'function','function':{'name':'get_asset','arguments':json.dumps({'asset':'asset-001'})}} for i in range(7)]
        return {'choices':[{'message':{'role':'assistant','content':None,'tool_calls':tools},'finish_reason':'tool_calls'}],'usage':{'prompt_tokens':10,'completion_tokens':20}}
    monkeypatch.setattr(Runner,'_call',completion)
    r=Runner(s,p)
    result=wait_done(r,r.create({'model_ids':['m'],'context_sizes':[128]})['id'])['results'][0]
    assert result['status']=='fail'
    assert len(result['events'])==6
    assert result['error_detail']=='Tool action limit reached'
    assert result['error_context']['stage']=='tool_action_limit'
    assert result['error_context']['attempted_step']==7
    assert result['error_context']['operation']=='get_asset'
    assert len(result['calls'][0]['assistant_message']['tool_calls'])==7
