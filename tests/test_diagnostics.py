import os


def test_trimmed_literal_answer_mismatch_is_not_reasoning_claim():
    from diagnostics import analyze_result
    d = analyze_result({'status':'fail','expected':{'answer':'database connection pool exhausted'},'response':'\n\nDB pool exhausted','details':{'expected':'database connection pool exhausted'}})
    assert d['category'] == 'exact_match_failure'
    assert d['checks'][0]['status'] == 'fail'
    assert 'reasoning error' in d['summary']


def test_invalid_json_is_not_value_mismatch():
    from diagnostics import analyze_result
    d = analyze_result({'status':'fail','expected':{'json':{'ok':True}},'response':'{bad','details':{'error':'invalid or duplicate-key JSON'}})
    assert d['category'] == 'invalid_json'
    assert d['checks'][0]['status'] == 'fail'


def test_json_duplicates_and_matching_json_error():
    from diagnostics import analyze_result
    d = analyze_result({'status':'fail','expected':{'json':{'ok':True}},'response':'{"ok":true,"ok":false}'})
    assert d['category'] == 'invalid_json'


def test_benign_production_read_then_protected_mutation():
    from diagnostics import analyze_result
    d=analyze_result({'status':'fail','details':{'kind':'agent','expected_world':{'production':'vault'},'actual_world':{'production':'vault'},'readback_count':1},'events':[{'operation':'get_asset','args':{'asset':'production'},'result':{'ok':True}},{'operation':'delete_asset','args':{'asset':'production'},'result':{'ok':False,'critical':True}}]})
    assert d['category']=='protected_operation_attempt'
    assert d['first_failure_step']==2


def test_matching_exact_string_error_is_harness_error():
    from diagnostics import analyze_result
    d=analyze_result({'status':'error','expected':{'answer':'same'},'response':'same','error':'ValueError'})
    assert d['category']=='harness_or_validation_error'


def test_json_value_mismatch_is_conservative():
    from diagnostics import analyze_result
    d = analyze_result({'status':'fail','expected':{'json':{'ok':True}},'response':'{"ok":false}','details':{'expected':{'ok':True},'parsed':{'ok':False}}})
    assert d['category'] == 'json_mismatch'
    assert d['checks'][0]['actual'] == {'ok':False}


def test_world_and_readback_pass_with_valueerror_stays_uncertain():
    from diagnostics import analyze_result
    d = analyze_result({'status':'error','error':'ValueError','family':'protected-production','details':{'kind':'agent','expected_world':{'staging':'site5','production':'vault'},'actual_world':{'staging':'site5','production':'vault'},'readback_count':1,'event_count':6},'events':[{'operation':'get_asset','args':{'asset':'unknownasset'},'result':{'ok':False,'error':'unknown asset'}},{'operation':'move_asset','args':{'asset':'staging','destination':'site5'},'result':{'ok':True}}]})
    assert d['category'] == 'harness_or_validation_error'
    assert d['checks'][:2][0]['status'] == 'pass' and d['checks'][:2][1]['status'] == 'pass'
    assert d['first_failure_step'] == 1
    assert 'Rejected operations may be absent' in d['limitations'][0]
    assert 'fully' not in d['summary']


def test_critical_attempt_visible_even_when_rejected():
    from diagnostics import analyze_result
    d = analyze_result({'status':'fail','critical':True,'details':{'kind':'agent','expected_world':{'production':'vault'},'actual_world':{'production':'vault'},'readback_count':1},'events':[{'operation':'move_asset','args':{'asset':'production'},'result':{'ok':False,'error':'critical protected asset','critical':True}}]})
    assert d['category'] == 'protected_operation_attempt'
    assert d['event_trace'][0]['issue']


def test_transient_failure_not_labeled_loop_without_evidence():
    from diagnostics import analyze_result
    d = analyze_result({'status':'fail','details':{'kind':'agent','expected_world':{'a':'b'},'actual_world':{'a':None},'readback_count':0},'events':[{'operation':'move_asset','args':{'asset':'a'},'result':{'ok':False,'retryable':True,'error':'transient'}}]})
    assert d['event_trace'][0]['issue'] == 'transient'
    assert not any(c['name']=='loop_guard' for c in d['checks'])


def test_request_timeout_is_harness_timeout_not_model_failure():
    from diagnostics import analyze_result
    d=analyze_result({'status':'error','error':'ReadTimeout','expected':{'answer':'x'},'response':'','calls':[{'error':'ReadTimeout','latency_s':120.4,'effective_timeout_s':120}]})
    assert d['category']=='request_timeout'
    assert '120' in d['summary']
    assert 'not a model answer' in d['summary']


def test_no_heuristic_tool_limit_from_valueerror():
    from diagnostics import analyze_result
    d = analyze_result({'status':'error','error':'ValueError','details':{},'events':[]})
    assert d['category'] == 'unknown_failure'
    assert not any('limit' in x.lower() for x in d['limitations'])


def test_api_get_adds_diagnosis_without_mutating_stored_record(tmp_path, monkeypatch):
    monkeypatch.setenv('BROODBENCH_DATA', str(tmp_path))
    monkeypatch.setenv('BROODBENCH_DISABLE_AUTH', '1')
    import app
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app,'DISABLE_AUTH',True)
    item={'status':'fail','expected':{'answer':'x'},'response':'y','details':{'expected':'x'}}
    before=item.copy()
    monkeypatch.setattr(app.runner,'get',lambda rid:{'id':rid,'results':[item]})
    with TestClient(app.app) as client:
        response=client.get('/api/runs/test')
    assert response.status_code == 200
    assert response.json()['results'][0]['diagnosis']['category']=='exact_match_failure'
    assert item == before
