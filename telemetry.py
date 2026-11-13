"""Conservative extraction and aggregation of inference performance telemetry."""
import json
import math


def empty_call():
    return dict(latency_s=None, ttft_s=None, prompt_tokens=None, evaluated_prompt_tokens=None,
                completion_tokens=None, cached_tokens=None, decode_tps=None, prefill_tps=None,
                decode_seconds=None, prefill_seconds=None, timing_source=None, decode_source=None,
                prefill_source=None, decode_approximate=False, finish_reason=None, truncated=False,
                raw_usage={}, raw_timings={})


def from_response(data, elapsed=None, ttft=None, observed_decode_s=None, truncated=False,
                  raw_timings=None, generated_chunks=0, decode_approximate=False):
    out=empty_call(); out['latency_s']=elapsed; out['ttft_s']=ttft; out['truncated']=bool(truncated)
    choices=data.get('choices') or []; choice=choices[0] if choices else {}
    out['finish_reason']=choice.get('finish_reason')
    if out['finish_reason'] in ('length','content_filter','error'): out['truncated']=True
    usage=data.get('usage') or {}; out['prompt_tokens']=usage.get('prompt_tokens'); out['completion_tokens']=usage.get('completion_tokens')
    details=usage.get('prompt_tokens_details') or {}; out['cached_tokens']=details.get('cached_tokens')
    timings=dict(raw_timings if raw_timings is not None else (data.get('timings') or data.get('timing') or {}))
    for k in ('prompt_n','prompt_ms','predicted_n','predicted_ms'):
        if k in usage and k not in timings: timings[k]=usage[k]
    pn,pm,dn,dm=(timings.get(x) for x in ('prompt_n','prompt_ms','predicted_n','predicted_ms'))
    if isinstance(pn,(int,float)) and not isinstance(pn,bool) and isinstance(pm,(int,float)) and pm>0:
        out.update(evaluated_prompt_tokens=pn,prefill_tps=pn*1000/pm,prefill_seconds=pm/1000,prefill_source='server_timings',timing_source='server_timings')
    if isinstance(dn,(int,float)) and not isinstance(dn,bool) and isinstance(dm,(int,float)) and dn>0 and dm>0:
        out.update(completion_tokens=dn,decode_tps=dn*1000/dm,decode_seconds=dm/1000,decode_source='server_timings',timing_source='server_timings')
    elif generated_chunks >= 2 and isinstance(out['completion_tokens'],int) and out['completion_tokens'] >= 2 and observed_decode_s and observed_decode_s>0:
        out.update(decode_tps=(out['completion_tokens']-1)/observed_decode_s,decode_seconds=observed_decode_s,decode_source='client_observed_estimate',decode_approximate=bool(decode_approximate))
    out['raw_usage']=usage; out['raw_timings']=timings
    return out


def parse_sse_line(line):
    if not line.startswith('data:'): return None
    value=line[5:].strip()
    if value=='[DONE]': return {'_done':True}
    return json.loads(value)


def aggregate(calls):
    calls=list(calls)
    def weighted(xs, token, seconds):
        pairs=[]
        for c in xs:
            t=c.get(token)
            if token=='completion_tokens' and c.get('decode_source')=='client_observed_estimate' and t is not None: t-=1
            if token=='evaluated_prompt_tokens' and t is None: t=c.get('prompt_tokens')
            if t is not None and c.get(seconds) and t>=0: pairs.append((t,c.get(seconds)))
        return sum(t for t,s in pairs)/sum(s for t,s in pairs) if pairs else None
    dec=[c for c in calls if c.get('decode_source') and c.get('decode_seconds')]
    pre=[c for c in calls if c.get('prefill_source') and c.get('prefill_seconds')]
    ttfts=[c['ttft_s'] for c in calls if isinstance(c.get('ttft_s'),(int,float)) and c['ttft_s']>=0]
    ordered=sorted(ttfts)
    def pct(p):
        return ordered[min(len(ordered)-1,max(0,math.ceil(p*len(ordered))-1))] if ordered else None
    return dict(ttft_p50_s=pct(.5),ttft_p95_s=pct(.95),decode_tps=weighted(dec,'completion_tokens','decode_seconds'),prefill_tps=weighted(pre,'evaluated_prompt_tokens','prefill_seconds'),
        ttft_s=sum(ttfts)/len(ttfts) if ttfts else None,ttft_count=len(ttfts),calls=len(calls),
        measured_decode_calls=len(dec),measured_prefill_calls=len(pre),decode_seconds=sum(c['decode_seconds'] for c in dec),
        prefill_seconds=sum(c['prefill_seconds'] for c in pre),sources={'decode':sorted({c['decode_source'] for c in dec}),'prefill':sorted({c['prefill_source'] for c in pre})})
