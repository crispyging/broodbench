import asyncio,json,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from runner import Runner,case_timeout
from test_runner import setup


def test_long_sweep_cases_get_prefill_allowance_but_short_and_fixed_do_not():
    assert case_timeout({'timeout_s':120},262144)==120
    sweep={'timeout_s':120,'context_mode':'category_sweep'}
    assert case_timeout(sweep,2048)==120
    long=case_timeout(sweep,258048)
    assert long==120+(258048-8192)//400
    assert case_timeout(sweep,10**7)==1800


def test_effective_timeout_is_applied_and_recorded(tmp_path):
    class H(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            if self.path=='/tokenize':body={'count':10,'max_model_len':300000}
            else:body={'choices':[{'message':{'role':'assistant','content':'x'},'finish_reason':'stop'}],'usage':{'prompt_tokens':10,'completion_tokens':1}}
            raw=json.dumps(body).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),H);t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
    try:
        s,p=setup(tmp_path,f'http://127.0.0.1:{server.server_port}')
        r=Runner(s,p)
        cfg={'temperature':0,'max_tokens':8,'timeout_s':5,'context_mode':'category_sweep','_case_context_size':200000}
        data=asyncio.run(r._call(s.providers()[0],{'model_id':'fixture','context_limit':300000},[{'role':'user','content':'x'}],cfg))
        assert data['_telemetry']['effective_timeout_s']==case_timeout(cfg,200000)
    finally:
        server.shutdown();server.server_close();t.join(timeout=2)
