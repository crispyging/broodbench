"""PR smoke matrix: fixed fork-PR pairs, prompt math and validation (pure)."""
import concurrency_benchmark as cb
import pr_smoke_benchmark as pr
import pytest


def test_default_matrix_covers_both_regimes():
    rows = pr.default_plan()
    short = [r for r in rows if r['regime'] == 'short']
    long = [r for r in rows if r['regime'] == 'long']
    assert {r['concurrency'] for r in short} == {1, 8}
    assert max(r['context_size'] for r in short) == 16384
    assert {r['concurrency'] for r in long} == {1, 4}
    assert max(r['context_size'] for r in long) == 131072
    assert len(rows) == 14
    assert pr.label(rows) == 'c1,8 up to 16K / c1,4 up to 128K'
    # short bands come first so a stopped run still has the cheap rows
    assert [r['regime'] for r in rows][:8] == ['short'] * 8


def test_context_cap_is_a_ceiling_and_keeps_the_requested_band():
    rows = pr.default_plan(16384)
    assert max(r['context_size'] for r in rows) == 16384
    assert len(rows) == 14
    assert [r['requested_context_size'] for r in rows if r['regime'] == 'long'] == [32768, 32768, 65536, 65536, 131072, 131072]
    assert all('requested_context_size' not in r for r in rows if r['regime'] == 'short')


def test_planned_calls_include_probe_and_generation_waves():
    rows = pr.default_plan()
    assert pr.planned_calls(rows, 16) == (4 * 1 + 4 * 8) + (3 * 1 + 3 * 4) + 14 * 16 == 275
    assert pr.planned_prompt_bytes(rows, 16) < 128 * 1024 * 1024


def test_requests_per_level_must_cover_the_largest_level():
    assert pr.validate_pr_smoke({'requests_per_level': 8}) == {'requests_per_level': 8, 'context_cap': None}
    for bad in ({'requests_per_level': 7}, {'requests_per_level': True}, {'context_cap': 32}, {'context_cap': 2 ** 21}):
        with pytest.raises(ValueError):
            pr.validate_pr_smoke(bad)


def test_timeout_scales_with_context_and_is_capped():
    assert pr.effective_timeout(300, 2048) == 300
    assert pr.effective_timeout(300, 131072) == 300 + (131072 - 8192) // 400
    assert pr.effective_timeout(1700, 131072) == 1800


def test_band_fit_reports_an_actionable_limit_message():
    rows = pr.default_plan()
    msgs = pr.band_fit_errors(rows, 256, {'Small': 32768})
    assert msgs and 'context_cap' in msgs[0] and '32K band' in msgs[0]
    assert pr.band_fit_errors(rows, 256, {'Big': 262144}) == []


def test_prompt_nonce_is_unique_per_context_phase_level_and_request():
    head = lambda phase, tag, level, i: cb.build_messages(2048, 42, 'run', phase, level, i, context_tag=tag)[0]['content'][:120]
    texts = [head('gen', 'ctx2048', 1, 0), head('gen', 'ctx4096', 1, 0),
             head('probe', 'ctx2048', 1, 0), head('gen', 'ctx2048', 8, 0), head('gen', 'ctx2048', 1, 0)]
    assert len({t[:64] for t in texts}) == 4  # only the repeated call collides
