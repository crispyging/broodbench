from tasks import generate_cases,evaluate,known_good_response


def test_v13_log_answers_are_explicit_codes_and_different_faults():
    cases=[c for c in generate_cases('extended',42,[1024],version='1.3') if c['family']=='log-root-cause']
    assert len({c['expected']['answer'] for c in cases})>=3
    for c in cases:
        assert c['expected']['answer'] in c['messages'][-1]['content']
        assert 'code' in c['messages'][-1]['content'].lower()
        assert evaluate(c,known_good_response(c))['passed']
        assert not evaluate(c,'REQUEST_TIMEOUT')['passed']


def test_v12_generator_retains_original_literal_log_grading():
    case=next(c for c in generate_cases('smoke',42,[1024],version='1.2') if c['family']=='log-root-cause')
    assert case['expected']['answer']=='database connection pool exhausted'
    assert not evaluate(case,'DB pool exhausted')['passed']


def test_v13_readback_must_follow_final_write_not_an_earlier_write():
    c=next(c for c in generate_cases('smoke',42,[1024],version='1.3') if c['family']=='agent-readback')
    asset,destination=next(iter(c['expected']['world'].items()))
    def event(op):return {'operation':op,'args':{'asset':asset},'result':{'ok':True,'asset':asset,'location':destination}}
    events=[event('move_asset'),event('get_asset'),event('move_asset')]
    world={'assets':dict(c['expected']['world'])}
    assert not evaluate(c,'',events,world)['passed']
    assert evaluate(c,'',events+[event('get_asset')],world)['passed']
    old={**c,'suite_version':'1.2'}
    assert evaluate(old,'',events,world)['passed']


def test_v13_structured_variants_include_nested_and_typed_fields():
    cases=[c for c in generate_cases('core',42,[1024],version='1.3') if c['family']=='structured-json']
    assert any(any(isinstance(v,dict) for v in c['expected']['json'].values()) for c in cases)
    assert any(any(isinstance(v,(int,bool)) for v in c['expected']['json'].values()) for c in cases)
    assert all(evaluate(c,known_good_response(c))['passed'] for c in cases)
