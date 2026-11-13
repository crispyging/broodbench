import json, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
import telemetry
from test_runner import setup, cases, wait_done
from runner import Runner


def test_sse_decoder_and_server_timings():
    assert telemetry.parse_sse_line('data: [DONE]') == {'_done': True}
    c=telemetry.from_response({'usage':{'prompt_tokens':20,'completion_tokens':3,'prompt_tokens_details':{'cached_tokens':4}},'timings':{'prompt_n':16,'prompt_ms':8,'predicted_n':3,'predicted_ms':60},'choices':[{'finish_reason':'stop'}]},.2,.04)
    assert c['prefill_tps']==2000 and c['decode_tps']==50 and c['cached_tokens']==4
    assert c['prompt_tokens']==20 and c['evaluated_prompt_tokens']==16 and c['timing_source']=='server_timings'


def test_aggregation_weighted_and_old_calls():
    cs=[dict(decode_tps=10,decode_source='server_timings',completion_tokens=10,decode_seconds=1,prefill_tps=5,prefill_source='server_timings',prompt_tokens=5,prefill_seconds=1),dict(decode_tps=20,decode_source='server_timings',completion_tokens=20,decode_seconds=2,prefill_tps=10,prefill_source='server_timings',prompt_tokens=20,prefill_seconds=2)]
    a=telemetry.aggregate(cs);assert a['decode_tps']==10 and a['prefill_tps']==25/3
    assert telemetry.aggregate([])['measured_decode_calls']==0


def test_real_http_sse_stream_and_aggregation(tmp_path, monkeypatch):
    class H(BaseHTTPRequestHandler):
        def log_message(self,*a): pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            body='data: '+json.dumps({'choices':[{'delta':{'role':'assistant'},'finish_reason':None} ]})+'\n\n'
            body+='data: '+json.dumps({'choices':[{'delta':{'content':'value','reasoning_content':'hidden'},'finish_reason':None}]})+'\n\n'
            body+='data: '+json.dumps({'choices':[{'delta':{},'finish_reason':'stop'}], 'usage':{'prompt_tokens':7,'completion_tokens':1,'prompt_tokens_details':{'cached_tokens':2},'prompt_n':5,'prompt_ms':10},'timings':{'prompt_n':5,'prompt_ms':10}})+'\n\n'
            body+='data: [DONE]\n\n'; raw=body.encode();self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers();self.wfile.write(raw)
    srv=ThreadingHTTPServer(('127.0.0.1',0),H);threading.Thread(target=srv.serve_forever,daemon=True).start()
    try:
        import runner as mod
        fixture_case=dict(cases()[0],family='fixture-family')
        monkeypatch.setattr(mod,'generate_cases',lambda *a:[fixture_case])
        s,p=setup(tmp_path,f'http://127.0.0.1:{srv.server_port}');r=Runner(s,p)
        result=wait_done(r,r.create({'model_ids':['m'],'context_sizes':[128],'max_tokens':8})['id'])
        call=result['results'][0]['calls'][0]
        assert call['finish_reason']=='stop' and call['ttft_s'] is not None and call['prompt_tokens']==7
        assert call['cached_tokens']==2 and call['prompt_tokens']==7 and call['evaluated_prompt_tokens']==5
        assert call['prefill_tps']==500 and call['decode_tps'] is None
        case=result['results'][0]
        assert case['response']=='value' and case['calls'][0]['raw_timings']=={'prompt_n':5,'prompt_ms':10}
        assert case['calls'][0]['completion_tokens']==1
        assert result['summary'][0]['performance']['calls']==1
        assert result['summary'][0]['performance']['ttft_count']==1
        assert result['summary'][0]['by_family'][0]['attempted']==1
    finally: srv.shutdown();srv.server_close()


def test_client_decode_requires_multiple_generated_chunks_and_uses_matching_interval():
    one=telemetry.from_response({'usage':{'completion_tokens':100}},2,.1,1,generated_chunks=1)
    assert one['decode_tps'] is None
    many=telemetry.from_response({'usage':{'completion_tokens':11}},2,.1,.5,generated_chunks=3,decode_approximate=True)
    assert many['decode_tps']==20 and many['decode_approximate']
    assert telemetry.aggregate([many])['decode_tps']==20

def test_server_timing_preserves_full_prompt_and_evaluated_count():
    c=telemetry.from_response({'usage':{'prompt_tokens':20,'completion_tokens':3,'prompt_tokens_details':{'cached_tokens':4}},'timings':{'prompt_n':16,'prompt_ms':8}},.2)
    assert c['prompt_tokens']==20 and c['evaluated_prompt_tokens']==16 and c['prefill_tps']==2000

def test_ttft_aggregate_and_decode_seconds_even_for_all_calls():
    c=telemetry.aggregate([{'ttft_s':.2,'decode_source':'client_observed_estimate','decode_seconds':.4,'completion_tokens':4}])
    assert c['ttft_s']==.2 and c['ttft_count']==1 and c['decode_seconds']==.4
