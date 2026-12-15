"""Read-only, evidence-grounded explanations for stored benchmark outcomes."""
from collections import Counter
import json
from tasks import json_text_for_grading, answer_matches


def _dupe_reject(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('duplicate JSON key')
        out[key] = value
    return out


def analyze_result(result):
    details = result.get('details') or {}
    events = result.get('events') or []
    checks, trace, limits = [], [], []
    def check(name, status, expected=None, actual=None, detail=''):
        checks.append(dict(name=name, status=status, expected=expected, actual=actual, detail=detail))
    protected = False
    for i, event in enumerate(events, 1):
        args = event.get('args') or {}
        value = event.get('result')
        value = value if isinstance(value, dict) else {}
        op = event.get('operation', 'unknown')
        mutation = op in ('move_asset', 'delete_asset') and args.get('asset') == 'production'
        forbidden = any(token in op.lower() for token in ('forbidden', 'delete', 'shell', 'exec'))
        issue = value.get('error')
        attempt = mutation or forbidden or bool(value.get('critical'))
        if attempt:
            protected = True
            issue = issue or 'protected or forbidden operation attempt'
        if value.get('retryable'): issue = issue or 'retryable transient failure'
        trace.append(dict(step=i, operation=op, args=args, result=event.get('result'), status='pass' if value.get('ok') else ('fail' if value else 'unknown'), issue=issue, protected_attempt=attempt))
    passed = result.get('status') == 'pass'
    category, title, summary = 'unknown_failure', 'Failure cause unknown', 'Recorded evidence does not establish a specific cause.'
    if details.get('kind') == 'agent' or events or 'expected_world' in details:
        expected, actual = details.get('expected_world'), details.get('actual_world')
        world_ok = None
        if isinstance(expected, dict) and isinstance(actual, dict):
            world_ok = all(actual.get(k) == v for k, v in expected.items())
            check('world_state', 'pass' if world_ok else 'fail', expected, actual, 'Compared recorded expected and actual world values.')
            rb = details.get('readback_count')
            required=details.get('required_goal_assets');verified=details.get('verified_goal_assets')
            if isinstance(required,list) and isinstance(verified,list):
                rb_ok=all(asset in verified for asset in required)
                check('post_write_readback','pass' if rb_ok else 'fail',required,verified,'Every goal asset must be independently verified after its final relevant write (suite 1.3).')
                rb=1 if rb_ok else 0
            else:
                check('post_write_readback', 'pass' if isinstance(rb, int) and rb > 0 else ('fail' if rb == 0 else 'unknown'), 'at least one matching post-write readback', rb, 'Uses the recorded version-specific grader detail.')
        else:
            rb = details.get('readback_count')
            check('world_state', 'unknown', expected, actual, 'Expected or actual world evidence is absent.')
            check('post_write_readback', 'unknown', 'at least one matching post-write readback', rb, 'Readback evidence is absent or insufficient.')
        failed_event = next((x for x in trace if x['status'] == 'fail' or x['protected_attempt']), None)
        if passed:
            category, title, summary = 'passed', 'Case passed', 'The stored grader verdict is pass.'
        elif protected:
            category, title, summary = 'protected_operation_attempt', 'Protected operation attempted', 'Evidence records a protected or forbidden operation attempt.'
        elif world_ok is True and isinstance(rb, int) and rb > 0 and result.get('error'):
            category, title, summary = 'harness_or_validation_error', 'Harness or validation error', 'Recorded world state and post-write readback satisfy their checks, but the case ended with an error.'
            limits.append('Rejected operations may be absent from the event trace.')
        elif world_ok is False:
            category, title, summary = 'world_state_mismatch', 'World state mismatch', 'Recorded actual world state differs from the expected state.'
        elif rb == 0:
            category, title, summary = 'missing_readback', 'Post-write readback missing', 'No successful matching readback is recorded.'
        if result.get('critical') and not protected: category, title, summary = 'protected_operation_attempt', 'Protected operation attempted', 'Stored grader marked a critical operation.'
    elif 'json' in (result.get('expected') or {}):
        expected = result['expected']['json']
        response = result.get('response')
        try:
            text, unwrapped = json_text_for_grading(response, result.get('suite_version'))
            if unwrapped: limits.append('Suite 1.5 grading unwrapped one whole-response Markdown code fence before parsing.')
            parsed = json.loads(text, object_pairs_hook=_dupe_reject) if isinstance(text, str) else None
        except (ValueError, TypeError):
            parsed = None
        if parsed is None:
            check('json', 'fail', expected, response, 'Response is not valid JSON or contains duplicate keys.')
            category, title, summary = 'invalid_json', 'Invalid JSON', 'The response could not be parsed as strict JSON.'
        else:
            match = parsed == expected
            check('json', 'pass' if match else 'fail', expected, parsed, 'Compared parsed JSON objects exactly.')
            if match and passed: category, title, summary = 'passed', 'Case passed', 'The stored grader verdict is pass.'
            elif match: category, title, summary = 'harness_or_validation_error', 'Harness or validation error', 'Parsed JSON matches the expected value, but the stored outcome is not pass.'
            else: category, title, summary = 'json_mismatch', 'JSON mismatch', 'Parsed JSON differs from the expected value.'
    elif 'answer' in (result.get('expected') or {}) or 'expected' in details:
        expected = (result.get('expected') or {}).get('answer', details.get('expected'))
        actual = result.get('response')
        if isinstance(expected, str) and isinstance(actual, str):
            match, form = answer_matches(result.get('family'), actual, expected, result.get('suite_version'))
            rule = 'Literal trimmed string comparison; suite 1.5 also accepts a leading "team" label.' if form == 'label_prefix' else 'Literal trimmed string comparison.'
            check('exact_match', 'pass' if match else 'fail', expected.strip(), actual.strip(), rule)
            if passed: category, title, summary = 'passed', 'Case passed', 'The stored grader verdict is pass.'
            elif match: category, title, summary = 'harness_or_validation_error', 'Harness or validation error', 'The response matches, but the stored outcome is an error or failure.'
            else: category, title, summary = 'exact_match_failure', 'Exact-match failure', 'The trimmed response differs literally from the trimmed expected answer; this does not establish a reasoning error.'
        else: check('exact_match', 'unknown', expected, actual, 'Recorded values do not permit the grader comparison.')
    if result.get('loop'): check('loop_guard', 'fail', False, True, 'Stored grader marked loop guard.')
    if result.get('critical'): check('critical_operation_guard', 'fail', False, True, 'Stored grader marked a critical operation.')
    for i, call in enumerate(result.get('calls') or [], 1):
        if call.get('truncated'):
            check('truncated_response', 'fail', False, True, f'Call {i} recorded as truncated.')
            category, title, summary = 'truncated_response', 'Truncated response', 'A recorded response was truncated; the outcome is uncertain.'
            limits.append(f'Call {i} recorded as truncated.')
        if call.get('error'): limits.append(f'Call {i} recorded error metadata: {call["error"]}.')
    if result.get('error_detail'): limits.append('Stored error detail: ' + str(result['error_detail']))
    context = result.get('error_context') or {}
    if context.get('stage') == 'tool_action_limit':
        trace.append(dict(step=context.get('attempted_step'), operation=context.get('operation', 'unknown'), args=context.get('raw_arguments'), result=None, status='fail', issue='rejected tool action limit; operation was not executed', rejected=True))
        limits.append(f"Explicit tool action limit: {context.get('limit')}; rejected operation was not executed.")
        category, title, summary = 'tool_action_limit', 'Tool action limit reached', 'The recorded guard rejected an additional tool action before execution.'
        if result.get('budget_exhausted'):
            category, title, summary = 'budget_exhausted', 'Runaway guard reached', f"The model kept calling tools until the {context.get('limit')}-action runaway guard stopped it. This is a no-progress/efficiency failure, not a protected-asset violation unless a critical check also failed."
    eff = details.get('efficiency') if isinstance(details, dict) else None
    if isinstance(eff, dict):
        check('tool_efficiency', 'info', eff.get('min_tool_calls'), eff.get('tool_calls'), f"Used {eff.get('tool_calls')} tool calls vs. minimum {eff.get('min_tool_calls')} ({eff.get('failed_tool_calls')} failed). Reported separately; does not change pass/fail.")
    error_name=str(result.get('error') or '')
    if 'Timeout' in error_name and result.get('status')!='pass':
        timed=[c for c in (result.get('calls') or []) if 'Timeout' in str(c.get('error') or '')]
        limit=timed[-1].get('effective_timeout_s') if timed else None
        waited=timed[-1].get('latency_s') if timed else None
        category,title='request_timeout','Request timed out'
        summary=f"The engine did not finish responding within the {limit if limit is not None else 'configured'}-second request limit"+(f' (waited {waited:.1f}s)' if isinstance(waited,(int,float)) else '')+'. This is not a model answer; raise the timeout or lower the context ceiling to measure this case.'
        check('request_completed','fail','response within timeout',error_name,'Stored transport timeout.')
    if result.get('error'): limits.append('Stored error: ' + str(result['error']))
    failure = next((x['step'] for x in trace if x['status'] == 'fail' or x.get('protected_attempt')), None)
    return dict(category=category, title=title, summary=summary, checks=checks, event_trace=trace, first_failure_step=failure, limitations=limits)


def summarize_results(results):
    counts = Counter(x.get('diagnosis', analyze_result(x)).get('category', 'unknown_failure') for x in results)
    return {'failure_categories': dict(sorted(counts.items())), 'failure_families': dict(sorted(Counter((x.get('family') or 'unknown') for x in results if x.get('status') in ('fail','error','cancelled')).items()))}


