"""Controlled vLLM metric fixtures, not measured model performance."""
import asyncio
import pytest
from metrics_capture import parse_snapshot, isolated_measurement, snapshot


def metrics(requests=10, prompt=1000, generated=100, seconds=2, computed=800, running=0, start=123):
    values={'request_success_total':requests,'num_requests_running':running,'num_requests_waiting':0,
            'request_prompt_tokens_sum':prompt,'request_generation_tokens_sum':generated,
            'request_prefill_time_seconds_sum':seconds,'request_decode_time_seconds_sum':4,
            'request_prefill_kv_computed_tokens_sum':computed}
    for n in ('request_prompt_tokens','request_generation_tokens','request_prefill_time_seconds','request_decode_time_seconds','request_prefill_kv_computed_tokens'):
        values[n+'_count']=requests
    return 'process_start_time_seconds '+str(start)+'\n'+'\n'.join('vllm:'+k+'{engine="0",model_name="fixture"} '+str(v) for k,v in values.items())


def test_isolated_metrics_use_only_computed_prompt_tokens():
    before=parse_snapshot(metrics(), 'fixture')
    after=parse_snapshot(metrics(requests=11,prompt=1100,generated=110,seconds=2.5,computed=820), 'fixture')
    result=isolated_measurement(before,after,{'prompt_tokens':100,'completion_tokens':10})
    assert result['prefill_tps']==40
    assert result['evaluated_prompt_tokens']==20
    assert result['cached_tokens']==80
    assert result['prefill_source']=='vllm_isolated_metrics'
    assert result['raw_metrics_delta']['request_prefill_time_seconds_sum']==.5


@pytest.mark.parametrize('change',[{'requests':12},{'running':1},{'start':124},{'prompt':1200},{'generated':120}])
def test_overlap_restart_or_unmatched_usage_refuses_attribution(change):
    args=dict(requests=11,prompt=1100,generated=110,seconds=2.5,computed=820)
    args.update(change)
    assert isolated_measurement(parse_snapshot(metrics(),'fixture'),parse_snapshot(metrics(**args),'fixture'),{'prompt_tokens':100,'completion_tokens':10}) is None


def test_missing_and_wrong_model_are_unavailable():
    assert parse_snapshot(metrics(),'other') is None
    assert isolated_measurement(None,None,{}) is None


def test_snapshot_rejects_paid_without_network():
    assert asyncio.run(snapshot({'kind':'openrouter','base_url':'https://openrouter.ai/api/v1'},'fixture')) is None

def test_runner_collects_prefill_from_isolated_http_metrics(tmp_path):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from test_runner import setup
    from runner import Runner
    class H(BaseHTTPRequestHandler):
        completed=False
        def log_message(self,*args): pass
        def do_GET(self):
            data=metrics(requests=11,prompt=1100,generated=110,seconds=2.5,computed=820) if self.completed else metrics()
            self.send_response(200);self.end_headers();self.wfile.write(data.encode())
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
            chunk={'choices':[{'delta':{'content':'fixture'},'finish_reason':'stop'}],'usage':{'prompt_tokens':100,'completion_tokens':10}}
            type(self).completed=True
            self.wfile.write(('data: '+json.dumps(chunk)+'\n\ndata: [DONE]\n\n').encode())
    server=ThreadingHTTPServer(('127.0.0.1',0),H);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        storage,providers=setup(tmp_path,f'http://127.0.0.1:{server.server_port}')
        runner=Runner(storage,providers)
        provider=storage.providers()[0]
        data=asyncio.run(runner._call(provider,{'model_id':'fixture'},[{'role':'user','content':'fixture'}],{'temperature':0,'max_tokens':10,'timeout_s':10}))
        assert data['_telemetry']['prefill_tps']==40
        assert data['_telemetry']['prompt_tokens']==100
        assert data['_telemetry']['evaluated_prompt_tokens']==20
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)

