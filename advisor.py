import asyncio
import ipaddress
import json
import socket
import time
from urllib.parse import urlsplit

import httpx
from tasks import TRACKS

KEYS={'suite','context_sizes','max_tokens','timeout_s','max_calls','repeats','temperature','tracks','seed','rationale'}
PROMPT_CAP=128*1024*1024


def _reject_pairs(pairs):
    result={}
    for key,value in pairs:
        if key in result: raise ValueError('Duplicate JSON key')
        result[key]=value
    return result


def _private_url(url):
    parsed=urlsplit(url)
    if parsed.scheme not in ('http','https') or not parsed.hostname: return False
    host=parsed.hostname.rstrip('.').lower()
    try: addresses={ipaddress.ip_address(host)}
    except ValueError:
        try:
            answers=socket.getaddrinfo(host,parsed.port or (443 if parsed.scheme=='https' else 80),type=socket.SOCK_STREAM)
            addresses={ipaddress.ip_address(x[4][0].split('%')[0]) for x in answers}
        except (OSError,ValueError): return False
    return bool(addresses) and all(a.is_private or a.is_loopback or a.is_link_local or a in ipaddress.ip_network('100.64.0.0/10') for a in addresses)


async def _completion(provider_service,provider,model_id,prompt,timeout_s=60,max_tokens=1024,temperature=0):
    url=provider_service._url(provider['kind'],provider['base_url'])
    key=provider_service.fernet.decrypt(provider['secret']).decode() if provider.get('secret') else ''
    payload={'model':model_id,'messages':[{'role':'system','content':'Return only one strict JSON object matching the requested keys. No markdown.'},{'role':'user','content':prompt}],'temperature':temperature,'max_tokens':max_tokens}
    async with httpx.AsyncClient(timeout=httpx.Timeout(60),follow_redirects=False,trust_env=False) as client:
        async with asyncio.timeout(60):
            async with client.stream('POST',url+'/chat/completions',headers={'Authorization':'Bearer '+key} if key else {},json=payload) as res:
                res.raise_for_status(); chunks=[]; size=0
                async for chunk in res.aiter_bytes():
                    size+=len(chunk)
                    if size>2*1024*1024: raise ValueError('Proposal response too large')
                    chunks.append(chunk)
    data=json.loads(b''.join(chunks))
    return data['choices'][0]['message'].get('content','')


def _parse(text,context_limit):
    try: x=json.loads(text,object_pairs_hook=_reject_pairs)
    except Exception as e: raise ValueError('Model response must be plain strict JSON (no prose, duplicate keys, or code fences)') from e
    if not isinstance(x,dict) or set(x)!=KEYS: raise ValueError('Proposal must contain exactly the required keys')
    def integer(k,lo,hi):
        v=x[k]
        if not isinstance(v,int) or isinstance(v,bool) or not lo<=v<=hi: raise ValueError('Invalid '+k)
    integer('max_tokens',1,4096)
    if not isinstance(x['suite'],str) or x['suite'] not in ('smoke','core','extended'): raise ValueError('Invalid suite')
    if not isinstance(x['context_sizes'],list) or not 1<=len(x['context_sizes'])<=8: raise ValueError('Invalid context_sizes')
    if any(not isinstance(v,int) or isinstance(v,bool) for v in x['context_sizes']): raise ValueError('Invalid context_sizes')
    if len(set(x['context_sizes']))!=len(x['context_sizes']): raise ValueError('Duplicate context_sizes')
    if any(v<1 or v+x['max_tokens']+512>context_limit for v in x['context_sizes']): raise ValueError('Invalid context_sizes for model context limit and output headroom')
    trackids={t['id'] for t in TRACKS}
    if not isinstance(x['tracks'],list) or not x['tracks'] or any(not isinstance(t,str) or t not in trackids for t in x['tracks']) or len(set(x['tracks']))!=len(x['tracks']): raise ValueError('Invalid tracks')
    for k,lo,hi in [('timeout_s',1,60),('max_calls',1,1000),('repeats',1,1),('seed',-2147483648,2147483647)]: integer(k,lo,hi)
    if not isinstance(x['temperature'],(int,float)) or isinstance(x['temperature'],bool) or x['temperature']!=0: raise ValueError('Invalid temperature')
    if not isinstance(x['rationale'],str) or not x['rationale'].strip() or len(x['rationale'])>1000: raise ValueError('Invalid rationale')
    return x


async def propose(data,storage,provider_service):
    start=time.monotonic(); checks=[]; response=''; error=None; settings=None; rationale=''
    try:
        if not isinstance(data,dict) or set(data)!={'model_id','goal'}: raise ValueError('Request must contain exactly model_id and goal')
        mid,goal=data['model_id'],data['goal']
        if not isinstance(mid,str) or not mid or len(mid)>200: raise ValueError('Invalid model_id')
        if not isinstance(goal,str) or not goal.strip() or len(goal)>1000: raise ValueError('Invalid goal')
        with storage.connect() as c: row=c.execute('select * from models where id=?',(mid,)).fetchone()
        if not row: raise ValueError('Unknown model')
        model=dict(row); provider=next((p for p in storage.providers() if p['id']==model['provider_id']),None)
        if not provider: raise ValueError('Registered provider missing')
        if provider['kind']=='openrouter': raise ValueError('Paid providers are not supported for proposals')
        provider_service._url(provider['kind'],provider['base_url'])
        if not _private_url(provider['base_url']): raise ValueError('Proposal provider must resolve only to private/local addresses')
        prompt=('Suggest a safe BroodBench run config. Goal: '+goal+'\nSuites: smoke, core, extended. Valid tracks: '+', '.join(t['id'] for t in TRACKS)+'. context_sizes must be unique positive integers and each context_size + max_tokens + 512 must fit registered context limit '+str(model['context_limit'])+'. Caps: max_tokens 1-4096, timeout_s 1-60, max_calls 1-1000, repeats exactly 1, temperature exactly 0, nonempty unique tracks, signed 32-bit seed. Total planned prompt budget: sum(context_sizes) * 4 * selected case count must be <= 134217728 bytes (128 MiB). Return strict JSON keys suite,context_sizes,max_tokens,timeout_s,max_calls,repeats,temperature,tracks,seed,rationale. No paid features.')
        response=await _completion(provider_service,provider,model['model_id'],prompt,60,1024,0)
        proposal=_parse(response,model['context_limit'])
        from tasks import generate_cases
        cases=generate_cases(proposal['suite'],proposal['seed'],[128],proposal['tracks'])
        if sum(proposal['context_sizes'])*4*len(cases)>PROMPT_CAP: raise ValueError('Proposal exceeds 128 MiB planned prompt budget')
        settings={'model_ids':[mid],'suite':proposal['suite'],'context_sizes':proposal['context_sizes'],'max_tokens':proposal['max_tokens'],'timeout_s':proposal['timeout_s'],'max_calls':proposal['max_calls'],'repeats':1,'temperature':0,'tracks':proposal['tracks'],'seed':proposal['seed'],'allow_paid':False,'max_cost_usd':0,'name':'Proposed smoke test'}
        rationale=proposal['rationale']
        checks=[{'name':'registered_local_model','passed':True,'detail':'Uses the selected registered private/local provider/model.'},{'name':'fixed_safety_caps','passed':True,'detail':'No paid provider; server-enforced run caps applied.'},{'name':'proposal_schema','passed':True,'detail':'All proposal fields and values validated.'}]
    except Exception as e:
        error=str(e) if isinstance(e,ValueError) else 'Local model proposal failed: '+type(e).__name__
        checks.append({'name':'proposal_validation','passed':False,'detail':error})
    return {'ok':settings is not None,'settings':settings,'rationale':rationale,'checks':checks,'latency_s':time.monotonic()-start,'response':response,'error':error}
