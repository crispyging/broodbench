"""Read-only vLLM prefill telemetry, attributed only to an isolated request.

No inference is made by this module. Shared counters are used only when idle
boundaries, one completed request, unchanged process/engine, and exact provider
usage agreement establish a controlled interval. Otherwise report unavailable.
"""
import asyncio
import json
import math
import re
from urllib.parse import urlsplit, urlunsplit
import httpx

_COUNTS=('request_prompt_tokens','request_generation_tokens','request_prefill_time_seconds','request_decode_time_seconds','request_prefill_kv_computed_tokens')
_REQUIRED={'request_success_total','num_requests_running','num_requests_waiting',*(n+'_count' for n in _COUNTS),*(n+'_sum' for n in _COUNTS)}
_LINE=re.compile(r'^vllm:([a-zA-Z0-9_]+)\{(.*?)\}\s+([^\s]+)')
_LABEL=re.compile(r'([a-zA-Z_]+)=("(?:[^"\\]|\\.)*")')


def parse_snapshot(text,model):
    result={}; engines=set(); start=None
    for line in text.splitlines():
        if line.startswith('process_start_time_seconds '):
            try: start=float(line.split()[1])
            except ValueError: return None
        match=_LINE.match(line)
        if not match or match[1] not in _REQUIRED: continue
        labels={k:json.loads(v) for k,v in _LABEL.findall(match[2])}
        if labels.get('model_name')!=model: continue
        engines.add(labels.get('engine'))
        value=float(match[3])
        if not math.isfinite(value) or value<0: return None
        result[match[1]]=result.get(match[1],0)+value
    if len(engines)!=1 or not _REQUIRED.issubset(result) or start is None: return None
    return dict(values=result,engine=next(iter(engines)),process_start=start)


def isolated_measurement(before,after,usage):
    if not before or not after or before['engine']!=after['engine'] or before['process_start']!=after['process_start']: return None
    a,b=before['values'],after['values']
    if any(s[k]!=0 for s in (a,b) for k in ('num_requests_running','num_requests_waiting')): return None
    delta={k:b[k]-a[k] for k in _REQUIRED}
    if any(v<0 for v in delta.values()): return None
    if delta['request_success_total']!=1 or any(delta[n+'_count']!=1 for n in _COUNTS): return None
    prompt,output=usage.get('prompt_tokens'),usage.get('completion_tokens')
    if not isinstance(prompt,int) or isinstance(prompt,bool) or not isinstance(output,int) or isinstance(output,bool): return None
    if delta['request_prompt_tokens_sum']!=prompt or delta['request_generation_tokens_sum']!=output: return None
    computed=delta['request_prefill_kv_computed_tokens_sum']; seconds=delta['request_prefill_time_seconds_sum']
    if not 0<computed<=prompt or seconds<=0: return None
    return dict(prefill_tps=computed/seconds,prefill_seconds=seconds,evaluated_prompt_tokens=int(computed),cached_tokens=prompt-int(computed),prefill_source='vllm_isolated_metrics',raw_metrics_delta=delta,metrics_attribution='Idle boundaries; exactly one completion; prompt/output usage match; same process and engine.')


async def snapshot(provider,model):
    if provider.get('kind')!='openai': return None
    parsed=urlsplit(provider.get('base_url',''))
    # Do not probe managed/paid routes or public hosts. Resolve only registered origin.
    from advisor import _private_url
    if not _private_url(provider.get('base_url','')): return None
    url=urlunsplit((parsed.scheme,parsed.netloc,'/metrics','',''))
    try:
        async with asyncio.timeout(1.5):
            async with httpx.AsyncClient(timeout=1.5,follow_redirects=False,trust_env=False) as client:
                async with client.stream('GET',url) as response:
                    if response.status_code!=200: return None
                    parts=[]; size=0
                    async for part in response.aiter_bytes():
                        size+=len(part)
                        if size>1024*1024: return None
                        parts.append(part)
        return parse_snapshot(b''.join(parts).decode(),model)
    except (httpx.HTTPError,TimeoutError,ValueError,UnicodeError): return None
