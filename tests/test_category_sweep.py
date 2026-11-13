import tasks
from context_planner import build_plan


def test_plan_uses_one_scheduled_case_per_family_variant_and_context():
    models = [{'context_limit': 131072}, {'context_limit': 65536}]
    for suite, count in [('smoke', 39), ('core', 52), ('extended', 78)]:
        plan = build_plan(suite, 7, models, 1024)
        assert plan['total_cases'] == count
        assert len(plan['cases']) == count
        expected_bands={'smoke':3,'core':4,'extended':6}[suite]
        assert len(plan['contexts'])==expected_bands
        for family in plan['by_family']:
            assert sum(c['context_size']==max(plan['contexts']) for c in plan['cases'] if c['family']==family['family'])==1
        assert len({(c['family'], c['variant']) for c in plan['cases']}) == count
        assert all(c['context_size'] in plan['contexts'] for c in plan['cases'])
        assert all(len({c['context_size'] for c in plan['cases'] if c['family'] == f['family']}) >= 2 for f in plan['by_family'])


def test_context_cap_headroom_and_small_contexts_are_respected():
    plan = build_plan('extended', 42, [{'context_limit': 32768}], 4096, context_cap=16384)
    assert plan['ceiling'] <= 16384
    assert plan['headroom'] >= 4096
    assert max(plan['contexts']) <= plan['ceiling']
    assert 2048 in plan['contexts']
    assert plan['estimated_prompt_bytes'] > 0


def test_planned_cases_preserve_fixed_variant_truth_without_cartesian_generation():
    plan = build_plan('smoke', 13, [{'context_limit': 8192}], 512)
    cases = tasks.generate_planned_cases(plan, 13)
    fixed = tasks.generate_cases('extended', 13, [cases[0]['context_size']])
    by_variant = {(c['family'], c['variant']): c for c in fixed}
    assert len(cases) == plan['total_cases']
    for case in cases:
        assert case['expected'] == by_variant[(case['family'], case['variant'])]['expected']
        if case['kind'] == 'answer':
            assert tasks.evaluate(case, tasks.known_good_response(case))['passed']
    assert tasks.generate_planned_cases(plan, 13) == cases


def test_bands_are_log_spaced_without_large_gaps_below_the_ceiling():
    plan=build_plan('extended',42,[{'context_limit':262144}],1024)
    sizes=plan['contexts']
    assert sizes[0]==2048 and sizes[-1]==plan['ceiling']
    assert max(b/a for a,b in zip(sizes,sizes[1:]))<=3
    core=build_plan('core',42,[{'context_limit':262144}],1024)['contexts']
    assert max(b/a for a,b in zip(core,core[1:]))<=6
    assert build_plan('core',42,[{'context_limit':262144}],1024)['version']=='2'

