import os, secrets, hmac, json, csv, io, time
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException, Response, Depends
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from diagnostics import analyze_result
from providers import ProviderService, ProviderError
from storage import Storage

DATA=os.environ.get('BROODBENCH_DATA','/data'); Path(DATA).mkdir(parents=True,exist_ok=True)
TOKEN=os.environ.get('BROODBENCH_ADMIN_TOKEN')
if not TOKEN:
    tokenfile=Path(DATA)/'admin.token'
    if tokenfile.exists(): TOKEN=tokenfile.read_text().strip()
    else:
        TOKEN=secrets.token_urlsafe(32); fd=os.open(tokenfile,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as f:f.write(TOKEN+'\n')
store=Storage(DATA); providers=ProviderService(store); app=FastAPI()

# Explicit opt-in for trusted private deployments; authentication stays on by default.
DISABLE_AUTH=os.environ.get('BROODBENCH_DISABLE_AUTH')=='1'

def authorized(request):
    if DISABLE_AUTH: return True
    cookie=request.cookies.get('broodbench_session','')
    bearer=request.headers.get('authorization','')
    return (bool(cookie) and hmac.compare_digest(cookie,TOKEN)) or (bearer.startswith('Bearer ') and hmac.compare_digest(bearer[7:],TOKEN))
async def auth(request:Request):
    if request.url.path!='/api/health' and not authorized(request): raise HTTPException(401,'Authentication required')
@app.middleware('http')
async def security_mw(request, call_next):
    if request.method in ('POST','PUT','PATCH') and request.headers.get('content-length'):
        try:
            if int(request.headers['content-length']) > 1048576: return JSONResponse({'detail':'Request too large'},413)
        except ValueError: return JSONResponse({'detail':'Invalid content length'},400)
    if request.method in ('POST','PUT','PATCH','DELETE'):
        limit=4096 if request.url.path=='/login' else 1048576
        body=bytearray()
        async for chunk in request.stream():
            if len(body)+len(chunk)>limit: return JSONResponse({'detail':'Request too large'},413)
            body.extend(chunk)
        request._body=bytes(body)
    response=await auth_mw(request, call_next)
    response.headers['X-Content-Type-Options']='nosniff'; response.headers['X-Frame-Options']='DENY'; response.headers['Referrer-Policy']='no-referrer'; response.headers['Content-Security-Policy']="default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response
async def auth_mw(request,call_next):
    if request.url.path.startswith('/api/') and request.url.path!='/api/health' and not authorized(request): return JSONResponse({'detail':'Authentication required'},401)
    if request.method in ('POST','PUT','PATCH','DELETE'):
        from urllib.parse import urlsplit
        origin=request.headers.get('origin'); host=request.headers.get('host','')
        if origin and (urlsplit(origin).netloc!=host or urlsplit(origin).scheme not in ('http','https')): return JSONResponse({'detail':'Cross-origin mutation denied'},403)
        if request.headers.get('sec-fetch-site') in ('cross-site','none'): return JSONResponse({'detail':'Cross-origin mutation denied'},403)
    return await call_next(request)
@app.get('/api/health')
def health():return {'status':'ok','version':'0.1.0'}
@app.get('/')
def root(request:Request):
    if not authorized(request): return RedirectResponse('/login',303)
    return FileResponse(Path(__file__).parent/'static'/'index.html')
@app.get('/static/{path:path}')
def static_asset(path, request:Request):
    if not authorized(request): raise HTTPException(401,'Authentication required')
    base=(Path(__file__).parent/'static').resolve(); target=(base/path).resolve()
    if base not in target.parents or not target.is_file(): raise HTTPException(404,'Not found')
    return FileResponse(target)
@app.get('/login')
def login_form():
    if DISABLE_AUTH: return RedirectResponse('/',303)
    from fastapi.responses import HTMLResponse
    return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width"><title>BroodBench login</title><form method="post"><label>Admin token <input name="token" type="password" required autocomplete="current-password"></label><button>Sign in</button></form>')
@app.post('/login')
async def login(request:Request):
    origin=request.headers.get('origin')
    if origin:
        from urllib.parse import urlsplit
        if urlsplit(origin).netloc!=request.headers.get('host') or urlsplit(origin).scheme not in ('http','https'): return JSONResponse({'detail':'Cross-origin mutation denied'},403)
    if int(request.headers.get('content-length','0') or 0)>4096: return JSONResponse({'detail':'Request too large'},413)
    from urllib.parse import parse_qs
    form=parse_qs((await request.body()).decode('utf-8',errors='replace')); value=form.get('token',[''])[0]
    if not hmac.compare_digest(value,TOKEN): return JSONResponse({'detail':'Invalid token'},401)
    r=RedirectResponse('/',303);r.set_cookie('broodbench_session',TOKEN,httponly=True,samesite='strict',secure=request.url.scheme=='https',path='/');return r
@app.get('/api/providers')
def provider_list():return providers.list()
@app.post('/api/providers')
def provider_create(data:dict):
    try:return providers.create(data)
    except ProviderError as e:raise HTTPException(400,str(e))
@app.delete('/api/providers/{pid}')
def provider_delete(pid):
    with store.connect() as c:
        if c.execute('select 1 from models where provider_id=?',(pid,)).fetchone(): raise HTTPException(409,'Remove registered models before removing their provider')
    if not providers.delete(pid):raise HTTPException(404,'Not found')
    return {'ok':True}
@app.get('/api/providers/{pid}/models')
async def provider_models(pid):
    try:return await providers.models(pid)
    except ProviderError as e:raise HTTPException(400,str(e))
    except Exception:raise HTTPException(502,'Provider discovery failed')
@app.post('/api/providers/{pid}/test')
async def provider_test(pid):
    try:m=await providers.models(pid);return {'ok':True,'models_count':len(m['models']),'message':'Discovery succeeded'}
    except Exception:return {'ok':False,'models_count':0,'message':'Discovery failed'}
from tasks import suites,TRACKS,catalog
@app.get('/api/catalog')
def catalog_get(suite_version:str|None=None):
    try:return catalog(suite_version)
    except ValueError as e:raise HTTPException(400,str(e))
@app.post('/api/settings/propose')
async def settings_propose(data:dict):
    from advisor import propose
    return await propose(data,store,providers)
@app.get('/api/suites')
def suite_list():return suites()
@app.get('/api/tracks')
def tracks():return TRACKS
@app.get('/api/models')
def model_list():
    with store.connect() as c:
        rows=[dict(x) for x in c.execute('select * from models')]
        for row in rows:
            meta=c.execute('select reported_context_limit,context_source,updated_at from model_context where model_id=?',(row['id'],)).fetchone()
            row.update(reported_context_limit=meta['reported_context_limit'] if meta else None,context_source=meta['context_source'] if meta else 'legacy',context_updated_at=meta['updated_at'] if meta else None)
        return rows
@app.post('/api/models')
def model_create(d:dict):
    for key in ('provider_id','name','model_id'):
        if not isinstance(d.get(key),str) or not d[key].strip() or len(d[key])>500: raise HTTPException(400,'Invalid '+key)
    for key in ('family','quant','notes'):
        if not isinstance(d.get(key,''),str) or len(d.get(key,''))>4000: raise HTTPException(400,'Invalid '+key)
    try:
        limit=d.get('context_limit',32768)
        if isinstance(limit,bool) or not isinstance(limit,int): raise ValueError()
        limit=int(limit)
        if not 128<=limit<=1048576: raise ValueError()
    except (ValueError,TypeError): raise HTTPException(400,'Invalid context_limit')
    if not any(p['id']==d['provider_id'] for p in store.providers()): raise HTTPException(400,'Unknown provider')
    mid=secrets.token_hex(8); vals=(mid,d['provider_id'],d['name'].strip(),d['model_id'].strip(),d.get('family',''),d.get('quant',''),limit,d.get('notes',''))
    source=d.get('context_source','manual')
    if source not in ('engine','manual','default'): raise HTTPException(400,'Invalid context_source')
    reported=d.get('reported_context_limit',limit) if source=='engine' else None
    if source=='engine' and reported!=limit: raise HTTPException(400,'Reported and effective engine context must match')
    if reported is not None and (isinstance(reported,bool) or not 1<=reported<=1048576): raise HTTPException(400,'Invalid reported_context_limit')
    with store.connect() as c:
        c.execute('insert into models values(?,?,?,?,?,?,?,?)',vals)
        c.execute('insert into model_context values(?,?,?,?)',(mid,reported,source,time.time()))
    return dict(id=mid,provider_id=vals[1],name=vals[2],model_id=vals[3],family=vals[4],quant=vals[5],context_limit=vals[6],notes=vals[7],reported_context_limit=reported,context_source=source,context_updated_at=time.time())

def _valid_context(value):
    return isinstance(value,int) and not isinstance(value,bool) and 128<=value<=1048576

@app.patch('/api/models/{mid}')
async def model_patch(mid,data:dict):
    if not data or set(data)-{'context_limit','context_source'}: raise HTTPException(400,'Invalid fields')
    if 'context_limit' in data and not _valid_context(data['context_limit']): raise HTTPException(400,'Invalid context_limit')
    if 'context_source' in data and data['context_source']!='engine': raise HTTPException(400,'Invalid context_source')
    if 'context_limit' in data and 'context_source' in data: raise HTTPException(400,'Conflicting context fields')
    if data.get('context_source')=='engine': await model_context_refresh(mid,{})
    with store.connect() as c:
        row=c.execute('select * from models where id=?',(mid,)).fetchone()
        if not row: raise HTTPException(404,'Not found')
        meta=c.execute('select * from model_context where model_id=?',(mid,)).fetchone()
        if 'context_limit' in data:
            c.execute('update models set context_limit=? where id=?',(data['context_limit'],mid))
            c.execute('insert into model_context values(?,?,?,?) on conflict(model_id) do update set context_source=excluded.context_source,updated_at=excluded.updated_at',(mid,meta['reported_context_limit'] if meta else None,'manual',time.time()))
        else:
            reported=meta['reported_context_limit'] if meta else None
            if reported is None: raise HTTPException(400,'No valid engine context has been discovered')
            c.execute('update models set context_limit=? where id=?',(reported,mid))
            c.execute('insert into model_context values(?,?,?,?) on conflict(model_id) do update set context_source=excluded.context_source,updated_at=excluded.updated_at',(mid,reported,'engine',time.time()))
    return next(x for x in model_list() if x['id']==mid)

@app.post('/api/models/{mid}/context/refresh')
async def model_context_refresh(mid,data:dict):
    if data: raise HTTPException(400,'Expected empty object')
    with store.connect() as c:
        row=c.execute('select * from models where id=?',(mid,)).fetchone()
    if not row: raise HTTPException(404,'Not found')
    try:
        result=await providers.models(row['provider_id'])
    except Exception: raise HTTPException(502,'Provider discovery failed')
    found=next((m for m in result.get('models',[]) if m.get('id')==row['model_id']),None)
    reported=found.get('context_limit') if found else None
    if not _valid_context(reported): raise HTTPException(400,'Provider returned no valid context limit')
    with store.connect() as c:
        current=c.execute('select context_limit from models where id=?',(mid,)).fetchone()
        if current is None: raise HTTPException(404,'Not found')
        meta=c.execute('select * from model_context where model_id=?',(mid,)).fetchone()
        source=meta['context_source'] if meta else 'legacy'
        if source in ('engine','default','legacy'): source='engine'
        now=time.time()
        c.execute('insert into model_context values(?,?,?,?) on conflict(model_id) do update set reported_context_limit=excluded.reported_context_limit,context_source=excluded.context_source,updated_at=excluded.updated_at',(mid,reported,source,now))
        if source in ('engine','default','legacy'): c.execute('update models set context_limit=? where id=?',(reported,mid))
    return next(x for x in model_list() if x['id']==mid)
@app.delete('/api/models/{mid}')
def model_delete(mid):
    with store.connect() as c:
        for row in c.execute("select config from runs where status in ('queued','running')"):
            if mid in json.loads(row['config']).get('model_ids',[]): raise HTTPException(409,'Model is referenced by an active run')
        n=c.execute('delete from models where id=?',(mid,)).rowcount
    if not n:raise HTTPException(404,'Not found')
    return {'ok':True}
from runner import Runner
runner=Runner(store,providers)
@app.post('/api/context/plan')
def context_plan_preview(data:dict):
    allowed={'model_ids','suite','max_tokens','tracks','context_cap','seed','repeats'}
    if set(data)-allowed: raise HTTPException(400,'Unknown planning fields')
    ids=data.get('model_ids')
    if not isinstance(ids,list) or not ids or len(ids)>32 or any(not isinstance(x,str) or not x for x in ids) or len(set(ids))!=len(ids): raise HTTPException(400,'Select valid models')
    with store.connect() as c:
        models=[dict(x) for x in c.execute('select * from models where id in (%s)'%','.join('?'*len(ids)),ids)]
    if len(models)!=len(ids): raise HTTPException(400,'Unknown model')
    repeats=data.get('repeats',1)
    if not isinstance(repeats,int) or isinstance(repeats,bool) or not 1<=repeats<=10: raise HTTPException(400,'Invalid repeats')
    try:
        from context_planner import build_plan
        plan=build_plan(data.get('suite','smoke'),data.get('seed',42),models,data.get('max_tokens',1024),data.get('tracks'),data.get('context_cap'))
        planned_bytes=plan['estimated_prompt_bytes']*repeats*len(models)
        if planned_bytes>128*1024*1024: raise ValueError('Campaign exceeds 128 MiB planned prompt budget; reduce tracks, ceiling or repeats')
        return {**plan,'total_attempts':plan['total_cases']*repeats*len(models),'selected_model_count':len(models),'repeats':repeats,'campaign_prompt_bytes':planned_bytes}
    except (ValueError,TypeError) as e: raise HTTPException(400,str(e))

@app.get('/api/pr-smoke/plan')
def pr_smoke_plan(context_cap:int|None=None):
    import pr_smoke_benchmark as pr
    if context_cap is not None and not (isinstance(context_cap,int) and 64<=context_cap<=1048576):
        raise HTTPException(400,'context_cap must be 64-1048576')
    rows=pr.default_plan(context_cap)
    return {'plan':rows,'label':pr.label(rows),'levels':pr.levels(rows),'contexts':pr.contexts(rows),
            'max_level':max(pr.levels(rows)),'default_requests_per_level':pr.DEFAULT_REQUESTS,
            'note':'Approximate prompt bands (4 chars/token). Fixed fork-PR matrix; each pair runs a prefill probe then a generation wave.'}
@app.post('/api/runs')
def run_create(d:dict):
    try:return runner.create(d)
    except ValueError as e:raise HTTPException(400,str(e))
@app.get('/api/runs')
def run_list():return runner.list()
@app.get('/api/runs/{rid}')
def run_get(rid):
    x=runner.get(rid)
    if x is None:raise HTTPException(404,'Not found')
    x=dict(x)
    if x.get('benchmark_type') in ('concurrency','pr_smoke'): return x  # load-test records carry no quality verdicts
    version=x.get('config',{}).get('suite_version','1.2')
    info={f['id']:f for f in catalog(version)['families']}
    results=[]
    for item in x.get('results',[]):
        enriched=dict(item,diagnosis=analyze_result(item),suite_version=item.get('suite_version') or version)
        for field in ('title','description','grading'):
            if not enriched.get(field):enriched[field]=info.get(item.get('family'),{}).get(field)
        results.append(enriched)
    x['results']=results
    return x
@app.post('/api/runs/{rid}/stop')
def run_stop(rid):
    if not runner.stop(rid):raise HTTPException(404,'Not found')
    return {'ok':True}
@app.get('/api/runs/{rid}/export')
def run_export(rid,format='json'):
    x=runner.get(rid)
    if x is None:raise HTTPException(404,'Not found')
    if format=='json':return JSONResponse(x,headers={'Content-Disposition':f'attachment; filename=run-{rid}.json'})
    if format!='csv':raise HTTPException(400,'format must be json or csv')
    if x.get('benchmark_type') in ('concurrency','pr_smoke'):
        rows=[]
        for m in x.get('summary',[]):
            for level in m.get('concurrency_levels',[]):
                row={'model':m.get('name'),'model_id':m.get('model_id')}
                for k,v in level.items():
                    if k=='probe':
                        row.update({'probe_'+pk:pv for pk,pv in (v or {}).items() if not isinstance(pv,(dict,list))})
                    elif not isinstance(v,(dict,list)): row[k]=v
                rows.append(row)
        fields=list(dict.fromkeys(k for r in rows for k in r)) or ['model']
        f=io.StringIO();w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for row in rows:
            w.writerow({k:("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')) else v) for k,v in row.items()})
        kind=x.get('benchmark_type') or 'concurrency'
        return StreamingResponse(iter([f.getvalue()]),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename=run-{rid}-{kind}.csv'})
    rows=x.get('results',[]); f=io.StringIO();w=csv.DictWriter(f,fieldnames=list(rows[0]) if rows else ['id']);w.writeheader()

    for row in rows:
        for k,v in list(row.items()):
            if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')): row[k]="'"+v
    w.writerows(rows)
    return StreamingResponse(iter([f.getvalue()]),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename=run-{rid}.csv'})
