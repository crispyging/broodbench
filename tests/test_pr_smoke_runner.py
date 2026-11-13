"""Real local HTTP fixture for the PR smoke matrix: waves per (context, concurrency) pair.
Fixture numbers are synthetic plumbing checks, not model performance.
"""
import pytest
import pr_smoke_benchmark as pr
from runner import Runner
from test_runner import setup
from test_concurrency_runner import engine, wait  # noqa: F401  (fixture re-use)

# context_cap keeps the fixture model (32K limit) eligible for every band unless a test overrides it
CFG = dict(benchmark_type='pr_smoke', model_ids=['m'], requests_per_level=8, max_tokens=12,
           timeout_s=30, max_calls=200, context_cap=4096)


@pytest.fixture
def small_matrix(monkeypatch):
    monkeypatch.setattr(pr, 'SHORT_CONTEXTS', (512,))
    monkeypatch.setattr(pr, 'LONG_CONTEXTS', (1024,))
    return pr.default_plan()


def test_matrix_runs_every_pair_with_real_overlap(tmp_path, engine, small_matrix):
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    run = r.create(dict(CFG))
    assert run['progress']['total'] == (1 + 8) + (8 + 8) + (1 + 8) + (4 + 8)
    done = wait(r, run['id'])
    assert done['status'] == 'done'
    rows = done['summary'][0]['concurrency_levels']
    assert [(x['context_size'], x['concurrency']) for x in rows] == [(512, 1), (512, 8), (1024, 1), (1024, 4)]
    assert [x['regime'] for x in rows] == ['short', 'short', 'long', 'long']
    assert [x['observed_max_in_flight'] for x in rows] == [1, 8, 1, 4]
    for row in rows:
        assert row['requests'] == 8 and row['completed'] == 8 and row['errors'] == 0
        assert row['output_tokens'] == 96 and row['output_tps'] > 0
        assert row['prefill_source'] == 'vllm_batch_metrics'
        prompt_each = row['prompt_tokens'] // 8
        assert row['prefill_tps'] == pytest.approx(prompt_each / 0.05)
        assert row['aggregate_prefill_source'] == 'vllm_batch_metrics'
    assert engine.max_running == 8
    # prompts are per-band sized and every request is unique (no prefix-cache sharing)
    gens = [p for p in engine.posts if p['max_tokens'] == 12]
    assert len(gens) == 32 and all(p.get('ignore_eos') is True for p in gens)
    heads = [p['messages'][0]['content'][:120] for p in engine.posts]
    assert len(set(heads)) == len(heads) == 14 + 32
    by_band = {}
    for p in gens:
        by_band.setdefault(len(p['messages'][0]['content']), 0)
        by_band[len(p['messages'][0]['content'])] += 1
    assert set(by_band) == {512 * 4, 1024 * 4} and set(by_band.values()) == {16}
    res = done['results']
    assert len(res) == 46 and {x['phase'] for x in res} == {'probe', 'generation'}
    assert all(x['benchmark_type'] == 'pr_smoke' for x in res)
    assert {x['case_id'].split('-r')[0] for x in res if x['phase'] == 'generation'} == {
        'pr-gen-ctx512-c1', 'pr-gen-ctx512-c8', 'pr-gen-ctx1024-c1', 'pr-gen-ctx1024-c4'}
    assert all('prompt' not in x and len(x['calls']) == 1 for x in res)
    assert done['identity']['benchmark_type'] == 'pr_smoke' and done['identity']['context_sizes'] == [512, 1024]


def test_long_band_gets_a_longer_effective_timeout(tmp_path, engine, monkeypatch):
    monkeypatch.setattr(pr, 'SHORT_CONTEXTS', (12288,))
    monkeypatch.setattr(pr, 'LONG_CONTEXTS', (20000,))
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    done = wait(r, r.create(dict(CFG, requests_per_level=8, context_cap=None))['id'])
    rows = {(x['context_size'], x['concurrency']): x for x in done['summary'][0]['concurrency_levels']}
    assert rows[(12288, 1)]['effective_timeout_s'] == 30 + (12288 - 8192) // 400 == 40
    assert rows[(20000, 4)]['effective_timeout_s'] == 30 + (20000 - 8192) // 400 == 59
    assert all(x['effective_timeout_s'] == 30 + (x['context_size'] - 8192) // 400
               for x in done['results'])


@pytest.mark.parametrize('change,msg', [
    ({'concurrency_levels': [1]}, 'Unknown'),
    ({'context_sizes': [2048]}, 'Unknown'),
    ({'requests_per_level': 7}, 'requests_per_level'),
    ({'repeats': 2}, 'repeats'),
    ({'max_calls': 5}, 'max_calls'),
    ({'context_cap': 32}, 'context_cap'),
    ({'allow_paid': True}, 'paid'),
    ({'suite': 'core'}, 'Unknown'),
])
def test_pr_smoke_validation(tmp_path, engine, change, msg):
    storage, providers = setup(tmp_path, engine.url)
    r = Runner(storage, providers)
    with pytest.raises(ValueError) as e:
        r.create(dict(CFG, **change))
    assert msg.lower() in str(e.value).lower()
    assert engine.posts == []


def test_context_cap_keeps_a_small_model_runnable(tmp_path, engine, monkeypatch):
    monkeypatch.setattr(pr, 'SHORT_CONTEXTS', (16384,))
    monkeypatch.setattr(pr, 'LONG_CONTEXTS', ())
    storage, providers = setup(tmp_path, engine.url)
    with storage.connect() as c:
        c.execute("update models set context_limit=4096 where id='m'")
    r = Runner(storage, providers)
    with pytest.raises(ValueError) as e:
        r.create(dict(CFG, context_cap=None))
    assert 'context_cap' in str(e.value)
    run = r.create(dict(CFG, context_cap=2048, max_calls=200))
    assert run['config']['context_sizes'] == [2048]
    assert [p.get('requested_context_size') for p in run['config']['pr_smoke_plan']] == [16384, 16384]
    done = wait(r, run['id'])
    assert done['status'] == 'done'
    assert {x['context_size'] for x in done['results']} == {2048}
