import asyncio,json
from context_admission import prepare_messages,ContextAdmissionError


class Providers:
    class F:
        def decrypt(self,x):return b''
    fernet=F()


def test_tokenizer_admission_removes_only_distractors_and_preserves_evidence():
    messages=[{'role':'system','content':'Use the evidence.'},{'role':'user','content':'FACT: asset-7 is at node-3.\n'+''.join(f'Archived record {i:06d}: queue-1234 sample=123456 status=nominal.\n' for i in range(100))+'Return the exact node.'}]
    async def measure(*args):return {'count':len(json.dumps(args[-2]))//2,'max_model_len':8192}
    actual,info=asyncio.run(prepare_messages({'kind':'openai','base_url':'http://127.0.0.1/v1'},{'model_id':'fixture','context_limit':8192},Providers(),messages,512,1024,measure=measure))
    assert 'FACT: asset-7 is at node-3.' in actual[-1]['content']
    assert 'Return the exact node.' in actual[-1]['content']
    assert messages[-1]['content']!=actual[-1]['content']
    assert info['actual_prompt_tokens']<=1024
    assert info['removed_distractor_records']>0
    assert info['count_source']=='serving_tokenizer'


def test_never_truncates_required_evidence_when_it_cannot_fit():
    async def measure(*args):return {'count':9999,'max_model_len':2048}
    import pytest
    with pytest.raises(ContextAdmissionError):
        asyncio.run(prepare_messages({'kind':'openai'},{'model_id':'fixture','context_limit':8192},Providers(),[{'role':'user','content':'Required evidence with no distractors.'}],512,1024,measure=measure))


def test_server_limit_can_be_lower_than_manual_registry_override():
    async def measure(*args):return {'count':100,'max_model_len':2048}
    _,info=asyncio.run(prepare_messages({'kind':'openai'},{'model_id':'fixture','context_limit':262144},Providers(),[{'role':'user','content':'fact'}],512,131072,measure=measure))
    assert info['admitted_prompt_budget']==1024
    assert info['engine_context_limit']==2048

def test_real_http_category_run_persists_tokenizer_admitted_prompts(tmp_path):
    import threading,re
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from runner import Runner
    from test_runner import setup,wait_done
    class H(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            count=len(json.dumps(data['messages']))//2+16
            if self.path=='/tokenize':result={'count':count,'max_model_len':32768}
            else:
                text=data['messages'][-1]['content']
                found=re.search(r'Inventory record: ID-\d+ is assigned to (node-\d+)',text) or re.search(r'Incident identifier is (ID-\d+)',text)
                result={'choices':[{'message':{'role':'assistant','content':found[1]},'finish_reason':'stop'}],'usage':{'prompt_tokens':count,'completion_tokens':1}}
            raw=json.dumps(result).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),H);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        storage,providers=setup(tmp_path,f'http://127.0.0.1:{server.server_port}')
        runner=Runner(storage,providers)
        run=runner.create({'model_ids':['m'],'suite':'smoke','context_mode':'category_sweep','context_cap':8192,'tracks':['recall'],'max_tokens':32})
        result=wait_done(runner,run['id'])
        assert result['progress']=={'done':6,'total':6}
        assert all(x['status']=='pass' for x in result['results']),result['results']
        for case in result['results']:
            info=case['calls'][0]['context_admission']
            assert info['count_source']=='serving_tokenizer'
            assert info['actual_prompt_tokens']<=case['context_size']
            assert len(json.dumps(case['prompt']))//2+16==info['actual_prompt_tokens']
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)

