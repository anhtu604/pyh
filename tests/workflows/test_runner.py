"""Tests for workflow state to factory step mapping."""

import typing

import pytest

from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.workflows.runner import AGENT_STEPS, StepKind, next_step

EXPECTED_STEPS: dict[WorkflowState | None, StepKind] = {
    None: "create",
    WorkflowState.TOPIC_SELECTED: "research",
    WorkflowState.RESEARCH_IN_PROGRESS: "research",
    WorkflowState.EVIDENCE_READY: "draft",
    WorkflowState.DRAFT_READY: "script_review",
    WorkflowState.MEDICALLY_APPROVED: "produce",
    WorkflowState.PRODUCTION_IN_PROGRESS: "produce",
    WorkflowState.NEEDS_MEDICAL_REVISION: "revise_medical",
    WorkflowState.NEEDS_PRODUCTION_REVISION: "revise_production",
}


@pytest.mark.parametrize("state", [None, *WorkflowState])
def test_next_step_mapping(state: WorkflowState | None) -> None:
    assert next_step(state) == EXPECTED_STEPS.get(state)


def test_gates_never_have_a_step() -> None:
    assert next_step(WorkflowState.AWAITING_MEDICAL_REVIEW) is None
    assert next_step(WorkflowState.AWAITING_VIDEO_REVIEW) is None


def test_agent_steps_subset_of_step_kinds() -> None:
    assert AGENT_STEPS <= set(typing.get_args(StepKind))


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('plan_status', ['missing', 'valid', 'invalid'])
@pytest.mark.parametrize('repaired', [False, True])
@pytest.mark.parametrize('held_step', ['visual_review', 'produce'])
@pytest.mark.parametrize('rewrite_invalid', [False, True])
def test_run_topic_shorts_repair_through_all_hold_layers(
    tmp_path, parallel, plan_status, repaired, held_step, rewrite_invalid,
):
    """Exercise selection, invocation gating, validation and subsequent queue scans."""
    import json
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import production_retry, runner
    from healthvideo.workflows.gate_review import approve_gate
    from healthvideo.workflows.shorts_plan import save_shorts_plan, shorts_plan_ready
    from tests.helpers import create_long_form_project_fixture

    project = create_long_form_project_fixture(tmp_path / 'projects')
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    revision = project / 'revisions/001'
    approval = revision / 'reviews/medical-approval.yaml'
    approval_bytes = approval.read_bytes()
    plan = revision / 'posts/shorts-plan.yaml'
    plan_input = tmp_path / 'shorts-input.yaml'
    write_yaml_atomic(plan_input, {'schema_version': '1.0', 'clips': [{
        'id': 'CL01', 'title': 'Synthetic clip', 'hook_text': 'Synthetic hook',
        'start_scene_id': 'S01', 'end_scene_id': 'S02', 'target_seconds': 70,
        'caption': 'Synthetic caption [claim:C01].',
        'safety_caveat': 'Synthetic caveat [claim:C02].', 'safe_zone_checked': True,
    }]})
    save_shorts_plan(project, plan_input)
    valid_plan = plan.read_bytes()
    if plan_status == 'missing':
        plan.unlink()
    elif plan_status == 'invalid':
        data = read_yaml(plan)
        data['clips'][0]['end_scene_id'] = 'S01'  # drops the required caveat scene
        write_yaml_atomic(plan, data)
    assert shorts_plan_ready(project) == (plan_status == 'valid')
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    brief = json.dumps({'title': entry.title, 'question': entry.question,
                        'doctor_note': entry.doctor_note}, sort_keys=True)
    state = WorkflowState.MEDICALLY_APPROVED
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, held_step, brief)
    production_retry.record_agent_failure(
        tmp_path, project, held_step, fingerprint, 'validation', ValueError('invalid clip input'),
    )
    production_retry.record_failure(tmp_path, project, state, ValueError('invalid clip input'))
    logs = tmp_path / 'topics/logs' / project.name
    (logs / 'blocked.txt').write_text('invalid clip input', encoding='utf-8')
    write_yaml_atomic(logs / 'leader-repair.yaml', {
        'revision': '001', 'phase': 'needs_attention', 'attempts': 20,
    })
    leader_bytes = (logs / 'leader-repair.yaml').read_bytes()
    production_bytes = (logs / 'production-retry.yaml').read_bytes()
    agent_bytes = (logs / 'agent-retry.yaml').read_bytes()
    steps = []

    def invoke(slots, prompt, **kwargs):
        step = kwargs['step']
        steps.append(step)
        if step == 'shorts_plan':
            # Selection must preserve every hold until the repair actually succeeds.
            assert (logs / 'agent-retry.yaml').read_bytes() == agent_bytes
            assert (logs / 'production-retry.yaml').read_bytes() == production_bytes
            assert (logs / 'blocked.txt').is_file()
            if repaired:
                plan.write_bytes(valid_plan)
            elif rewrite_invalid:
                plan.write_text(plan.read_text(encoding='utf-8') + '\n# failed repair\n', encoding='utf-8')
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    def produce(_):
        nonlocal state
        assert shorts_plan_ready(project)
        steps.append('produce')
        state = WorkflowState.AWAITING_VIDEO_REVIEW

    deps = runner.RunDeps(
        create_project=lambda *a: pytest.fail('project already exists'),
        read_state=lambda _: state, reject_note=lambda _: None,
        python_steps={'produce': produce}, invoke=invoke, changed_code_paths=lambda _: [],
        shorts_plan_ready=shorts_plan_ready, visual_review_pending=lambda _: True,
        parallel_branches=parallel,
    )
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert steps == (['shorts_plan'] if plan_status == 'invalid' else [])
    assert (logs / 'production-retry.yaml').read_bytes() == production_bytes
    assert (logs / 'leader-repair.yaml').read_bytes() == leader_bytes
    assert approval.read_bytes() == approval_bytes
    if plan_status == 'invalid' and repaired:
        assert not report.blocked
        assert production_retry.agent_fingerprint(tmp_path, project, held_step, brief) != fingerprint
        assert production_retry.outstanding_agent_retry(tmp_path, project, brief) is None
        assert production_retry.retry_status(tmp_path, project, state)['allowed']
        runner._run_topic(tmp_path, deps, entry, runner.RunReport())
        assert steps == ['shorts_plan', 'visual_review', 'produce']
    else:
        assert report.blocked == [project.name]
        for _ in range(3):
            again = runner.RunReport()
            runner._run_topic(tmp_path, deps, entry, again, once=True)
            assert again.blocked == [project.name]
        assert steps == (['shorts_plan'] if plan_status == 'invalid' else [])
        if plan_status == 'invalid':
            record = read_yaml(logs / 'agent-retry.yaml')['steps']['shorts_plan']
            assert record['kind'] == 'validation' and record['attempts'] == 1
            assert 'shorts-plan.yaml' in (logs / 'blocked.txt').read_text(encoding='utf-8')
        else:
            assert (logs / 'agent-retry.yaml').read_bytes() == agent_bytes
    assert approval.read_bytes() == approval_bytes


@pytest.mark.parametrize('held_step,kind', [
    ('visual_review', 'configuration'), ('visual_review', 'agent_error'),
    ('visual_review', 'transient'), ('posts', 'validation'),
])
def test_invalid_shorts_does_not_bypass_other_agent_holds(tmp_path, held_step, kind):
    import json

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import production_retry, runner
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text('clips: []\n', encoding='utf-8')
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    brief = json.dumps({'title': entry.title, 'question': entry.question,
                        'doctor_note': entry.doctor_note}, sort_keys=True)
    fingerprint = production_retry.agent_fingerprint(tmp_path, project, held_step, brief)
    production_retry.record_agent_failure(
        tmp_path, project, held_step, fingerprint, kind, ValueError('held input'),
    )
    deps = runner.RunDeps(
        create_project=lambda *a: project, read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None, python_steps={}, changed_code_paths=lambda _: [],
        invoke=lambda *a, **kw: pytest.fail('unrelated hold must remain effective'),
        shorts_plan_ready=lambda _: False,
    )
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert report.blocked == [project.name]


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('plan_status', ['missing', 'valid', 'invalid'])
@pytest.mark.parametrize('repaired', [False, True])
def test_existing_invalid_shorts_plan_precedes_visual_review(
    tmp_path, monkeypatch, parallel, plan_status, repaired,
):
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml
    from healthvideo.workflows import runner
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(
        tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    if plan_status != 'missing':
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text('clips: []\n', encoding='utf-8')
    ready = plan_status == 'valid'
    state = WorkflowState.MEDICALLY_APPROVED
    steps = []
    prompts = []
    problem = 'CL02: clip dọc cần ít nhất 2 anatomy.subject khác nhau'
    monkeypatch.setattr(runner, '_shorts_plan_validation_problem', lambda _: problem)

    def invoke(slots, prompt, **kwargs):
        nonlocal ready
        steps.append(kwargs['step'])
        prompts.append(prompt)
        if kwargs['step'] == 'shorts_plan' and repaired:
            ready = True
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    def produce(_):
        nonlocal state
        state = WorkflowState.AWAITING_VIDEO_REVIEW

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: state,
        reject_note=lambda _: None,
        python_steps={'produce': produce},
        invoke=invoke,
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: ready,
        visual_review_pending=lambda _: True,
        parallel_branches=parallel,
    )
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, max_steps_per_topic=2)

    expected = 'shorts_plan' if plan_status == 'invalid' else 'visual_review'
    assert steps == ([expected, 'visual_review'] if plan_status == 'invalid' and repaired else [expected])
    if plan_status == 'invalid':
        assert problem in prompts[0]
        assert prompts[0].index(problem) < prompts[0].index('## Quy tắc cứng')
        if not repaired:
            assert report.blocked == [project.name]
            log_dir = tmp_path / 'topics/logs' / project.name
            assert problem in (log_dir / 'blocked.txt').read_text(encoding='utf-8')
            retry = read_yaml(log_dir / 'agent-retry.yaml')['steps']['shorts_plan']
            assert retry['kind'] == 'validation'
            assert problem in retry['reason']
        else:
            assert report.blocked == []


@pytest.mark.parametrize('control', ['forced', 'production_retry', 'step_limit'])
@pytest.mark.parametrize('parallel', [False, True])
def test_shorts_repair_preserves_runner_controls(tmp_path, monkeypatch, control, parallel):
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import runner
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text('clips: []\n', encoding='utf-8')
    steps = []
    monkeypatch.setattr(runner, 'retry_status', lambda *a: {
        'allowed': True, 'attempts': int(control == 'production_retry'),
    })
    monkeypatch.setattr(runner, 'model_resume_step', lambda *a: 'posts' if control == 'forced' else None)

    def invoke(*args, **kwargs):
        steps.append(kwargs['step'])
        return 'ok', None, None, {}

    monkeypatch.setattr(runner, '_run_agent_invocation', invoke)
    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.MEDICALLY_APPROVED,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: steps.append('produce')},
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: False,
        visual_review_pending=lambda _: True,
        parallel_branches=parallel,
    )
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    report = runner.RunReport()
    runner._run_topic(
        tmp_path, deps, entry, report, once=True,
        max_steps_per_topic=0 if control == 'step_limit' else 1,
    )
    assert steps == {'forced': ['posts'], 'production_retry': ['produce'], 'step_limit': []}[control]
    assert report.blocked == ([project.name] if control == 'step_limit' else [])


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('plan_status', ['missing', 'valid', 'invalid'])
@pytest.mark.parametrize('repaired', [False, True])
def test_production_validation_hold_allows_only_invalid_shorts_repair(
    tmp_path, monkeypatch, parallel, plan_status, repaired,
):
    from datetime import UTC, datetime

    from healthvideo.agents import AgentResult
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml
    from healthvideo.workflows import runner
    from healthvideo.workflows.gate_review import approve_gate
    from healthvideo.workflows.production_retry import record_failure, retry_status
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(
        tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW,
    )
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    state = WorkflowState.MEDICALLY_APPROVED
    plan = project / 'revisions/001/posts/shorts-plan.yaml'
    if plan_status != 'missing':
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text('clips: []\n', encoding='utf-8')
    ready = plan_status == 'valid'
    problem = 'CL02: clip dọc cần ít nhất 2 anatomy.subject khác nhau'
    monkeypatch.setattr(runner, '_shorts_plan_validation_problem', lambda _: problem)
    record_failure(tmp_path, project, state, ValueError(problem))
    assert not retry_status(tmp_path, project, state)['allowed']
    retry_path = tmp_path / 'topics/logs' / project.name / 'production-retry.yaml'
    original_retry = retry_path.read_bytes()
    steps = []
    prompts = []

    def invoke(slots, prompt, **kwargs):
        nonlocal ready
        steps.append(kwargs['step'])
        prompts.append(prompt)
        if repaired:
            ready = True
            plan.write_text('clips: [repaired]\n', encoding='utf-8')
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: state,
        reject_note=lambda _: None,
        python_steps={'produce': lambda _: pytest.fail('production must remain held')},
        invoke=invoke,
        changed_code_paths=lambda _: [],
        shorts_plan_ready=lambda _: ready,
        visual_review_pending=lambda _: True,
        parallel_branches=parallel,
    )
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert steps == (['shorts_plan'] if plan_status == 'invalid' else [])
    assert retry_path.read_bytes() == original_retry
    if plan_status == 'invalid':
        assert problem in prompts[0]
        assert report.blocked == ([] if repaired else [project.name])
        assert retry_status(tmp_path, project, state)['allowed'] == repaired
        if not repaired:
            # One validation attempt per agent input fingerprint, persisted across scans.
            log_dir = retry_path.parent
            record = read_yaml(log_dir / 'agent-retry.yaml')['steps']['shorts_plan']
            assert record['kind'] == 'validation'
            assert record['attempts'] == 1
            for _ in range(3):
                again = runner.RunReport()
                runner._run_topic(tmp_path, deps, entry, again, once=True)
                assert again.blocked == [project.name]
            assert steps == ['shorts_plan']
            assert problem in (log_dir / 'blocked.txt').read_text(encoding='utf-8')
    else:
        assert report.blocked == [project.name]


@pytest.mark.parametrize('returned_result', [False, True])
@pytest.mark.parametrize('error,kind', [
    (ConnectionError('offline'), 'transient'),
    (TimeoutError('late'), 'transient'),
    (PermissionError('sharing violation'), 'transient'),
    (FileNotFoundError('binary'), 'configuration'),
])
def test_runner_persists_shared_exception_classification(tmp_path, monkeypatch, error, kind, returned_result):
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml
    from healthvideo.workflows import runner
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    monkeypatch.setattr(runner, '_build_step_prompt', lambda *a, **kw: 'fixture prompt')

    def fail(*args, **kwargs):
        if returned_result:
            from healthvideo.agents import AgentResult

            log = tmp_path / 'agent.log'
            log.write_text(str(error), encoding='utf-8')
            return AgentResult('fixture', False, False, log, failure_kind=kind)
        raise error

    deps = runner.RunDeps(create_project=lambda *a: project, read_state=lambda _: None,
                          reject_note=lambda _: None, python_steps={}, invoke=fail,
                          changed_code_paths=lambda _: [])
    entry = QueueEntry(slug=project.name, title='Test', question='Test?', added='2026-11-19')
    status, *_ = runner._run_agent_invocation(tmp_path, deps, entry, project,
        runner.RunReport(), step='research', brief_context='fixture', log_dir=tmp_path / 'logs')
    assert status == 'blocked'
    record = read_yaml(tmp_path / 'topics/logs' / project.name / 'agent-retry.yaml')['steps']['research']
    assert record['kind'] == kind
    if returned_result and isinstance(error, PermissionError):
        assert 'sharing violation' in record['reason']
    assert bool(record['retry_after']) == (kind == 'transient')

@pytest.fixture
def critic_job(tmp_path, monkeypatch):
    import json

    from healthvideo.agents import ACTIVITY_FILE, AgentResult
    from healthvideo.company import Company, ModelSlot, Role
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import runner, script_review
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects')
    revision = project / 'revisions/001'
    (revision / script_review.LOG).unlink(missing_ok=True)
    (revision / 'reviews/product-review-log.yaml').unlink(missing_ok=True)
    write_yaml_atomic(revision / 'workflow/standards.yaml',
                      {'quality_standard': {'profile': 'r5_v1'}})
    (revision / 'renders').mkdir(exist_ok=True)
    (revision / 'renders/render-manifest.json').write_text('{}', encoding='utf-8')
    slots = (ModelSlot(cli='agy', model='maker-a'), ModelSlot(cli='codex', model='maker-b'),
             ModelSlot(cli='agy', model='independent'))
    roles = {}
    for role_id, step, skill in [('script_critic', 'script_review', 'pyh-script-critic'),
                                 ('product_critic', 'product_review', 'pyh-product-critic'),
                                 ('art_director', 'visual_review', 'pyh-art-director')]:
        roles[role_id] = Role(id=role_id, name=role_id, tier='hard', skills=(skill,),
                              steps=(step,), models=slots)
    company = Company(roles=roles, tiers={'hard': slots})
    activity = tmp_path / ACTIVITY_FILE
    activity.parent.mkdir(parents=True, exist_ok=True)
    activity.write_text('\n'.join(json.dumps({'slug': project.name, 'role': role, 'ok': True,
                         'cli': slot.cli, 'model': slot.model})
                         for role, slot in zip(('writer', 'storyboard_director'), slots)) + '\n',
                        encoding='utf-8')
    calls = []

    def invoke(chain, prompt, **kwargs):
        calls.append(tuple(chain))
        write_yaml_atomic(revision / 'reviews/script-review.yaml',
                          {'scores': dict.fromkeys(script_review.CRITERIA, 8), 'summary': 'Fixture pass'})
        return AgentResult('fixture', True, False, kwargs['log_dir'] / 'agent.log')

    deps = runner.RunDeps(create_project=lambda *a: project,
                          read_state=lambda _: WorkflowState.DRAFT_READY,
                          reject_note=lambda _: None, python_steps={}, invoke=invoke,
                          changed_code_paths=lambda _: [], company=company)
    monkeypatch.setattr(runner, '_build_step_prompt', lambda *a, **kw: 'fixture prompt')
    monkeypatch.setattr(runner, '_validate_agent_step_files', lambda *a: None)
    monkeypatch.setattr(runner, 'agent_fingerprint', lambda *a: 'fixture-fingerprint')
    monkeypatch.setattr(runner, 'agent_retry_status', lambda *a: {'allowed': True})
    entry = QueueEntry(slug=project.name, title='Fixture', question='Fixture?', added='2026-11-24')

    def run(step='script_review', *, invoke=None):
        from dataclasses import replace

        active = replace(deps, invoke=invoke) if invoke is not None else deps
        return runner._run_agent_invocation(tmp_path, active, entry, project, runner.RunReport(),
                    step=step, brief_context='fixture', log_dir=tmp_path / 'topics/logs' / project.name,
                    defer_validation_record=True)

    return project, revision, deps, slots, calls, run


def test_r5_cooldown_probe_does_not_consume_budget(critic_job, monkeypatch):
    from healthvideo.workflows import runner
    from healthvideo.workflows.review_budget import review_budget_status

    _, revision, _, _, calls, run = critic_job
    monkeypatch.setattr(runner, 'agent_retry_status', lambda *a:
                        {'allowed': False, 'retry_after': 'later', 'reason': 'cooldown'})
    for _ in range(24):
        assert run()[0] == 'blocked'
    assert calls == []
    assert review_budget_status(revision, 'script')['used'] == 0


def test_r5_reservation_precedes_call_and_report_does_not_charge_again(critic_job):
    from healthvideo.workflows import script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, deps, slots, calls, run = critic_job
    original = deps.invoke

    def invoke(chain, prompt, **kwargs):
        status = review_budget_status(revision, 'script')
        assert status['used'] == 0
        assert len(status['events']) == 1
        assert status['events'][0]['event_id']
        assert tuple(chain) == (slots[2],)
        return original(chain, prompt, **kwargs)

    outcome = run(invoke=invoke)
    assert outcome[0] == 'ok'
    event_id = outcome[3]['review_event_id']
    result = script_review.record_review(project, script_review.script_hash(project), event_id=event_id)
    assert result['passed']
    assert script_review.record_review(project, script_review.script_hash(project), event_id=event_id) == result
    assert review_budget_status(revision, 'script')['used'] == 1
    assert len(calls) == 1


@pytest.mark.parametrize('r5', [True, False])
def test_critic_with_no_independent_fallback_stops_before_budget(critic_job, r5):
    from healthvideo.workflows.review_budget import review_budget_status

    _, revision, deps, slots, calls, run = critic_job
    deps.company.roles['script_critic'].models = slots[:2]
    if not r5:
        (revision / 'workflow/standards.yaml').unlink()
    result = run()
    assert result[0] == 'blocked'
    assert 'No independent critic model' in result[3]['error']
    assert calls == []
    assert review_budget_status(revision, 'script')['used'] == 0


@pytest.mark.parametrize(('step', 'stage', 'limit'), [
    ('script_review', 'script', 2), ('product_review', 'product', 3), ('visual_review', 'visual', 3)])
def test_r5_interrupted_calls_survive_twenty_four_resets(critic_job, step, stage, limit):
    from healthvideo.storage.files import read_yaml
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, calls, run = critic_job
    root = project.parents[1]

    def fail(*args, **kwargs):
        calls.append(kwargs['step'])
        raise ConnectionError('fixture interrupted invocation')

    for _ in range(24):
        assert run(step, invoke=fail)[0] == 'blocked'
    # Technical interruptions obey incident backoff without burning quality review budget.
    assert len(calls) == 1
    assert limit >= 2
    status = review_budget_status(revision, stage)
    assert status['used'] == 0
    journal = read_yaml(root / 'topics/logs' / project.name / 'incidents.yaml')
    station_rows = [row for row in journal['incidents'] if row['incident']['station'] == step]
    assert any(a['outcome'] == 'failed' for row in station_rows for a in row['attempts'])


def test_legacy_invocations_do_not_create_quality_budget(critic_job):
    from healthvideo.workflows.review_budget import LEDGER

    _, revision, _, _, calls, run = critic_job
    (revision / 'workflow/standards.yaml').unlink()
    for _ in range(4):
        assert run()[0] == 'ok'
    assert len(calls) == 4
    assert not (revision / LEDGER).exists()


def test_context_building_is_read_only_for_quality_budget(critic_job):
    from healthvideo.workflows import product_review, script_review, visual_review
    from healthvideo.workflows.review_budget import LEDGER

    project, revision, _, _, _, _ = critic_job
    for _ in range(24):
        script_review.incremental_context(project)
        product_review.incremental_context(project)
        visual_review.prepare_stale_review(revision)
    assert not (revision / LEDGER).exists()


def test_critic_adapter_without_exclude_support_receives_only_independent_slots(critic_job):
    from healthvideo.agents import AgentResult

    _, _, _, slots, calls, run = critic_job

    def invoke(chain, prompt, *, cwd, log_dir, role, slug, step):
        # Any adapter's fallback iterates a prefiltered chain, without maker slots.
        assert tuple(chain) == (slots[2],)
        calls.extend(chain)
        return AgentResult('fixture', True, False, log_dir / 'agent.log')

    assert run(invoke=invoke)[0] == 'ok'
    assert calls == [slots[2]]


def test_r5_model_quota_wait_does_not_reserve_quality_budget(critic_job):
    from datetime import UTC, datetime, timedelta

    from healthvideo.agents import QUOTA_FILE, QuotaBook
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, slots, calls, run = critic_job
    root = project.parent.parent
    quota = QuotaBook(root / QUOTA_FILE)
    for slot in slots:
        quota.rest(slot, datetime.now(UTC) + timedelta(hours=1), 'Fixture quota')
    for _ in range(24):
        assert run()[0] == 'waiting_model'
    assert calls == []
    assert review_budget_status(revision, 'script')['used'] == 0


def test_r5_recovers_result_if_history_write_is_interrupted(critic_job, monkeypatch):
    from healthvideo.storage.files import read_yaml
    from healthvideo.workflows import script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, _, run = critic_job
    result = run()
    event_id = result[3]['review_event_id']
    original = script_review.write_yaml_atomic

    def fail_history(path, value):
        if path == revision / script_review.LOG:
            raise OSError('Fixture interrupted canonical history write')
        return original(path, value)

    monkeypatch.setattr(script_review, 'write_yaml_atomic', fail_history)
    with pytest.raises(OSError):
        script_review.record_review(project, script_review.script_hash(project), event_id=event_id)
    monkeypatch.setattr(script_review, 'write_yaml_atomic', original)
    assert script_review.next_script_action(project, create_question=False) == 'submit_medical'
    assert len(read_yaml(revision / script_review.LOG)['rounds']) == 1
    assert script_review.record_review(project, script_review.script_hash(project), event_id=event_id)['passed']
    assert len(read_yaml(revision / script_review.LOG)['rounds']) == 1
    assert review_budget_status(revision, 'script')['used'] == 1


def test_research_blocked_reason_is_not_missing_output(tmp_path):
    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows.runner import RunDeps, run_queue
    from tests.helpers import create_v2_project_fixture

    add_to_queue(tmp_path, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Research blocked', question='Test?', added='2026-11-28'))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.TOPIC_SELECTED)
    (project / 'revisions/001/evidence/expert-brief.md').unlink(missing_ok=True)

    def invoke(slots, prompt, *, log_dir, step, **kwargs):
        assert step == 'research'
        (project / 'blocked-reason.md').write_text(
            'Thiếu toàn văn RCT gốc để xác minh cơ chế.', encoding='utf-8',
        )
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    deps = RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.TOPIC_SELECTED,
        reject_note=lambda _: None,
        python_steps={},
        invoke=invoke,
        changed_code_paths=lambda _: [],
        expert_brief_ready=lambda _: False,
    )
    report = run_queue(tmp_path, deps, once=True)
    assert report.blocked == [project.name]
    assert report.outcomes[project.name] == ['blocked_with_reason']
    logs = tmp_path / 'topics/logs' / project.name
    blocked = (logs / 'blocked.txt').read_text(encoding='utf-8')
    assert 'Thiếu toàn văn RCT gốc' in blocked
    assert 'expert-brief' not in blocked
    assert 'không làm đổi trạng thái' not in blocked
    assert not (logs / 'agent-retry.yaml').exists()
    journal = read_yaml(logs / 'incidents.yaml')
    assert any(
        a['outcome'] == 'blocked_with_reason'
        for row in journal['incidents']
        for a in row['attempts']
    )


def test_writer_keep_script_is_submitted_unchanged(tmp_path):
    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows.runner import RunDeps, run_queue
    from tests.helpers import create_v2_project_fixture

    add_to_queue(tmp_path, QueueEntry(
        slug='muoi-va-huyet-ap-v2', title='Keep script', question='Test?', added='2026-11-28',
        doctor_note='Giữ nguyên kịch bản đã duyệt, không sửa lời.',
    ))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    script_file = project / 'revisions/001/script/script.yaml'
    before_bytes = script_file.read_bytes()

    def invoke(slots, prompt, *, log_dir, step, **kwargs):
        assert step == 'revise_medical'
        return AgentResult(slots[0].cli, True, False, log_dir / 'agent.log')

    deps = RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.NEEDS_MEDICAL_REVISION,
        reject_note=lambda _: 'L01: giữ nguyên kịch bản đã duyệt, không sửa lời.',
        python_steps={},
        invoke=invoke,
        changed_code_paths=lambda _: [],
    )
    report = run_queue(tmp_path, deps, once=True)
    assert report.blocked == []
    assert report.advanced == [project.name]
    assert report.outcomes[project.name] == ['submitted']
    assert script_file.read_bytes() == before_bytes
    journal = read_yaml(tmp_path / 'topics/logs' / project.name / 'incidents.yaml')
    assert any(
        row['incident']['station'] == 'revise_medical'
        and any(a['outcome'] == 'submitted' for a in row['attempts'])
        for row in journal['incidents']
    )


def test_out_of_scope_target_routes_before_invoke(tmp_path):
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows.runner import RunDeps, run_queue
    from tests.helpers import create_v2_project_fixture

    add_to_queue(tmp_path, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Out of scope', question='Test?', added='2026-11-28'))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    write_yaml_atomic(tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml', {
        'revision': '001',
        'step': 'storyboard_design',
        'brief': 'Sửa script/script.yaml để rút ngắn lời đọc.',
    })
    calls = []

    def unexpected_invoke(*args, **kwargs):
        calls.append(kwargs.get('step'))
        raise AssertionError('Agent must not be invoked when target belongs to another role')

    deps = RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        invoke=unexpected_invoke,
        changed_code_paths=lambda _: [],
        storyboard_ready=lambda _: False,
        voice_prep_ready=lambda _: True,
    )
    report = run_queue(tmp_path, deps, once=True)
    assert calls == []
    assert report.blocked == [project.name]
    assert report.outcomes[project.name] == ['returned_out_of_scope']
    blocked = (tmp_path / 'topics/logs' / project.name / 'blocked.txt').read_text(encoding='utf-8')
    assert 'writer' in blocked


def test_missing_shorts_handoff_waits(tmp_path):
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows.runner import RunDeps, run_queue
    from tests.helpers import create_v2_project_fixture

    add_to_queue(tmp_path, QueueEntry(slug='muoi-va-huyet-ap-v2', title='Missing shorts', question='Test?', added='2026-11-28'))
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    (project / 'revisions/001/posts/shorts-plan.yaml').unlink(missing_ok=True)
    write_yaml_atomic(tmp_path / 'topics/logs' / project.name / 'leader-guidance.yaml', {
        'revision': '001',
        'step': 'storyboard_design',
        'brief': 'Nối cut range clip CL01 theo posts/shorts-plan.yaml.',
    })
    calls = []

    def unexpected_invoke(*args, **kwargs):
        calls.append(kwargs.get('step'))
        raise AssertionError('storyboard_design must wait when shorts-plan.yaml handoff is missing')

    deps = RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        invoke=unexpected_invoke,
        changed_code_paths=lambda _: [],
        storyboard_ready=lambda _: False,
        voice_prep_ready=lambda _: True,
    )
    report = run_queue(tmp_path, deps, once=True)
    assert calls == []
    assert report.blocked == [project.name]
    assert report.outcomes[project.name] == ['waiting_dependency']
    blocked = (tmp_path / 'topics/logs' / project.name / 'blocked.txt').read_text(encoding='utf-8')
    assert 'posts/shorts-plan.yaml' in blocked


def test_timeout_resumes_missing_parts_only(tmp_path, monkeypatch):
    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import runner
    from healthvideo.workflows import storyboard_parts as parts
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    rev = project / 'revisions/001'
    (rev / 'storyboard/storyboard.yaml').unlink(missing_ok=True)
    lines = [{'id': f'L{i:02}', 'text': f'Lời cảnh {i}.'} for i in (1, 2)]
    write_yaml_atomic(rev / 'script/script.yaml', {'title': 'Test', 'lines': lines})
    monkeypatch.setattr(parts, '_validation_error', lambda _: None)
    monkeypatch.setattr(runner, '_validate_agent_step_files', lambda *a: None)
    prompts = []
    hashes = parts.script_hashes(rev)

    def _scene_part(idx: int) -> dict:
        return {
            'id': f'S{idx:02}',
            'script_line_id': f'L{idx:02}',
            'narration': lines[idx - 1]['text'],
            'start_frame': (idx - 1) * 100,
            'duration_frames': 100,
            'visual': 'whiteboard',
            'on_screen_text': f'Nhãn {idx}',
            'script_sha256': hashes[f'S{idx:02}'],
        }

    def invoke(slots, prompt, *, log_dir, step, **kwargs):
        prompts.append(prompt)
        if len(prompts) == 1:
            write_yaml_atomic(rev / 'storyboard/parts/S01.yaml', _scene_part(1))
            return AgentResult(slots[0].cli, False, False, log_dir / 'p1.log',
                               failure_kind='transient', timed_out=True)
        assert 'đã khoá, không sửa: S01' in prompt
        write_yaml_atomic(rev / 'storyboard/parts/S02.yaml', _scene_part(2))
        return AgentResult(slots[0].cli, True, False, log_dir / 'p2.log')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        invoke=invoke,
        changed_code_paths=lambda _: [],
    )
    entry = QueueEntry(slug=project.name, title='Parts resume', question='Q?', added='2026-11-28')
    report = runner.RunReport()
    log_dir = tmp_path / 'topics/logs' / project.name

    res1 = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='storyboard_design', brief_context='sb', log_dir=log_dir,
        defer_validation_record=True, mark_blocked_on_failure=False,
    )
    assert res1[0] == 'partial'
    cp = read_yaml(rev / parts.CHECKPOINT_FILE)
    assert cp['verified_parts'] == ['S01']
    assert parts.part_status(rev) == {'S01': 'ok', 'S02': 'missing'}

    res2 = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='storyboard_design', brief_context='sb', log_dir=log_dir,
        defer_validation_record=True, mark_blocked_on_failure=False,
    )
    assert res2[0] == 'ok'
    assert not (rev / parts.CHECKPOINT_FILE).exists()
    assert [s['id'] for s in read_yaml(rev / 'storyboard/storyboard.yaml')['scenes']] == ['S01', 'S02']


def test_two_timeouts_without_progress_ticket(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from healthvideo.agents import AgentResult
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import production_retry, runner
    from healthvideo.workflows import storyboard_parts as parts
    from tests.helpers import create_v2_project_fixture

    clock = {'now': datetime(2026, 11, 28, 9, 0, tzinfo=UTC)}
    monkeypatch.setattr(production_retry, '_now', lambda: clock['now'])
    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.DRAFT_READY)
    rev = project / 'revisions/001'
    (rev / 'storyboard/storyboard.yaml').unlink(missing_ok=True)
    lines = [{'id': f'L{i:02}', 'text': f'Lời cảnh {i}.'} for i in (1, 2)]
    write_yaml_atomic(rev / 'script/script.yaml', {'title': 'Test', 'lines': lines})
    monkeypatch.setattr(parts, '_validation_error', lambda _: None)
    monkeypatch.setattr(runner, '_validate_agent_step_files', lambda *a: None)

    def timeout_invoke(slots, prompt, *, log_dir, step, **kwargs):
        return AgentResult(slots[0].cli, False, False, log_dir / 'timeout.log',
                           failure_kind='transient', timed_out=True)

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.DRAFT_READY,
        reject_note=lambda _: None,
        python_steps={},
        invoke=timeout_invoke,
        changed_code_paths=lambda _: [],
    )
    entry = QueueEntry(slug=project.name, title='Two timeouts', question='Q?', added='2026-11-28')
    report = runner.RunReport()
    log_dir = tmp_path / 'topics/logs' / project.name

    res1 = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='storyboard_design', brief_context='sb', log_dir=log_dir,
        defer_validation_record=True,
    )
    assert res1[0] == 'blocked'
    assert read_yaml(rev / parts.CHECKPOINT_FILE)['consecutive_timeouts_without_progress'] == 1
    assert list((tmp_path / 'topics/dev-tickets').glob(f'{project.name}-*.yaml')) == []

    # Advance past the 120s transient cooldown so the second timeout runs and opens a ticket.
    clock['now'] += timedelta(seconds=121)
    res2 = runner._run_agent_invocation(
        tmp_path, deps, entry, project, report,
        step='storyboard_design', brief_context='sb', log_dir=log_dir,
        defer_validation_record=True,
    )
    assert res2[0] == 'blocked'
    assert res2[3]['decision'].action == 'ticket'
    tickets = list((tmp_path / 'topics/dev-tickets').glob(f'{project.name}-*.yaml'))
    assert len(tickets) == 1


def test_same_bundle_hash_reuses_review(critic_job):
    from healthvideo.workflows import script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, calls, run = critic_job
    first = run()
    assert first[0] == 'ok'
    assert len(calls) == 1
    script_review.record_review(
        project,
        script_review.script_hash(project),
        event_id=first[3]['review_event_id'],
    )
    assert review_budget_status(revision, 'script')['used'] == 1

    # Same bundle hash + rubric version reuses valid review without calling critic or charging budget.
    second = run()
    assert second[0] == 'ok'
    assert second[3]['reused_review']['passed'] is True
    assert len(calls) == 1
    assert review_budget_status(revision, 'script')['used'] == 1


def test_explicit_rereview_with_reason_runs(critic_job):
    from healthvideo.workflows import script_review
    from healthvideo.workflows.review_budget import review_budget_status

    project, revision, _, _, calls, run = critic_job
    first = run()
    assert first[0] == 'ok'
    script_review.record_review(
        project,
        script_review.script_hash(project),
        event_id=first[3]['review_event_id'],
    )
    assert len(calls) == 1
    assert review_budget_status(revision, 'script')['used'] == 1

    script_review.request_rereview(project, reason='Kiểm lại sau khi đối chiếu ghi chú mới')
    second = run()
    assert second[0] == 'ok'
    assert 'reused_review' not in second[3]
    assert len(calls) == 2
    script_review.record_review(
        project,
        script_review.script_hash(project),
        event_id=second[3]['review_event_id'],
    )
    assert review_budget_status(revision, 'script')['used'] == 2


def test_runner_skips_project_with_open_dev_ticket(tmp_path):
    """An open dev ticket for (slug, rev) skips dispatch without logging run or overwriting blocked.txt."""
    import json

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import incidents, runner
    from tests.helpers import create_long_form_project_fixture

    project = create_long_form_project_fixture(tmp_path / 'projects')
    logs_dir = tmp_path / 'topics/logs' / project.name
    logs_dir.mkdir(parents=True, exist_ok=True)
    blocked_path = logs_dir / 'blocked.txt'
    sentinel_blocked = 'Chờ dev lead sửa code: lỗi dựng đã mở phiếu kỹ thuật.'
    blocked_path.write_text(sentinel_blocked, encoding='utf-8')

    incident = incidents.Incident(
        revision='001',
        station='product_review',
        code='code_defect.render',
        target=incidents.Target(file='renders/render-manifest.json'),
        input_hash='hash-001',
        klass='code_defect',
        message='Lỗi dựng cần dev sửa.',
    )
    incidents.open_ticket(tmp_path, project.name, incident, cause=incident.message)

    assert runner._has_open_dev_ticket(tmp_path, project.name, '001') is True
    assert runner._has_open_dev_ticket(tmp_path, project.name, '') is True
    assert runner._has_open_dev_ticket(tmp_path, project.name, '002') is False

    calls: list[str] = []

    def fail_invoke(*args, **kwargs):
        calls.append('invoke')
        raise AssertionError('agent/critic should not be invoked when a dev ticket is open')

    def fail_python(*args, **kwargs):
        calls.append('python')
        raise AssertionError('python step should not run when a dev ticket is open')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={'produce': fail_python},
        invoke=fail_invoke,
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: True,
    )
    entry = QueueEntry(slug=project.name, title='Open ticket', question='Q?', added='2026-11-29')
    report = runner.RunReport()

    advanced = runner._run_topic(tmp_path, deps, entry, report)
    assert advanced is False
    assert calls == []
    assert project.name in report.blocked
    assert blocked_path.read_text(encoding='utf-8') == sentinel_blocked

    activity_path = tmp_path / incidents.ACTIVITY_FILE
    if activity_path.is_file():
        events = [
            json.loads(line)
            for line in activity_path.read_text(encoding='utf-8').splitlines()
            if line.strip()
        ]
        assert not any(
            ev.get('event') == 'incident_decision' and ev.get('action') == 'run'
            for ev in events
        )


def test_reused_failed_review_records_failed_attempt_and_skips_next_poll(tmp_path, monkeypatch):
    """Reusing a failed product_review records a failed attempt so the next poll returns skip_no_change."""
    import json
    from datetime import UTC, datetime, timedelta

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.workflows import (
        incidents,
        product_review,
        production_retry,
        runner,
    )
    from tests.helpers import create_long_form_project_fixture

    clock = {'now': datetime(2026, 11, 29, 9, 0, tzinfo=UTC)}
    monkeypatch.setattr(production_retry, '_now', lambda: clock['now'])
    monkeypatch.setattr(incidents, '_now', lambda: clock['now'])

    project = create_long_form_project_fixture(tmp_path / 'projects')
    monkeypatch.setattr(product_review, 'reconcile_doctor_question', lambda *a, **kw: None)
    monkeypatch.setattr(product_review, 'next_product_action', lambda _: 'product_review')
    monkeypatch.setattr(product_review, 'render_hash', lambda _: 'render-hash-same')
    monkeypatch.setattr(
        product_review,
        'reusable_review',
        lambda _: {'passed': False, 'render_hash': 'render-hash-same'},
    )

    calls: list[str] = []

    def fail_invoke(*args, **kwargs):
        calls.append('invoke')
        raise AssertionError('critic should not be invoked when reusing a review')

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: WorkflowState.PRODUCTION_IN_PROGRESS,
        reject_note=lambda _: None,
        python_steps={},
        invoke=fail_invoke,
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: True,
    )
    entry = QueueEntry(slug=project.name, title='Reused fail', question='Q?', added='2026-11-29')

    # First poll: incidents._decide returns 'run', runner reuses the failed review and records a failed attempt.
    report1 = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report1)
    assert calls == []
    assert project.name in report1.blocked

    # Second poll (2 minutes later, same hash): incidents._decide must return 'skip_no_change', not 'run'.
    clock['now'] += timedelta(minutes=2)
    report2 = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report2)
    assert calls == []
    assert project.name in report2.blocked

    activity_path = tmp_path / incidents.ACTIVITY_FILE
    events = [
        json.loads(line)
        for line in activity_path.read_text(encoding='utf-8').splitlines()
        if line.strip()
    ]
    decisions = [ev['action'] for ev in events if ev.get('event') == 'incident_decision']
    assert decisions == ['run', 'skip_no_change']


def test_execute_produce_and_orchestration_respect_package_hash_mismatch_and_retry_on_change(tmp_path):
    """Whole-package hash != target hash must still hold produce until the real target changes."""
    from datetime import UTC, datetime

    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import incidents, production_retry, runner
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    board_path = project / 'revisions/001/storyboard/storyboard.yaml'
    board_data = read_yaml(board_path)
    board_data['scenes'].append({**board_data['scenes'][0], 'id': 'S43'})
    write_yaml_atomic(board_path, board_data)

    state = WorkflowState.MEDICALLY_APPROVED
    pkg_hash = 'whole-package-hash-different-from-target-s43'
    failure = incidents.Incident(
        revision='001',
        station='produce',
        code='component.CreditCard.missing_assets',
        target=incidents.Target(file='storyboard/storyboard.yaml', scene='S43'),
        input_hash=pkg_hash,
        klass='deterministic_data',
        message='CreditCard missing asset metadata',
    )
    assert production_retry._target_hash(project, failure) != pkg_hash
    production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(failure))
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is False

    produce_calls = 0

    def fake_produce(_project_dir):
        nonlocal produce_calls
        produce_calls += 1

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: state,
        reject_note=lambda _: None,
        python_steps={'produce': fake_produce},
        invoke=lambda *a, **kw: pytest.fail('no agent should run'),
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: False,
    )
    entry = QueueEntry(slug=project.name, title='CreditCard S43', question='Q?', added='2026-11-30')

    # Unchanged target: both direct _execute_produce and full _run_topic must NOT invoke produce.
    ok, _, _ = runner._execute_produce(tmp_path, deps, entry, project, runner.RunReport())
    assert ok is False
    report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, report, once=True)
    assert produce_calls == 0
    assert project.name in report.blocked

    # Editing an unrelated scene does not change S43 target hash -> produce still held.
    board_data['scenes'][0]['visual'] = 'unrelated_change'
    write_yaml_atomic(board_path, board_data)
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is False
    ok_unrelated, _, _ = runner._execute_produce(tmp_path, deps, entry, project, runner.RunReport())
    assert ok_unrelated is False
    assert produce_calls == 0

    # Editing real target scene S43 changes target hash -> evaluated and retried properly.
    board_data['scenes'][-1]['visual'] = 'fixed_s43_visual'
    write_yaml_atomic(board_path, board_data)
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is True
    retry_report = runner.RunReport()
    runner._run_topic(tmp_path, deps, entry, retry_report, once=True)
    assert produce_calls == 1
    assert project.name not in retry_report.blocked


def test_execute_produce_resume_and_code_defect_paths_preserve_incident_key(tmp_path):
    """Resume releases and code_defect tickets stay bound to the recorded package-hash key."""
    from datetime import UTC, datetime

    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import read_yaml, write_yaml_atomic
    from healthvideo.workflows import incidents, production_retry, runner
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    state = WorkflowState.MEDICALLY_APPROVED

    produce_calls = 0

    def fake_produce(_project_dir):
        nonlocal produce_calls
        produce_calls += 1

    deps = runner.RunDeps(
        create_project=lambda *a: project,
        read_state=lambda _: state,
        reject_note=lambda _: None,
        python_steps={'produce': fake_produce},
        invoke=lambda *a, **kw: pytest.fail('no agent should run'),
        changed_code_paths=lambda _: [],
        posts_ready=lambda _: True,
        shorts_plan_ready=lambda _: True,
        visual_review_pending=lambda _: False,
        product_review_pending=lambda _: False,
    )
    entry = QueueEntry(slug=project.name, title='Resume and defect', question='Q?', added='2026-11-30')

    # 1. Resume path (doctor_decision release on deterministic_data with whole-package hash != target hash).
    det_inc = incidents.Incident(
        revision='001',
        station='produce',
        code='component.CreditCard.missing_assets',
        target=incidents.Target(file='storyboard/storyboard.yaml', scene='S01'),
        input_hash='pkg-hash-resume-001',
        klass='deterministic_data',
        message='CreditCard missing asset metadata',
    )
    production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(det_inc))
    incidents.record_release(tmp_path, project.name, det_inc.key(), 'doctor_decision')
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is True
    runner._run_topic(tmp_path, deps, entry, runner.RunReport(), once=True)
    assert produce_calls == 1
    # Release on det_inc.key() was consumed (not left unspent on a different key).
    assert incidents.preview_decision(tmp_path, project.name, det_inc).action == 'skip_no_change'

    # 2. code_defect path with whole-package hash != target hash: open ticket blocks without duplicating,
    #    and close_ticket resumes produce once even if storyboard was also edited.
    defect_inc = incidents.Incident(
        revision='001',
        station='produce',
        code='io.validator_error',
        target=incidents.Target(file='storyboard/storyboard.yaml', scene='S01'),
        input_hash='pkg-hash-defect-001',
        klass='code_defect',
        message='TS validator returned empty stdout',
    )
    production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(defect_inc))
    open_before = incidents.open_tickets(tmp_path)
    assert len(open_before) == 1 and open_before[0]['incident_key'] == defect_inc.key()

    ok_open, _, _ = runner._execute_produce(tmp_path, deps, entry, project, runner.RunReport())
    assert ok_open is False
    assert produce_calls == 1
    assert len(incidents.open_tickets(tmp_path)) == 1

    board_path = project / 'revisions/001/storyboard/storyboard.yaml'
    board_data = read_yaml(board_path)
    board_data['scenes'][0]['visual'] = 'edited_during_ticket'
    write_yaml_atomic(board_path, board_data)
    incidents.close_ticket(tmp_path, open_before[0]['id'], commit='abc1234')
    assert production_retry.retry_status(tmp_path, project, state)['allowed'] is True
    runner._run_topic(tmp_path, deps, entry, runner.RunReport(), once=True)
    assert produce_calls == 2
