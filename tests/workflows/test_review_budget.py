from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows.review_budget import (
    consume_review_budget,
    finish_attempt,
    grant_extra_round,
    record_evidence,
    require_available,
    review_budget_status,
)


def _report_round(revision, stage, event, issues=()):
    report = revision / 'reviews/critic.yaml'
    write_yaml_atomic(report, {'summary': 'Fixture'})
    if stage == 'visual':
        write_yaml_atomic(revision / 'reviews/visual/candidates.yaml', {'assets': []})
    finish_attempt(revision, stage, event, outcome='reported', detail='fixture', report=report)
    record_evidence(revision, stage, event, {'passed': False, 'script_sha256': '1' * 64, 'render_sha256': '2' * 64,
                                           'issues': list(issues)}, result=True)


def test_technical_failure_does_not_consume_quality_budget(tmp_path):
    consume_review_budget(tmp_path, 'product', 'run-one')
    finish_attempt(tmp_path, 'product', 'run-one', outcome='failed', detail='CLI timeout')
    assert review_budget_status(tmp_path, 'product')['used'] == 0
    assert review_budget_status(tmp_path, 'product')['events'][0]['evidence']['outcome'] == 'failed'


@pytest.mark.parametrize('passed', [True, False, None])
def test_visual_rounds_count_without_a_pass(tmp_path, passed):
    report = tmp_path / 'reviews/visual-review.yaml'
    write_yaml_atomic(tmp_path / 'reviews/visual/candidates.yaml', {'assets': []})
    for index in range(3):
        event = str(index)
        consume_review_budget(tmp_path, 'visual', event)
        if passed is not None:
            write_yaml_atomic(report, {'passed': passed})
            finish_attempt(tmp_path, 'visual', event, outcome='reported', detail='fixture', report=report)
            record_evidence(tmp_path, 'visual', event, {'passed': passed}, result=True)
        elif index == 0:
            finish_attempt(tmp_path, 'visual', event, outcome='failed', detail='interrupted')

    status = review_budget_status(tmp_path, 'visual')
    used = 3 if passed is False else 0
    assert status['used'] == used
    assert status['limit'] == len(status['events']) == 3
    if used:
        with pytest.raises(ValueError, match='visual.*3/3'):
            require_available(tmp_path, 'visual')
    else:
        require_available(tmp_path, 'visual')
    grant = grant_extra_round(tmp_path, 'visual', source='fixture', issue_key='visual', grant_id='one')
    assert grant['at_used'] == used
    assert review_budget_status(tmp_path, 'visual')['limit'] == 4


@pytest.mark.parametrize('stage', ['visual', 'product', 'script'])
def test_only_recorded_boolean_results_count(tmp_path, stage):
    events = [
        {'event_id': 'no-output', 'evidence': {'outcome': 'reported', 'detail': 'old log'}},
        {'event_id': 'unvalidated', 'input_sha256': 'a' * 64, 'report_sha256': 'b' * 64},
        {'event_id': 'invalid', 'input_sha256': 'c' * 64, 'recorded_result': {'passed': 'false'}},
        {'event_id': 'failed-review', 'input_sha256': 'd' * 64, 'recorded_result': {'passed': False}},
        {'event_id': 'passed-review', 'input_sha256': 'e' * 64, 'recorded_result': {'passed': True}},
    ]
    write_yaml_atomic(tmp_path / 'reviews/review-budget.yaml', {'version': 1, 'stages': {stage: events}})
    status = review_budget_status(tmp_path, stage)
    assert status['events'] == events
    assert status['used'] == (1 if stage == 'visual' else 2)


def test_visual_legacy_empty_reports_leave_one_round_after_grant(tmp_path):
    grant_extra_round(tmp_path, 'visual', source='fixture', issue_key='visual', grant_id='one')
    for index in range(3):
        event = f'valid-{index}'
        consume_review_budget(tmp_path, 'visual', event)
        _report_round(tmp_path, 'visual', event)
    ledger = tmp_path / 'reviews/review-budget.yaml'
    data = read_yaml(ledger)
    data['stages']['visual'].extend(
        {'event_id': f'old-empty-{index}', 'evidence': {'outcome': 'reported', 'detail': 'old log'}}
        for index in range(2)
    )
    write_yaml_atomic(ledger, data)
    before = ledger.read_bytes()

    status = review_budget_status(tmp_path, 'visual')
    assert status['used'] == 3
    assert status['limit'] - status['used'] == 1
    assert status['exhausted'] is False
    assert ledger.read_bytes() == before


def _consume(args):
    revision, event = args
    try:
        root = Path(revision)
        ordinal = consume_review_budget(root, 'product', event)
        _report_round(root, 'product', event)
        return ordinal
    except ValueError:
        return 'exhausted'


@pytest.mark.parametrize(('stage', 'limit'), [('script', 2), ('visual', 3), ('product', 3)])
def test_durable_idempotent_budget(tmp_path, stage, limit):
    assert review_budget_status(tmp_path, stage)['used'] == 0
    assert list(tmp_path.iterdir()) == []
    for index in range(limit):
        assert consume_review_budget(tmp_path, stage, str(index)) == index + 1
        assert consume_review_budget(tmp_path, stage, str(index)) == index + 1
        _report_round(tmp_path, stage, str(index))
    for index in range(24):
        with pytest.raises(ValueError, match='budget'):
            consume_review_budget(tmp_path, stage, f'reset-{index}')
    status = review_budget_status(tmp_path, stage)
    assert status['used'] == limit
    assert len(status['events']) == limit
    assert status['exhausted']
    assert consume_review_budget(tmp_path, stage, '0') == 1


def test_processes_cannot_exceed_limit(tmp_path):
    with ProcessPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(_consume, [(str(tmp_path), str(i)) for i in range(12)]))
    assert sum(isinstance(x, int) for x in result) == 3
    assert review_budget_status(tmp_path, 'product')['used'] == 3


def test_visual_attempts_cannot_both_charge_last_round(tmp_path):
    for event in ('first', 'second'):
        consume_review_budget(tmp_path, 'visual', event)
        _report_round(tmp_path, 'visual', event)
    for event in ('pending-a', 'pending-b'):
        consume_review_budget(tmp_path, 'visual', event)

    _report_round(tmp_path, 'visual', 'pending-a')
    with pytest.raises(ValueError, match='visual.*3/3'):
        _report_round(tmp_path, 'visual', 'pending-b')
    assert review_budget_status(tmp_path, 'visual')['used'] == 3


def test_diagnosis_fingerprint_survives_sixty_restarts(tmp_path):
    for index in range(60):
        if index < 2:
            consume_review_budget(tmp_path, 'diagnosis:root-cause', str(index))
        else:
            with pytest.raises(ValueError):
                consume_review_budget(tmp_path, 'diagnosis:root-cause', str(index))
    assert review_budget_status(tmp_path, 'diagnosis:root-cause')['used'] == 2
    assert review_budget_status(tmp_path, 'diagnosis:other-cause')['used'] == 0
    assert review_budget_status(tmp_path / 'new-revision', 'product')['used'] == 0


def test_invalid_stage_and_corrupt_ledger_fail_closed(tmp_path):
    with pytest.raises(ValueError):
        consume_review_budget(tmp_path, 'typo', 'x')
    consume_review_budget(tmp_path, 'script', 'x')
    (tmp_path / 'reviews/review-budget.yaml').write_text('stages: corrupt', encoding='utf-8')
    with pytest.raises(ValueError):
        consume_review_budget(tmp_path, 'script', 'y')


def test_exhausted_brief_routes_open_issue_with_evidence(tmp_path):
    from healthvideo.workflows.review_budget import (
        ReviewBudgetExhausted,
        require_available,
    )

    for index in range(2):
        event = str(index)
        consume_review_budget(tmp_path, 'product', event)
        _report_round(tmp_path, 'product', event,
                      [{'issue_id': 'same', 'fix': 'Scoped repair', 'blocking_safety': True}])
    with pytest.raises(ReviewBudgetExhausted) as error:
        require_available(tmp_path, 'product')
    brief = error.value.brief
    assert brief['assigned_role'] == 'editor'
    assert brief['passed'] is False
    assert brief['repeated_issues'] == ['same']
    assert len(brief['events']) == 2
    assert all(event['issues'][0]['blocking_safety'] for event in brief['events'])


def test_report_binding_survives_restart_without_consuming_again(tmp_path):
    import importlib

    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import review_budget

    report = tmp_path / 'reviews/script-review.yaml'
    write_yaml_atomic(report, {'summary': 'Fixture'})
    consume_review_budget(tmp_path, 'script', 'run-one')
    review_budget.finish_attempt(tmp_path, 'script', 'run-one', outcome='reported',
                                 detail='fixture log', report=report)
    importlib.reload(review_budget)
    assert review_budget.report_event(tmp_path, 'script', report) == 'run-one'
    assert review_budget_status(tmp_path, 'script')['used'] == 0
    review_budget.record_evidence(tmp_path, 'script', 'run-one',
                                  {'script_sha256': 'a' * 64, 'passed': False}, result=True)
    assert review_budget_status(tmp_path, 'script')['used'] == 1


def test_historical_submission_offsets_do_not_grant_credit_or_edit_history(tmp_path):
    from healthvideo.storage.files import write_yaml_atomic

    history = tmp_path / 'reviews/script-review-log.yaml'
    write_yaml_atomic(history, {'rounds': [{'passed': False}, {'passed': False}], 'submitted': 2})
    before = history.read_bytes()
    assert review_budget_status(tmp_path, 'script')['used'] == 2
    with pytest.raises(ValueError, match='budget'):
        consume_review_budget(tmp_path, 'script', 'reset')
    assert history.read_bytes() == before


def test_identical_concurrent_reports_keep_distinct_event_identities(tmp_path):
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import review_budget

    report = tmp_path / 'reviews/product-review.yaml'
    write_yaml_atomic(report, {'summary': 'Same bytes'})
    for event in ('process-A', 'process-B'):
        consume_review_budget(tmp_path, 'product', event)
        review_budget.finish_attempt(tmp_path, 'product', event, outcome='reported',
                                     detail='Fixture', report=report)
    for event in ('process-A', 'process-B'):
        assert review_budget.report_event(tmp_path, 'product', report, event_id=event) == event
        review_budget.record_evidence(tmp_path, 'product', event,
                                      {'render_sha256': 'b' * 64, 'passed': False,
                                       'issues': [{'issue_id': 'same'}]}, result=True)
    status = review_budget_status(tmp_path, 'product')
    assert status['used'] == 2
    assert status['repeated_issues'] == ['same']
    assert status['exhausted']
    with pytest.raises(ValueError):
        review_budget.report_event(tmp_path, 'product', report)


def test_grant_extra_round_adds_exactly_one_round_with_evidence(tmp_path):
    from healthvideo.workflows.review_budget import (
        ReviewBudgetExhausted,
        grant_extra_round,
        require_available,
    )

    for index in range(2):
        event = f'ev-{index}'
        consume_review_budget(tmp_path, 'script', event)
        _report_round(tmp_path, 'script', event, [{'issue_id': 'style-01', 'fix': 'Tighten hook'}])
    with pytest.raises(ReviewBudgetExhausted):
        require_available(tmp_path, 'script')

    grant = grant_extra_round(
        tmp_path,
        'script',
        source='playbook PB-002',
        issue_key='repair:station07_review_budget_style',
        grant_id='playbook:PB-002:repair:station07_review_budget_style:1',
    )
    assert grant['extra_rounds'] == 1
    assert grant['source'] == 'playbook PB-002'
    # Idempotent replay does not grant a second round.
    grant_extra_round(
        tmp_path,
        'script',
        source='playbook PB-002',
        issue_key='repair:station07_review_budget_style',
        grant_id='playbook:PB-002:repair:station07_review_budget_style:1',
    )
    status = review_budget_status(tmp_path, 'script')
    assert status['limit'] == 3
    assert status['exhausted'] is False
    assert consume_review_budget(tmp_path, 'script', 'ev-extra') == 3
    _report_round(tmp_path, 'script', 'ev-extra')
    with pytest.raises(ReviewBudgetExhausted):
        consume_review_budget(tmp_path, 'script', 'ev-fourth')


def test_passed_round_leftover_issue_is_not_a_repeated_block(tmp_path):
    """PYH-001 2026-12-12: product round 7 passed with PR4-08 still open (non-blocking);
    round 6 failed with PR4-08 too. Budget 7/9 must not read as exhausted."""
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import review_budget

    report = tmp_path / 'reviews/product-review.yaml'
    write_yaml_atomic(report, {'summary': 'Fixture'})
    rounds = [('r6', False, ['PR4-01', 'PR4-08']), ('r7', True, ['PR4-08'])]
    for event, passed, issues in rounds:
        consume_review_budget(tmp_path, 'product', event)
        review_budget.finish_attempt(tmp_path, 'product', event, outcome='reported',
                                     detail='Fixture', report=report)
        review_budget.record_evidence(tmp_path, 'product', event,
                                      {'render_sha256': 'c' * 64, 'passed': passed,
                                       'issues': [{'issue_id': i, 'kind': 'defect'} for i in issues]},
                                      result=True)
    status = review_budget_status(tmp_path, 'product')
    assert status['used'] == 2
    assert status['repeated_issues'] == []
    assert not status['exhausted']
