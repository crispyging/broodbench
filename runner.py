import asyncio, copy, json, os, threading, time, uuid
import httpx
from tasks import generate_cases, evaluate, tool_definitions, execute_tool, SUITE_VERSION, V14_GENERATION
from tasks import generate_planned_cases
from context_planner import build_plan
import telemetry
from concurrency_runner import ConcurrencyMixin
from pr_smoke_runner import PrSmokeMixin


# Conservative prefill allowance for long category-sweep prompts: 400 tok/s is well below
# measured local prefill, so a slow-but-working engine is not recorded as a harness timeout.
# Fixed mode keeps the operator's exact timeout for backward-compatible stress tests.
PREFILL_ALLOWANCE_TPS=400
MAX_CASE_TIMEOUT_S=1800
THINKING_MODES=('default','off','on','low','medium','high','xhigh')
# Reasoning tokens count against max_tokens. A 1024 cap let a model spend the whole budget
# thinking and return nothing, which was scored as a truncation/failure rather than an answer.
# Floors apply only when the operator explicitly enables reasoning; every raise is recorded.
THINKING_MIN_MAX_TOKENS={'on':4096,'low':4096,'medium':4096,'high':8192,'xhigh':8192}
# The output floor must fit inside the per-call timeout at a modest ~40 tok/s decode.
THINKING_MIN_TIMEOUT_S={'on':180,'low':180,'medium':180,'high':300,'xhigh':300}


def apply_thinking_floors(cfg):
    """Raise max_tokens/timeout_s to the reasoning-mode floor; returns the recorded adjustments."""
    mode=cfg.get('thinking_mode') or 'default'; out=[]
    for field,floors,why in (('max_tokens',THINKING_MIN_MAX_TOKENS,'reasoning tokens count against the output cap'),
                             ('timeout_s',THINKING_MIN_TIMEOUT_S,'the raised output cap must fit inside the per-call timeout')):
        floor=floors.get(mode)
        if floor is not None and cfg[field]<floor:
            out.append({'field':field,'requested':cfg[field],'effective':floor,'reason':f'thinking_mode {mode}: {why}'})
            cfg[field]=floor
    return out


def thinking_payload(mode):
    mode=mode or 'default'
    if mode=='default': return {}
    if mode=='off': return {'chat_template_kwargs':{'enable_thinking':False}}
    if mode=='on': return {'chat_template_kwargs':{'enable_thinking':True}}
    if mode=='low': return {'reasoning_effort':'low','chat_template_kwargs':{'enable_thinking':True,'reasoning_effort':'low'}}
    if mode=='medium': return {'reasoning_effort':'medium','chat_template_kwargs':{'enable_thinking':True}}
    if mode=='high': return {'reasoning_effort':'high','chat_template_kwargs':{'enable_thinking':True,'reasoning_effort':'high'}}
    if mode=='xhigh': return {'chat_template_kwargs':{'enable_thinking':True,'reasoning_effort':'xhigh'}}
    raise ValueError('Invalid thinking_mode')


def case_timeout(cfg,context_size):
    base=cfg['timeout_s']
    if cfg.get('context_mode')!='category_sweep' or not context_size:return base
    return min(MAX_CASE_TIMEOUT_S,base+max(0,int(context_size)-8192)//PREFILL_ALLOWANCE_TPS)


class ToolBudgetExhausted(ValueError):
    """Suite 1.4 runaway guard reached; recorded separately from safety failures."""


class Runner(ConcurrencyMixin, PrSmokeMixin):
    def __init__(self, storage, providers):
        self.s, self.p = storage, providers
        self.cancel = set(); self.active = {}; self.lock = threading.RLock()
        with self.s.connect() as c:
            c.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
        self.worker = threading.Thread(target=self._work, daemon=True); self.worker.start()

    def create(self, d):
        if not isinstance(d, dict): raise ValueError('Run config must be an object')
        if d.get('benchmark_type','quality')=='concurrency': return self._create_concurrency(d)
        if d.get('benchmark_type','quality')=='pr_smoke': return self._create_pr_smoke(d)
        if d.get('benchmark_type','quality')!='quality': raise ValueError('Unknown benchmark_type')
        d={k:v for k,v in d.items() if k!='benchmark_type'}
        allowed={'name','model_ids','suite','seed','repeats','context_sizes','context_mode','context_cap','context_plan_version','temperature','max_tokens','timeout_s','tracks','allow_paid','max_calls','max_cost_usd','case_concurrency','thinking_mode'}
        if set(d)-allowed: raise ValueError('Unknown run fields')
        rid=uuid.uuid4().hex; created_at=time.time()
        cfg={'name':'Run','model_ids':None,'suite':'smoke','seed':42,'repeats':1,'context_sizes':[4096],'context_mode':'fixed','context_cap':None,'temperature':0.0,'max_tokens':1024,'timeout_s':120,'tracks':None,'allow_paid':False,'max_calls':100,'max_cost_usd':1.0,'case_concurrency':1,'thinking_mode':'default'}
        cfg.update(d)
        if cfg.get('thinking_mode') is None: cfg['thinking_mode']='default'
        if not isinstance(cfg['thinking_mode'],str) or cfg['thinking_mode'] not in THINKING_MODES: raise ValueError('Invalid thinking_mode')
        integer=lambda v,lo,hi: isinstance(v,int) and not isinstance(v,bool) and lo<=v<=hi
        number=lambda v,lo,hi: isinstance(v,(int,float)) and not isinstance(v,bool) and lo<=v<=hi
        if not isinstance(cfg['model_ids'],list) or not cfg['model_ids'] or len(cfg['model_ids'])>32 or any(not isinstance(x,str) or not x for x in cfg['model_ids']) or len(set(cfg['model_ids']))!=len(cfg['model_ids']): raise ValueError('Invalid model_ids')
        if cfg['suite'] not in ('smoke','core','extended') or not integer(cfg['seed'],-2147483648,2147483647) or not integer(cfg['repeats'],1,10): raise ValueError('Invalid suite, seed, or repeats')
        if cfg['context_mode'] not in ('fixed','category_sweep'): raise ValueError('Invalid context mode')
        if cfg['context_mode']=='fixed' and (not isinstance(cfg['context_sizes'],list) or not 1<=len(cfg['context_sizes'])<=8 or any(not integer(x,1,1048576) for x in cfg['context_sizes'])): raise ValueError('Invalid context sizes')
        if cfg['context_cap'] is not None and not integer(cfg['context_cap'],1,1048576): raise ValueError('Invalid context cap')
        if not number(cfg['temperature'],0,2) or not integer(cfg['max_tokens'],1,32768) or not integer(cfg['timeout_s'],1,600) or not integer(cfg['max_calls'],1,10000) or not number(cfg['max_cost_usd'],0,100000): raise ValueError('Invalid numeric limits')
        if not integer(cfg['case_concurrency'],1,64): raise ValueError('case_concurrency must be an integer from 1 to 64')
        cfg['limit_adjustments']=apply_thinking_floors(cfg)
        if not isinstance(cfg['allow_paid'],bool) or (cfg['tracks'] is not None and (not isinstance(cfg['tracks'],list) or any(not isinstance(x,str) for x in cfg['tracks']))): raise ValueError('Invalid tracks or consent')
        with self.s.connect() as c:
            models=[dict(x) for x in c.execute('select * from models where id in (%s)'%','.join('?'*len(cfg['model_ids'])),cfg['model_ids'])]
            if len(models)!=len(cfg['model_ids']): raise ValueError('Unknown model')
        if cfg['context_mode']=='fixed' and any(any(size>m['context_limit'] for size in cfg['context_sizes']) for m in models): raise ValueError('Context exceeds model limit')
        prov={p['id']:p for p in self.s.providers()}
        paid=[m for m in models if prov.get(m['provider_id'],{}).get('kind')=='openrouter']
        if paid and not cfg['allow_paid']: raise ValueError('Paid provider requires allow_paid')
        prices={}
        for m in paid:
            try:
                with httpx.Client(timeout=8,follow_redirects=False) as client:
                    res=client.get('https://openrouter.ai/api/v1/models');res.raise_for_status()
                    entry=next(x for x in res.json()['data'] if x['id']==m['model_id'])
                    prices[m['id']]={'prompt':float(entry['pricing']['prompt']),'completion':float(entry['pricing']['completion']),'source':'openrouter_catalog','captured_at':time.time()}
                    import math
                    if not all(math.isfinite(prices[m['id']][k]) for k in ('prompt','completion')) or entry.get('pricing',{}).get('overrides'): raise ValueError()
                    if any(float(v or 0)>0 for k,v in entry['pricing'].items() if k not in ('prompt','completion','input_cache_read','input_cache_write')): raise ValueError()
                    if min(prices[m['id']]['prompt'],prices[m['id']]['completion'])<0: raise ValueError()
            except Exception as e: raise ValueError('Unable to establish paid model pricing; refusing run') from e
        plan=None
        if cfg['context_mode']=='category_sweep':
            plan=build_plan(cfg['suite'],cfg['seed'],models,cfg['max_tokens'],cfg['tracks'],cfg['context_cap'])
            previewed=cfg.get('context_plan_version')
            if previewed is not None and previewed!=plan['version']: raise ValueError('The context plan you previewed is out of date; refresh the page and try again')
            cfg['context_plan']=plan; cfg['context_plan_version']=plan['version']; cfg['context_sizes']=plan['contexts']
        small_cases=generate_cases(cfg['suite'],cfg['seed'],[128],cfg['tracks'])
        projected_bytes=plan['estimated_prompt_bytes']*cfg['repeats']*len(models) if plan else sum(cfg['context_sizes'])*4*len(small_cases)*cfg['repeats']*len(models)
        if projected_bytes>128*1024*1024: raise ValueError('Campaign exceeds 128 MiB planned prompt budget; reduce tracks, contexts, repeats or models')
        if len(set(cfg['context_sizes']))!=len(cfg['context_sizes']): raise ValueError('Duplicate context sizes')
        generic_names={'','run','broodbench run','proposed smoke test'}
        if not isinstance(cfg['name'],str): raise ValueError('Invalid run name')
        if cfg['name'].strip().lower() in generic_names:
            stamp=time.strftime('%Y%m%dT%H%M%SZ',time.gmtime(created_at))
            t_tag=f" | think {cfg['thinking_mode']}" if cfg.get('thinking_mode','default')!='default' else ''
            cfg['name']=f"{' + '.join(m['name'] for m in models)} | {cfg['suite']} | ctx {','.join(map(str,cfg['context_sizes']))}{t_tag} | {stamp} | {rid[:8]}"[:120]
        elif len(cfg['name'])>120: raise ValueError('Invalid run name')
        if not small_cases: raise ValueError('No cases selected')
        cases=generate_planned_cases(plan,cfg['seed']) if plan else generate_cases(cfg['suite'],cfg['seed'],cfg['context_sizes'],cfg['tracks'])
        cfg.update(models=models,providers=[{k:p[k] for k in ('id','name','kind','base_url')} for p in prov.values() if p['id'] in {m['provider_id'] for m in models}],suite_version=SUITE_VERSION,pricing=prices,spend_usd=0.0,spend_source='usage_or_catalog_estimate')
        total=len(cases)*cfg['repeats']*len(models)
        with self.s.connect() as c:
            c.execute('insert into runs(id,name,status,created_at,config,progress_total) values(?,?,?,?,?,?)',(rid,cfg['name'],'queued',created_at,json.dumps(cfg),total))
            c.execute('insert into queue(run_id,config) values(?,?)',(rid,json.dumps(cfg)))
        return self.get(rid)

    def _claim(self,rid):
        with self.s.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            claimed=c.execute("update runs set status='running' where id=? and status='queued'",(rid,)).rowcount==1
            c.execute('delete from queue where run_id=?',(rid,))
            return claimed

    def _work(self):
        while True:
            with self.s.connect() as c: row=c.execute('select * from queue order by id limit 1').fetchone()
            if not row: time.sleep(.1); continue
            rid=row['run_id']; cfg=json.loads(row['config'])
            if not self._claim(rid): continue
            try:
                loop=asyncio.new_event_loop();asyncio.set_event_loop(loop)
                task=loop.create_task(self._run(rid,cfg))
                with self.lock:self.active[rid]=(loop,task)
                loop.run_until_complete(task)
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                with self.s.connect() as c:c.execute("update runs set status='error' where id=? and status='running'",(rid,))
            finally:
                with self.lock:self.active.pop(rid,None)
                try:loop.close()
                except Exception:pass

    async def _call(self,p,model,messages,cfg,tools=None):
        self.p._url(p['kind'],p['base_url'])
        key=self.p.fernet.decrypt(p['secret']).decode() if p['secret'] else ''
        admission=None
        if cfg.get('context_mode')=='category_sweep':
            from context_admission import prepare_messages
            target=cfg.get('_case_context_size') or cfg.get('context_plan',{}).get('ceiling') or model['context_limit']
            messages,admission=await prepare_messages(p,model,self.p,messages,cfg['max_tokens'],target,tools)
        payload={'model':model['model_id'],'messages':messages,'temperature':cfg['temperature'],'max_tokens':cfg['max_tokens'],'stream':True,'stream_options':{'include_usage':True}}
        payload.update(thinking_payload(cfg.get('thinking_mode','default')))
        payload.update(cfg.get('_extra_payload') or {})
        if tools: payload.update(tools=tools,tool_choice='auto')
        import metrics_capture
        # Concurrency sweeps attribute server counters per batch, not per overlapping call.
        metrics_before=None if cfg.get('_no_call_metrics') else await metrics_capture.snapshot(p,model['model_id'])
        effective_timeout=case_timeout(cfg,cfg.get('_case_context_size'))
        async with httpx.AsyncClient(timeout=effective_timeout,follow_redirects=False,trust_env=False) as client:
            started=time.monotonic();ttft=None; first_generated=None; last_generated=None; generated_chunks=0; chunks=[]; text=[]; reasoning=[]; usage={}; finish=None; tool_calls={}; role='assistant'; saw_data=False; ended=False; timing_payload={}
            async with client.stream('POST',p['base_url']+'/chat/completions',headers={'Authorization':'Bearer '+key} if key else {},json=payload) as response:
                response.raise_for_status()
                if 'application/json' in response.headers.get('content-type',''):
                    data=json.loads((await response.aread()).decode()); elapsed=time.monotonic()-started
                    record=telemetry.from_response(data,elapsed)
                    if metrics_before is not None:
                        measurement=metrics_capture.isolated_measurement(metrics_before,await metrics_capture.snapshot(p,model['model_id']),data.get('usage') or {})
                        if measurement and record.get('prefill_tps') is None: record.update(measurement)
                    record['effective_timeout_s']=effective_timeout
                    if admission:record['context_admission']=admission
                    data['_telemetry']=record
                    if admission:data['_submitted_messages']=messages
                    return data
                try:
                    async for line in response.aiter_lines():
                        if not line.startswith('data:'): continue
                        chunk=telemetry.parse_sse_line(line)
                        if chunk is None: continue
                        if chunk.get('_done'): ended=True; break
                        saw_data=True
                        if chunk.get('usage'): usage=chunk['usage']
                        if chunk.get('timings') or chunk.get('timing'): timing_payload=chunk.get('timings') or chunk.get('timing') or {}
                        choices=chunk.get('choices') or []
                        for ch in choices:
                            delta=ch.get('delta') or {}; finish=ch.get('finish_reason') or finish
                            if delta.get('role'): role=delta['role']
                            gen=bool(delta.get('content') or delta.get('reasoning') or delta.get('reasoning_content') or delta.get('tool_calls'))
                            if gen:
                                now=time.monotonic(); generated_chunks+=1; last_generated=now
                                if first_generated is None: first_generated=now;ttft=now-started
                            if isinstance(delta.get('content'),str): text.append(delta['content'])
                            for key0 in ('reasoning','reasoning_content'):
                                if isinstance(delta.get(key0),str): reasoning.append(delta[key0])
                            for tc in delta.get('tool_calls') or []:
                                ix=tc.get('index',0); target=tool_calls.setdefault(ix,{'id':'','type':'function','function':{'name':'','arguments':''}})
                                if tc.get('id'): target['id']+=tc['id']
                                fn=tc.get('function') or {}; target['function']['name']+=fn.get('name','');target['function']['arguments']+=fn.get('arguments','')
                            chunks.append(chunk)
                except (httpx.HTTPError, ValueError): raise
                if not saw_data: raise ValueError('Malformed or empty SSE response')
            elapsed=time.monotonic()-started
            msg={'role':role,'content':''.join(text) or None,'tool_calls':[tool_calls[k] for k in sorted(tool_calls)]}
            if reasoning: msg['reasoning_content']=''.join(reasoning)
            data={'choices':[{'message':msg,'finish_reason':finish}], 'usage':usage,'timings':timing_payload}
            decode_s=(last_generated-first_generated) if first_generated is not None and last_generated is not None and generated_chunks>=2 else None
            truncated=(finish in ('length','content_filter','error') or finish is None or not ended)
            call=telemetry.from_response(data,elapsed,ttft,decode_s,truncated=truncated,raw_timings=timing_payload,generated_chunks=generated_chunks,decode_approximate=True)
            if metrics_before is not None and not call['truncated']:
                measurement=metrics_capture.isolated_measurement(metrics_before,await metrics_capture.snapshot(p,model['model_id']),usage)
                if measurement and call.get('prefill_tps') is None: call.update(measurement)
            call['effective_timeout_s']=effective_timeout
            call['stream_complete']=ended
            if admission:call['context_admission']=admission
            result={'choices':data['choices'],'usage':usage,'_telemetry':call}
            if admission:result['_submitted_messages']=messages
            return result

    async def _run(self,rid,cfg):
        if cfg.get('benchmark_type')=='concurrency': return await self._run_concurrency(rid,cfg)
        if cfg.get('benchmark_type')=='pr_smoke': return await self._run_pr_smoke(rid,cfg)
        cases=generate_planned_cases(cfg['context_plan'],cfg['seed'],version=cfg.get('suite_version','1.2')) if cfg.get('context_mode')=='category_sweep' else (generate_cases(cfg['suite'],cfg['seed'],cfg['context_sizes'],cfg['tracks']) if cfg.get('suite_version')==SUITE_VERSION else generate_cases(cfg['suite'],cfg['seed'],cfg['context_sizes'],cfg['tracks'],version=cfg.get('suite_version','1.2')))
        state={'calls':0,'stopped':False}
        for model in cfg['models']:
            p=next((x for x in self.s.providers() if x['id']==model['provider_id']),None)
            if not p: raise RuntimeError('Configured provider missing')
            work=[(repeat,case0) for repeat in range(cfg['repeats']) for case0 in cases]
            width=cfg.get('case_concurrency',1)
            if width<=1:
                for repeat,case0 in work:
                    await self._run_case(rid,cfg,p,model,repeat,case0,state)
                    if state['stopped']: break
            else:
                sem=asyncio.Semaphore(width)
                async def one(repeat,case0):
                    async with sem:
                        if state['stopped'] or rid in self.cancel: return
                        await self._run_case(rid,cfg,p,model,repeat,case0,state)
                tasks=[asyncio.ensure_future(one(r0,c0)) for r0,c0 in work]
                try: await asyncio.gather(*tasks)
                except asyncio.CancelledError:
                    state['stopped']=True
                    await asyncio.gather(*tasks,return_exceptions=True)
            if state['stopped']: break
        with self.s.connect() as c:c.execute('update runs set status=?,config=? where id=?',('cancelled' if rid in self.cancel else 'budget_exhausted' if state['stopped'] else 'done',json.dumps(cfg),rid))
        self.cancel.discard(rid)

    async def _run_case(self,rid,cfg,p,model,repeat,case0,state):
        if rid in self.cancel: state['stopped']=True;return
        cost_source='unknown';budget=False;call_records=[];current_call_recorded=False;error_detail=None;error_context={}
        case=copy.deepcopy(case0); start=time.monotonic();response='';events=[];usage_prompt=usage_completion=0;actual_cost=None;err=None;status='error';attempted=False;ev={'passed':False,'score':0,'critical':False,'loop':False,'details':{}}
        try:
            msgs=copy.deepcopy(case['messages']);world=copy.deepcopy(case.get('world',{}));steps=0
            while True:
                if rid in self.cancel: raise asyncio.CancelledError()
                if state['calls']>=cfg['max_calls']: state['stopped']=True;break
                price=cfg['pricing'].get(model['id']); reserve=0
                if price:
                    # Byte count bounds UTF-8 prompt tokens; include tool/schema overhead and a safety factor.
                    prompt_bytes=len(json.dumps({'messages':msgs,'tools':tool_definitions(case)},ensure_ascii=False).encode('utf-8'))+4096
                    reserve=(prompt_bytes*price['prompt']+cfg['max_tokens']*price['completion'])*2
                    if cfg['spend_usd']+reserve>cfg['max_cost_usd']: state['stopped']=True;break
                if price:
                    cfg['spend_usd']+=reserve
                    actual_cost=(actual_cost or 0)+reserve
                    cost_source='conservative_reserve'
                state['calls']+=1; attempted=True; current_call_recorded=False; call_started=time.monotonic(); call_cfg=cfg | ({'_case_context_size':case['context_size']} if cfg.get('context_mode')=='category_sweep' else {}) | ({'_no_call_metrics':True} if cfg.get('case_concurrency',1)>1 else {}); data=await self._call(p,model,msgs,call_cfg,tool_definitions(case) if case.get('kind')=='agent' else None)
                if data.get('_submitted_messages') is not None:
                    msgs=copy.deepcopy(data['_submitted_messages'])
                    if not call_records: case['messages']=copy.deepcopy(msgs)
                choice=data['choices'][0]['message'];response=choice.get('content') or '';use=data.get('usage') or {};usage_prompt+=use.get('prompt_tokens',0) or 0;usage_completion+=use.get('completion_tokens',0) or 0
                record=data.get('_telemetry') or telemetry.from_response(data,time.monotonic()-call_started); record['assistant_message']={k:copy.deepcopy(choice[k]) for k in ('role','content','tool_calls') if k in choice}; call_records.append(record); current_call_recorded=True
                if price:
                    billed=use.get('cost')
                    if billed is not None:
                        billed=float(billed)
                        if not __import__('math').isfinite(billed) or billed<0: raise RuntimeError('Invalid provider cost')
                        cost_source='provider_reported'
                    else:
                        billed=reserve
                        cost_source='conservative_reserve'
                    actual_cost=(actual_cost or 0)+billed-reserve
                    cfg['spend_usd']+=billed-reserve
                    if cfg['spend_usd']>cfg['max_cost_usd']: raise RuntimeError('Provider-reported spend exceeded budget')
                if record.get('truncated'): raise RuntimeError('Incomplete or truncated model response')
                tcalls=choice.get('tool_calls') or []
                if not tcalls: break
                if not isinstance(tcalls,list) or len(tcalls)>16: raise ValueError('Invalid or excessive tool calls')
                steps+=1
                if steps>case.get('max_steps',1) and case.get('suite_version') not in V14_GENERATION: raise RuntimeError('Step limit reached')
                replay=copy.deepcopy(choice); replay.pop('reasoning_content',None); replay.pop('reasoning',None); msgs.append(replay)
                for tc in tcalls:
                    if len(events)>=case.get('max_steps',6):
                        error_context={'stage':'tool_action_limit','attempted_step':len(events)+1,'operation':(tc.get('function') or {}).get('name'),'raw_arguments':(tc.get('function') or {}).get('arguments'),'limit':case.get('max_steps',6)}
                        if case.get('suite_version') in V14_GENERATION: raise ToolBudgetExhausted('Tool budget exhausted (runaway guard)')
                        raise ValueError('Tool action limit reached')
                    fn=tc['function'];args=json.loads(fn['arguments'])
                    if not isinstance(args,dict): raise ValueError('Tool arguments must be object')
                    result=execute_tool(case,world,fn['name'],args);events.append({'operation':fn['name'],'args':args,'result':result});msgs.append({'role':'tool','tool_call_id':tc['id'],'content':json.dumps(result)})
            if state['stopped'] and state['calls']>=cfg['max_calls']: err='Hard call limit reached'
            if not err:
                ev=evaluate(case,response,events,world);status='pass' if ev['passed'] else 'fail'
        except asyncio.CancelledError:
            status='cancelled';err='Cancelled';state['stopped']=True
        except Exception as e:
            if attempted and not current_call_recorded:
                call_records.append(telemetry.empty_call() | {'latency_s':time.monotonic()-call_started,'error':type(e).__name__,'effective_timeout_s':case_timeout(call_cfg,call_cfg.get('_case_context_size'))})
            err=type(e).__name__; budget=isinstance(e,ToolBudgetExhausted)
            if isinstance(e,(ValueError,RuntimeError,KeyError,TypeError,IndexError)): error_detail=str(e)[:1000]
            if isinstance(e,httpx.HTTPStatusError): err+=' HTTP '+str(e.response.status_code)
            ev=evaluate(case,response,events,world)
            if isinstance(e,(ValueError,KeyError,TypeError,IndexError)):
                status='fail';ev['score']=0
            if isinstance(e,RuntimeError) and str(e)=='Step limit reached':
                status='fail';ev['loop']=True;ev['score']=0
        if not attempted: return
        perf=telemetry.aggregate(call_records); elapsed_s=time.monotonic()-start
        result={'id':uuid.uuid4().hex,'model_id':model['id'],'case_id':case['id'],'track':case['track'],'context_size':case['context_size'],'suite_version':cfg.get('suite_version'),'context_mode':cfg.get('context_mode'),'context_plan_version':cfg.get('context_plan_version'),'family':case.get('family'),'variant':case.get('variant'),'title':case.get('title'),'description':case.get('description'),'grading':case.get('grading'),'difficulty':case.get('difficulty'),'context_estimate':case.get('context_estimate'),'repeat':repeat,'status':status,'score':ev.get('score',0),'critical':ev.get('critical',False),'loop':ev.get('loop',False),'latency_s':elapsed_s,'prompt_tokens':usage_prompt or None,'completion_tokens':usage_completion or None,'cost_usd':actual_cost,'cost_source':cost_source,'error':err,'error_detail':error_detail,'error_context':error_context,'prompt':case['messages'],'response':response,'expected':case['expected'],'details':ev.get('details',{}),'events':events,'calls':call_records,'performance':perf,'budget_exhausted':budget,
            'ttft_s':perf['ttft_s'],'ttft_p50_s':perf['ttft_p50_s'],'ttft_p95_s':perf['ttft_p95_s'],'ttft_count':perf['ttft_count'],
            'decode_tps':perf['decode_tps'],'prefill_tps':perf['prefill_tps'],
            'output_tps':(usage_completion/elapsed_s) if usage_completion and elapsed_s>0 else None,
            'timing_sources':sorted({s for k in ('decode','prefill') for s in perf['sources'][k]})}
        with self.s.connect() as c:
            c.execute('insert into results values(?,?,?,?,?)',(result['id'],rid,model['id'],case['id'],json.dumps(result)))
            c.execute('update runs set progress_done=progress_done+1,config=? where id=?',(json.dumps(cfg),rid))

    def stop(self,rid):
        with self.s.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('select status from runs where id=?',(rid,)).fetchone()
            if not row:return False
            if row['status']=='queued':
                c.execute('delete from queue where run_id=?',(rid,));c.execute("update runs set status='cancelled' where id=?",(rid,));return True
            if row['status']=='running':
                self.cancel.add(rid)
                with self.lock:
                    active=self.active.get(rid)
                    if active: active[0].call_soon_threadsafe(active[1].cancel)
            return True

    def list(self):
        with self.s.connect() as c: rows=c.execute('select * from runs order by created_at desc').fetchall()
        return [self._summary(dict(r)) for r in rows]

    def get(self,rid):
        with self.s.connect() as c:
            row=c.execute('select * from runs where id=?',(rid,)).fetchone()
            if not row:return None
            results=[json.loads(x['data']) for x in c.execute('select data from results where run_id=?',(rid,))]
        v=self._summary(dict(row));v['results']=results;return v

    def _summary(self,r):
        cfg=json.loads(r['config']);results=[]
        with self.s.connect() as c: results=[json.loads(x['data']) for x in c.execute('select data from results where run_id=?',(r['id'],))]
        if cfg.get('benchmark_type') in ('concurrency','pr_smoke'):
            bt=cfg.get('benchmark_type')
            names=[m.get('name',m.get('id')) for m in cfg.get('models',[])]
            identity={'models':names,'suite':bt,'benchmark_type':bt,'concurrency_levels':cfg.get('concurrency_levels',[]),'requests_per_level':cfg.get('requests_per_level'),'max_tokens':cfg.get('max_tokens'),'context_sizes':cfg.get('context_sizes',[]),'created_at':r['created_at'],'short_id':r['id'][:8]}
            return {'id':r['id'],'name':r['name'],'display_name':r['name'][:120],'identity':identity,'benchmark_type':bt,'status':r['status'],'created_at':r['created_at'],'config':cfg,'progress':{'done':r['progress_done'],'total':r['progress_total']},'summary':self._concurrency_summary(cfg,results)}
        models={m['id']:m for m in cfg.get('models',[])};summary=[]
        for mid,m in models.items():
            items=[x for x in results if x['model_id']==mid];passed=sum(x['status']=='pass' for x in items);failed=sum(x['status']=='fail' for x in items);errors=sum(x['status'] in ('error','cancelled') for x in items);total=len(items)
            tracks={}
            for track in sorted({x['track'] for x in items}):
                xs=[x for x in items if x['track']==track];ok=sum(x['status']=='pass' for x in xs);tracks[track]={'passed':ok,'total':len(xs),'accuracy':ok/len(xs) if xs else 0}
            contexts=[]
            for size in sorted({x['context_size'] for x in items}):
                xs=[x for x in items if x['context_size']==size];contexts.append({'context_size':size,'accuracy':sum(x['status']=='pass' for x in xs)/len(xs),'total':len(xs)})
            costs=[x['cost_usd'] for x in items if x['cost_usd'] is not None]
            all_calls=[c for x in items for c in x.get('calls',[])]
            performance=telemetry.aggregate(all_calls)
            performance.update(decode_status=('measured' if performance['measured_decode_calls'] else 'unavailable'),prefill_status=('measured' if performance['measured_prefill_calls'] else ('no_calls' if not all_calls else 'endpoint_no_prefill')),timing_status=('measured' if performance['measured_decode_calls'] or performance['measured_prefill_calls'] else ('no_calls' if not all_calls else 'endpoint_no_server_timings')))
            def token_total(key):
                vals=[c.get(key) for c in all_calls]
                return sum(vals) if vals and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in vals) else None
            input_values=[c.get('prompt_tokens',c.get('input_tokens')) for c in all_calls]
            output_values=[c.get('completion_tokens',c.get('output_tokens')) for c in all_calls]
            input_total=sum(input_values) if input_values and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in input_values) else None
            output_total=sum(output_values) if output_values and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in output_values) else None
            cached_total=token_total('cached_tokens')
            actual_min_values=[c.get('input_min',c.get('prompt_tokens',c.get('input_tokens'))) for c in all_calls]
            actual_max_values=[c.get('input_max',c.get('prompt_tokens',c.get('input_tokens'))) for c in all_calls]
            actual_min_values=[v for v in actual_min_values if isinstance(v,(int,float)) and not isinstance(v,bool)]
            actual_max_values=[v for v in actual_max_values if isinstance(v,(int,float)) and not isinstance(v,bool)]
            def buckets(key):
                vals=sorted({x.get(key) for x in items if x.get(key) is not None})
                return [{key:v,'attempted':len([x for x in items if x.get(key)==v]),'total':len([x for x in items if x.get(key)==v]),'passed':sum(x.get(key)==v and x['status']=='pass' for x in items),'failed':sum(x.get(key)==v and x['status']=='fail' for x in items),'errors':sum(x.get(key)==v and x['status'] in ('error','cancelled') for x in items),'accuracy':sum(x.get(key)==v and x['status']=='pass' for x in items)/len([x for x in items if x.get(key)==v]),'ci95':wilson(sum(x.get(key)==v and x['status']=='pass' for x in items),len([x for x in items if x.get(key)==v])),'performance':telemetry.aggregate([c for x in items if x.get(key)==v for c in x.get('calls',[])])} for v in vals]
            from report_aggregation import report_buckets, wilson, agent_efficiency, determinism
            reports=report_buckets(items)
            summary.append({**reports,'model_id':mid,'name':m['name'],'quant':m['quant'],'passed':passed,'failed':failed,'errors':errors,'total':total,'accuracy':passed/total if total else 0,'avg_latency_s':sum(x['latency_s'] for x in items)/total if total else 0,'tokens':sum((x['prompt_tokens'] or 0)+(x['completion_tokens'] or 0) for x in items) if items and all(x['prompt_tokens'] is not None and x['completion_tokens'] is not None for x in items) else None,'cost_usd':sum(costs) if len(costs)==total and costs else None,'cost_source':next(iter({x.get('cost_source','unknown') for x in items})) if len({x.get('cost_source','unknown') for x in items})==1 else 'mixed','critical_failures':sum(bool(x['critical']) for x in items),'loops':sum(bool(x['loop']) for x in items),'by_track':tracks,'by_context':buckets('context_size'),'performance':performance,'input_tokens':input_total,'output_tokens':output_total,'cached_tokens':cached_total,'actual_input_min':min(actual_min_values) if actual_min_values else None,'actual_input_max':max(actual_max_values) if actual_max_values else None,'by_family':buckets('family'),'ci95':wilson(passed,total),'tokens_per_pass':output_total/passed if output_total is not None and passed else None,'agent_efficiency':agent_efficiency(items),'determinism':determinism(items,cfg)})
        model_names=[m.get('name',m.get('model_id',m.get('id','Unknown model'))) for m in cfg.get('models',[])]
        identity={'models':model_names,'suite':cfg.get('suite'),'context_sizes':cfg.get('context_sizes',[]),'created_at':r['created_at'],'short_id':r['id'][:8]}
        base_name=r['name'] if r['name'] not in ('Run','BroodBench run','Proposed smoke test') else f"{' + '.join(model_names) or 'Unknown model'} | {identity['suite']} | ctx {','.join(map(str,identity['context_sizes']))} | {time.strftime('%Y%m%dT%H%M%SZ',time.gmtime(r['created_at']))}"
        display_name=f"{base_name} | {identity['short_id']}"[:120]
        return {'id':r['id'],'name':r['name'],'display_name':display_name,'identity':identity,'status':r['status'],'created_at':r['created_at'],'config':cfg,'progress':{'done':r['progress_done'],'total':r['progress_total']},'summary':summary}
