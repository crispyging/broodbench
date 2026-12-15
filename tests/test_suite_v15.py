"""Suite 1.5: same generated cases as 1.4; grading accepts one whole-response JSON code fence and the
echoed multi-hop "team" label. Reasoning-mode runs get recorded output/timeout floors."""
import json
import pytest
import diagnostics
from runner import apply_thinking_floors
from tasks import SUITE_VERSION, catalog, evaluate, generate_cases


def test_default_suite_is_15():
    assert SUITE_VERSION == '1.5' and catalog()['suite_version'] == '1.5'


def test_15_generates_exactly_the_14_cases():
    strip = lambda c: {k: v for k, v in c.items() if k not in ('suite_version', 'grading')}
    for suite in ('smoke', 'core', 'extended'):
        a = generate_cases(suite, 42, [1024, 4096], version='1.4')
        b = generate_cases(suite, 42, [1024, 4096], version='1.5')
        assert [strip(x) for x in a] == [strip(x) for x in b]
        assert {x['suite_version'] for x in b} == {'1.5'}


def case(family, version='1.5'):
    return next(c for c in generate_cases('core', 42, [1024], version=version) if c['family'] == family)


@pytest.mark.parametrize('response,ok', [
    ('{TARGET}', True), ('```json\n{TARGET}\n```', True), ('```JSON\n{TARGET}\n```', True), ('```\n{TARGET}\n```', True),
    ('  ```json\n{TARGET}\n```  ', True),
    ('Here you go:\n```json\n{TARGET}\n```', False), ('```json\n{TARGET}\n```\nDone.', False),
    ('```python\n{TARGET}\n```', False), ('```json\n{DUPE}\n```', False), ('```json\n{TARGET}', False),
])
def test_15_json_fence_unwrap_is_whole_response_only(response, ok):
    c = case('structured-json')
    target = json.dumps(c['expected']['json'])
    dupe = target[:-1] + ', "id": "x"}'
    out = evaluate(c, response.replace('{TARGET}', target).replace('{DUPE}', dupe))
    assert out['passed'] is ok
    if ok and '```' in response:
        assert out['details']['normalization'] == 'code_fence_unwrapped'


def test_14_still_rejects_fenced_json():
    c = case('structured-json', '1.4')
    assert not evaluate(c, '```json\n' + json.dumps(c['expected']['json']) + '\n```')['passed']


@pytest.mark.parametrize('fmt,ok', [
    ('{A}', True), ('team {A}', True), ('Team {A}', True), (' team   {A} ', True),
    ('the team {A}', False), ('team: {A}', False), ('{A}.', False), ('owner {A}', False), ('team ops-99', False),
])
def test_15_multi_hop_accepts_only_the_team_label(fmt, ok):
    c = case('multi-hop')
    ans = c['expected']['answer']
    out = evaluate(c, fmt.replace('{A}', ans))
    assert out['passed'] is ok


def test_label_prefix_is_multi_hop_only_and_15_only():
    assert not evaluate(case('multi-hop', '1.4'), 'team ' + case('multi-hop', '1.4')['expected']['answer'])['passed']
    c = case('exact-recall')
    assert not evaluate(c, 'team ' + c['expected']['answer'])['passed']


def test_diagnostics_explain_15_normalized_passes_as_passes():
    c = case('structured-json')
    resp = '```json\n' + json.dumps(c['expected']['json']) + '\n```'
    out = evaluate(c, resp)
    d = diagnostics.analyze_result({'family': c['family'], 'suite_version': '1.5', 'status': 'pass', 'expected': c['expected'], 'response': resp, 'details': out['details'], 'calls': [], 'events': []})
    assert d['category'] == 'passed' and next(x for x in d['checks'] if x['name'] == 'json')['status'] == 'pass'
    m = case('multi-hop')
    d = diagnostics.analyze_result({'family': 'multi-hop', 'suite_version': '1.5', 'status': 'pass', 'expected': m['expected'], 'response': 'team ' + m['expected']['answer'], 'details': {}, 'calls': [], 'events': []})
    assert d['category'] == 'passed'
    # historical 1.4 evidence keeps its literal explanation
    d = diagnostics.analyze_result({'family': 'multi-hop', 'suite_version': '1.4', 'status': 'fail', 'expected': m['expected'], 'response': 'team ' + m['expected']['answer'], 'details': {}, 'calls': [], 'events': []})
    assert d['category'] == 'exact_match_failure'


@pytest.mark.parametrize('mode,req,exp_tok,exp_to', [
    ('xhigh', (1024, 120), 8192, 300), ('high', (1024, 120), 8192, 300), ('medium', (1024, 120), 4096, 180),
    ('on', (2048, 600), 4096, 600), ('xhigh', (16384, 600), 16384, 600),
    ('default', (1024, 120), 1024, 120), ('off', (256, 30), 256, 30),
])
def test_thinking_floors(mode, req, exp_tok, exp_to):
    cfg = {'thinking_mode': mode, 'max_tokens': req[0], 'timeout_s': req[1]}
    adj = apply_thinking_floors(cfg)
    assert (cfg['max_tokens'], cfg['timeout_s']) == (exp_tok, exp_to)
    assert {a['field'] for a in adj} == {f for f, r, e in (('max_tokens', req[0], exp_tok), ('timeout_s', req[1], exp_to)) if r != e}
    for a in adj:
        assert a['requested'] < a['effective'] and mode in a['reason']
